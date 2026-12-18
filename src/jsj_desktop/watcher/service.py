# -*- coding: utf-8 -*-
"""多任务联动抢报协调器：后台 TLS 连接预热保活 → 单次 Keep-Alive 预拉取 → 就绪即冲 / 缺项补填。"""
import threading
import time

from ..core.constants import DEFAULT_BASE_URL
from ..core.endpoint import Endpoint
from ..core.mapping import inspect_form_readiness


class WatcherCoordinator:
    """负责把捕获到的新表单链接用预热好的 TLS 连接一次性预读，并分发给单个或全部空闲任务。"""

    def __init__(self, manager, endpoint_factory=None):
        self.manager = manager
        self.endpoint_factory = endpoint_factory or Endpoint
        self.history = []
        self._lock = threading.RLock()
        self._inflight_tokens = set()
        self._warm_pool = []
        self._warm_host = DEFAULT_BASE_URL
        self._prewarm_active = False
        self._prewarm_stop = threading.Event()
        self._prewarm_wake = threading.Event()
        self._prewarm_thread = None

    # ---------- TLS 热连接池（后台持续保活，复制瞬间零握手延迟）----------
    def start_prewarm(self, base_url=DEFAULT_BASE_URL, pool_size=2):
        """开启后台 TLS 预热保活池（默认维持 2 条到 jsj.top 的热连接）。"""
        if self.endpoint_factory is not Endpoint:
            return
        with self._lock:
            self._warm_host = str(base_url or DEFAULT_BASE_URL)
            self._pool_target = max(1, int(pool_size))
            self._prewarm_active = True
            self._prewarm_stop.clear()
            self._prewarm_wake.set()
            if self._prewarm_thread is None or not self._prewarm_thread.is_alive():
                self._prewarm_thread = threading.Thread(
                    target=self._prewarm_loop,
                    daemon=True,
                    name="jsj-tls-prewarm",
                )
                self._prewarm_thread.start()

    def stop_prewarm(self):
        with self._lock:
            self._prewarm_active = False
            self._prewarm_stop.set()
            self._prewarm_wake.set()
            pool = list(self._warm_pool)
            self._warm_pool.clear()
        for ep in pool:
            try:
                ep.close()
            except Exception:
                pass

    def _prewarm_loop(self):
        while not self._prewarm_stop.is_set():
            self._prewarm_wake.wait(16.0)
            self._prewarm_wake.clear()
            if self._prewarm_stop.is_set():
                break
            if not self._prewarm_active or self.endpoint_factory is not Endpoint:
                continue
            with self._lock:
                host = self._warm_host
                target_n = getattr(self, "_pool_target", 2)
                current = list(self._warm_pool)
                self._warm_pool.clear()
            kept = []
            for ep in current:
                if ep.warm_up(timeout=4):
                    kept.append(ep)
                else:
                    ep.close()
            while len(kept) < target_n and not self._prewarm_stop.is_set():
                ep = Endpoint(host, "")
                if ep.warm_up(timeout=4):
                    kept.append(ep)
                else:
                    ep.close()
                    break
            with self._lock:
                if self._prewarm_active:
                    self._warm_pool.extend(kept)
                else:
                    for ep in kept:
                        ep.close()

    def _acquire_endpoint(self, base_url, token):
        if self.endpoint_factory is Endpoint:
            with self._lock:
                for idx, ep in enumerate(self._warm_pool):
                    if ep.base_url.lower() == str(base_url).lower():
                        self._warm_pool.pop(idx)
                        ep.setup(base_url, token)
                        self._prewarm_wake.set()
                        return ep
                if self._prewarm_active:
                    self._warm_host = str(base_url)
                    self._prewarm_wake.set()
        return self.endpoint_factory(base_url, token)

    # ---------- 运行中 token 与历史记录 ----------
    def active_tokens(self):
        with self._lock:
            inflight = set(self._inflight_tokens)
        return inflight | self.manager.running_tokens()

    def record_history(self, item):
        with self._lock:
            self.history.insert(0, dict(item))
            if len(self.history) > 50:
                del self.history[50:]

    def list_history(self):
        with self._lock:
            return list(self.history)

    def clear_history(self):
        with self._lock:
            self.history.clear()

    def select_target_tasks(self, target_mode="all_idle", active_task="t1"):
        tasks = self.manager.list()
        if target_mode == "active":
            t = self.manager.get(active_task)
            if not t or t.running:
                return []
            return [t.id]
        return [item["id"] for item in tasks if not item["running"]]

    def execute_capture(self, base_url, token, form_url, options=None,
                        task_payloads=None):
        """同步执行一次预拉取与多任务分发（可在后台线程或单元测试中直接调用）。"""
        options = dict(options or {})
        task_payloads = dict(task_payloads or {})
        action = str(options.get("action") or "auto_start")
        target_mode = str(options.get("target") or "all_idle")
        active_task = str(options.get("active_task") or "t1")
        smart_match = bool(options.get("smart_match", True))
        custom_aliases = str(options.get("custom_aliases") or "")
        open_browser = bool(options.get("open_browser_on_captcha", True))
        source_label = str(options.get("source_label") or "极速监听")
        rush_overrides = {}
        for key in ("lead", "interval", "timeout"):
            if options.get(key) not in (None, ""):
                rush_overrides[key] = str(options[key])
        ts = time.strftime("%H:%M:%S")

        with self._lock:
            self._inflight_tokens.add(token)
        try:
            target_ids = self.select_target_tasks(target_mode, active_task)
            if not target_ids:
                res = {
                    "ok": False,
                    "ts": ts,
                    "source": source_label,
                    "stage": "no_idle_task",
                    "error": ("当前选中任务正在运行中"
                              if target_mode == "active"
                              else "所有已开启的任务均在运行中，未覆盖现有任务"),
                    "base_url": base_url,
                    "token": token,
                    "form_url": form_url,
                    "target_tasks": [],
                    "started_tasks": [],
                    "pending_tasks": [],
                }
                self.record_history(res)
                return res

            ep = self._acquire_endpoint(base_url, token)
            t0 = time.perf_counter()
            try:
                info = ep.fetch_form()
            except Exception as err:
                ep.close()
                info = {"ok": False, "error": str(err)}
            fetch_ms = round((time.perf_counter() - t0) * 1000.0, 1)

            if not info.get("ok"):
                ep.close()
                err_msg = str(info.get("error") or "读取表单结构失败")
                for tid in target_ids:
                    self.manager.log(
                        tid, "warn",
                        f"⚠ [{source_label}] 捕获链接 {form_url}，但读取表单失败：{err_msg}")
                res = {
                    "ok": False,
                    "ts": ts,
                    "source": source_label,
                    "stage": "fetch_failed",
                    "error": err_msg,
                    "base_url": base_url,
                    "token": token,
                    "form_url": form_url,
                    "fetch_ms": fetch_ms,
                    "target_tasks": target_ids,
                    "started_tasks": [],
                    "pending_tasks": [],
                }
                self.record_history(res)
                return res

            canonical_url = ep.form_url
            info = dict(info)
            info["_form_url"] = canonical_url

            for tid in target_ids:
                self.manager.apply_prefetched_form(tid, canonical_url, info)
                self.manager.supplement_task_fields(tid, canonical_url, {},
                                                    sync_profile=False)

            if info.get("captcha"):
                ep.close()
                for tid in target_ids:
                    self.manager.log(
                        tid, "error",
                        f"❌ [{source_label}] 表单「{info.get('name', '')}」启用了验证码，"
                        f"纯接口无法提交！")
                res = {
                    "ok": False,
                    "ts": ts,
                    "source": source_label,
                    "stage": "captcha",
                    "error": "该表单启用了验证码",
                    "base_url": base_url,
                    "token": token,
                    "form_url": canonical_url,
                    "form_name": info.get("name", ""),
                    "info": info,
                    "fetch_ms": fetch_ms,
                    "open_browser": open_browser,
                    "target_tasks": target_ids,
                    "started_tasks": [],
                    "pending_tasks": [],
                }
                self.record_history(res)
                return res

            if action == "fill_only":
                ep.close()
                for tid in target_ids:
                    self.manager.log(
                        tid, "info",
                        f"⚡ [{source_label}] 已自动填入并预读表单「{info.get('name', '')}」"
                        f"（{fetch_ms:.0f}ms，共 {len(info.get('fields') or [])} 项字段）")
                res = {
                    "ok": True,
                    "ts": ts,
                    "source": source_label,
                    "stage": "filled_only",
                    "base_url": base_url,
                    "token": token,
                    "form_url": canonical_url,
                    "form_name": info.get("name", ""),
                    "info": info,
                    "fetch_ms": fetch_ms,
                    "target_tasks": target_ids,
                    "started_tasks": [],
                    "pending_tasks": [],
                    "unsupported_tasks": [],
                }
                self.record_history(res)
                return res

            dry = (action == "dry_run")
            fields = info.get("fields") or []
            rules = info.get("rules") or {}
            ready_tasks = []
            pending_tasks = []
            unsupported_tasks = []

            for tid in target_ids:
                eff_cfg = self.manager.effective_config(tid)
                check = inspect_form_readiness(
                    eff_cfg, fields, rules,
                    smart_match=smart_match,
                    custom_aliases=custom_aliases,
                )
                t_obj = self.manager.get(tid)
                prof = (self.manager.profiles.get(t_obj.profile_id)
                        if (t_obj and t_obj.profile_id) else None)
                base_payload = dict(
                    task_payloads.get(tid) or (t_obj.cfg if t_obj else {})
                )
                base_payload.update(rush_overrides)
                base_payload.update({
                    "link": canonical_url,
                    "dry": dry,
                    "auto_reply": True,
                    "modify": False,
                    "smart_match": smart_match,
                    "custom_aliases": custom_aliases,
                })

                if check["unsupported_fields"]:
                    labels = "、".join(f["label"] for f in check["unsupported_fields"])
                    self.manager.log(
                        tid, "error",
                        f"❌ [{source_label}] 表单包含暂不支持自动填写的复杂字段：{labels}")
                    unsupported_tasks.append({
                        "task_id": tid,
                        "task_name": t_obj.name if t_obj else tid,
                        "fields": check["unsupported_fields"],
                    })
                elif check["ready"]:
                    ready_tasks.append((tid, base_payload))
                else:
                    missing_labels = "、".join(
                        f["label"] for f in check["missing_fields"])
                    self.manager.log(
                        tid, "warn",
                        f"⚠ [{source_label}] 表单「{info.get('name', '')}」需补充新字段"
                        f"（{missing_labels}），等待极速补填后开抢…")
                    pending_tasks.append({
                        "task_id": tid,
                        "task_name": t_obj.name if t_obj else tid,
                        "profile_id": t_obj.profile_id if t_obj else "",
                        "profile_name": prof["name"] if prof else "",
                        "chosen": check["chosen"],
                        "alias_hits": check["alias_hits"],
                        "missing_fields": check["missing_fields"],
                        "run_payload": base_payload,
                    })

            started_ids = []
            if not ready_tasks:
                ep.close()
            else:
                for idx, (tid, payload) in enumerate(ready_tasks):
                    task_ep = (ep if idx == 0
                               else self._acquire_endpoint(base_url, token))
                    mode_label = "演练" if dry else "冲刺开抢"
                    iv_txt = payload.get("interval", "0.05")
                    self.manager.log(
                        tid, "rush",
                        f"🚀 [{source_label}] 预读表单「{info.get('name', '')}」耗时 {fetch_ms:.0f}ms，"
                        f"字段齐全，按间隔 {iv_txt}s 立即启动{mode_label}！")
                    r = self.manager.start(
                        tid, payload, prefetched_form=info, endpoint=task_ep)
                    if r.get("ok"):
                        started_ids.append(tid)
                    elif idx == 0:
                        ep.close()

            res = {
                "ok": True,
                "ts": ts,
                "source": source_label,
                "stage": "dispatched",
                "dry": dry,
                "base_url": base_url,
                "token": token,
                "form_url": canonical_url,
                "form_name": info.get("name", ""),
                "info": info,
                "fetch_ms": fetch_ms,
                "target_tasks": target_ids,
                "started_tasks": started_ids,
                "pending_tasks": pending_tasks,
                "unsupported_tasks": unsupported_tasks,
            }
            self.record_history(res)
            return res
        finally:
            with self._lock:
                self._inflight_tokens.discard(token)

    def dispatch_async(self, base_url, token, form_url, options=None,
                       task_payloads=None, on_wake=None):
        """在后台守护线程中执行预拉取与多任务分发，完成后入队并立即唤醒 GUI。"""
        active_tid = str((options or {}).get("active_task") or "t1")

        def worker():
            result = self.execute_capture(
                base_url, token, form_url,
                options=options, task_payloads=task_payloads,
            )
            self.manager.queue.put(("watcher_result", active_tid, result))
            if callable(on_wake):
                try:
                    on_wake()
                except Exception:
                    pass

        t = threading.Thread(target=worker, daemon=True,
                             name=f"jsj-watcher-{token[:8]}")
        t.start()
        return t

    def complete_pending_tasks(self, capture_result, per_task_values,
                               sync_profile=True, rush_overrides=None):
        """接收极速补填弹窗提交的新字段值，写入各任务配置（及档案）并立即并行开抢。"""
        info = capture_result.get("info") or {}
        form_url = str(capture_result.get("form_url") or "")
        base_url = str(capture_result.get("base_url") or "")
        token = str(capture_result.get("token") or "")
        started = []
        errors = []

        for item in (capture_result.get("pending_tasks") or []):
            tid = item["task_id"]
            extra = dict((per_task_values or {}).get(tid) or {})
            self.manager.supplement_task_fields(
                tid, form_url, extra, sync_profile=bool(sync_profile))
            payload = dict(item.get("run_payload") or {})
            if isinstance(rush_overrides, dict):
                for key in ("lead", "interval", "timeout"):
                    if rush_overrides.get(key) not in (None, ""):
                        payload[key] = str(rush_overrides[key])
            payload["link"] = form_url
            eff_cfg = self.manager.effective_config(tid)
            check = inspect_form_readiness(
                eff_cfg, info.get("fields") or [], info.get("rules") or {},
                smart_match=bool(payload.get("smart_match", True)),
                custom_aliases=str(payload.get("custom_aliases") or ""),
            )
            if not check["ready"]:
                miss = "、".join(f["label"] for f in check["missing_fields"])
                errors.append(f"{item.get('task_name', tid)}：仍缺少【{miss}】")
                continue
            task_ep = (self._acquire_endpoint(base_url, token)
                       if base_url and token else None)
            self.manager.log(
                tid, "rush",
                f"🚀 [极速补填] 新字段已补齐%s，立即启动开抢！"
                % ("并同步回个人档案" if sync_profile and item.get("profile_id") else ""))
            r = self.manager.start(tid, payload, prefetched_form=info,
                                   endpoint=task_ep)
            if r.get("ok"):
                started.append(tid)
            else:
                errors.append(f"{item.get('task_name', tid)}：{r.get('error')}")

        return {"ok": not errors, "started_tasks": started, "errors": errors}
