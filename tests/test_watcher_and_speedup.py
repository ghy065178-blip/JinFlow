# -*- coding: utf-8 -*-
"""剪贴板极速监听、智能同义字段匹配、Keep-Alive 连接复用与非倒计时免校时回归测试。"""
import copy
import gc
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import queue
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT, ROOT / "src"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from jsj_desktop.core.endpoint import Endpoint
from jsj_desktop.core.engine import EventSink, RunConfig, TaskContext, run
from jsj_desktop.core.mapping import (
    config_to_chosen,
    inspect_form_readiness,
    match_config_to_chosen,
    normalize_field_label,
)
from jsj_desktop.tasks.manager import TaskManager
from jsj_desktop.watcher import (
    ClipboardTracker,
    WatcherCoordinator,
    extract_form_links,
    matches_keyword_filter,
)
from tests.helpers import FakeEndpoint, load_fixture

try:
    import tkinter as tk
    from jsj_desktop.ui.main_window import MainWindow
    HAS_TK = True
except ImportError:
    tk = None
    MainWindow = None
    HAS_TK = False


def _non_countdown_payload(extra_fields=None, rename_map=None):
    payload = copy.deepcopy(load_fixture())
    pf = payload["data"]["publishedForm"]
    pf["status"]["key"] = "opened"
    pf["interceptionSetting"]["byTimeRangeCloseRule"]["startTime"] = None
    nodes = pf["form"]["fields"]["nodes"]
    if rename_map:
        for node in nodes:
            if node.get("label") in rename_map:
                node["label"] = rename_map[node["label"]]
    if extra_fields:
        nodes.extend(extra_fields)
    return payload


class CountingEndpoint(Endpoint):
    """统计 CHECK_QUERY / 校时 / 提交调用次数的离线测试端点。"""

    def __init__(self, payload, submit_response=None, date_header=None):
        super().__init__("https://jsj.top", "EXAMPLE")
        self.payload = payload
        self.submit_response = submit_response or {
            "data": {"createPublishedFormEntry": {"entryToken": "entry-ok",
                                                  "errors": []}}
        }
        self.date_header = date_header
        self.check_calls = 0
        self.calibrate_calls = 0
        self.submit_calls = 0
        self.submitted_inputs = []
        self.closed = False

    def close(self):
        self.closed = True
        super().close()

    def post_json(self, req_payload, timeout=15):
        q = (req_payload.get("query") or "").strip()
        if q == "{ __typename }":
            self.calibrate_calls += 1
            return 200, {"data": {"__typename": "Query"}}, self.date_header
        if "createPublishedFormEntry" in q:
            self.submit_calls += 1
            self.submitted_inputs.append(
                (req_payload.get("variables") or {}).get("input") or {}
            )
            return 200, self.submit_response, self.date_header
        self.check_calls += 1
        return 200, self.payload, self.date_header


class ExtractorAndTrackerTest(unittest.TestCase):
    def test_extract_links_from_qq_announcement_and_bare_domains(self):
        msg = (
            "【学术讲座抢票通知】各位同学，今晚讲座报名现已开启："
            "https://jsj.top/f/AbCd12?from=qqgroup请抓紧填写！\n"
            "备用通道：sub.jinshuju.net/f/XyZ9876，重复链接 https://jsj.top/f/AbCd12"
        )
        links = extract_form_links(msg)
        self.assertEqual(links, [
            ("https://jsj.top", "AbCd12", "https://jsj.top/f/AbCd12"),
            ("https://sub.jinshuju.net", "XyZ9876",
             "https://sub.jinshuju.net/f/XyZ9876"),
        ])

    def test_clipboard_never_false_triggers_on_bare_words_or_other_urls(self):
        for text in (
            "",
            "2024000188",
            "HelloWorld123",
            "https://github.com/ghy065178-blip/JinFlow",
            "https://docs.qq.com/form/page/AbCdEf",
        ):
            self.assertEqual(extract_form_links(text), [], text)

    def test_tracker_seeds_initial_clipboard_and_deduplicates(self):
        tracker = ClipboardTracker()
        # 开启监听前剪贴板里已有的旧链接绝不误触
        tracker.seed("旧群通知 https://jsj.top/f/OldTok1")
        self.assertEqual(tracker.poll_text("旧群通知 https://jsj.top/f/OldTok1"), [])
        self.assertEqual(
            tracker.poll_text("转发旧链接 https://jsj.top/f/OldTok1")[0]["accepted"],
            False,
        )

        # 新复制的群链接立即命中一次
        ev1 = tracker.poll_text("新讲座开抢：https://jsj.top/f/NewTok2名额有限")
        self.assertEqual(len(ev1), 1)
        self.assertTrue(ev1[0]["accepted"])
        self.assertEqual(ev1[0]["token"], "NewTok2")

        # 剪贴板未变或同一 token 再次被刷屏复制时自动防重
        self.assertEqual(
            tracker.poll_text("新讲座开抢：https://jsj.top/f/NewTok2名额有限"), []
        )
        dup = tracker.poll_text("群友复读 https://jsj.top/f/NewTok2")
        self.assertEqual(len(dup), 1)
        self.assertFalse(dup[0]["accepted"])

        # 清空防重记录后，再次新复制可重新触发
        tracker.clear_seen(current_text="群友复读 https://jsj.top/f/NewTok2")
        self.assertEqual(tracker.poll_text("群友复读 https://jsj.top/f/NewTok2"), [])
        re_hit = tracker.poll_text("再次发布 https://jsj.top/f/NewTok2")
        self.assertTrue(re_hit[0]["accepted"])

    def test_keyword_include_and_exclude_filters(self):
        ok, _ = matches_keyword_filter(
            "博雅讲座报名 https://jsj.top/f/Tok111",
            include_keywords="讲座,论坛",
            exclude_keywords="测试,作废",
        )
        self.assertTrue(ok)
        ok2, reason2 = matches_keyword_filter(
            "【测试勿填】博雅讲座 https://jsj.top/f/Tok111",
            include_keywords="讲座",
            exclude_keywords="测试,作废",
        )
        self.assertFalse(ok2)
        self.assertIn("测试", reason2)


class SmartFieldMatchingTest(unittest.TestCase):
    def test_normalize_and_builtin_synonyms_respect_qualifier_guards(self):
        self.assertEqual(normalize_field_label("1. 您的手机号码（必填）："), "手机号码")
        self.assertEqual(normalize_field_label("紧急联系人电话（必填）"), "紧急联系人电话")

        fields = [
            {"api": "f1", "label": "1. 真实姓名 *", "typename": "Text",
             "required": True, "multi": False, "choices": []},
            {"api": "f2", "label": "学号/工号", "typename": "Text",
             "required": True, "multi": False, "choices": []},
            {"api": "f3", "label": "您的手机号码（必填）：", "typename": "Text",
             "required": True, "multi": False, "choices": []},
            {"api": "f4", "label": "紧急联系人电话", "typename": "Text",
             "required": True, "multi": False, "choices": []},
            {"api": "f5", "label": "学历层次", "typename": "Radio",
             "required": True, "multi": False,
             "choices": [("A1", "硕士"), ("A2", "博士")]},
        ]
        cfg = {
            "姓名": "<姓名占位>",
            "学号": "<学号占位>",
            "电话": "<电话占位>",
            "培养层次": "硕士",
        }
        # 默认旧函数保持严格精确匹配不变
        self.assertEqual(config_to_chosen(cfg, fields), {})

        chosen, hits = match_config_to_chosen(cfg, fields, smart_match=True)
        self.assertEqual(chosen["f1"], "<姓名占位>")
        self.assertEqual(chosen["f2"], "<学号占位>")
        self.assertEqual(chosen["f3"], "<电话占位>")
        self.assertNotIn("f4", chosen, "本人电话绝不能误填到紧急联系人电话")
        self.assertEqual(chosen["f5"], "A1")
        self.assertEqual(len(hits), 4)

        # 由于 f4（紧急联系人电话）必填且未命中，就绪检查应准确指出仅缺 f4
        readiness = inspect_form_readiness(cfg, fields, {}, smart_match=True)
        self.assertFalse(readiness["ready"])
        self.assertEqual([f["api"] for f in readiness["missing_fields"]], ["f4"])

    def test_custom_aliases_and_strict_choice_validation(self):
        fields = [
            {"api": "f1", "label": "校园虚拟短号", "typename": "Text",
             "required": True, "multi": False, "choices": []},
            {"api": "f2", "label": "校区", "typename": "Radio",
             "required": True, "multi": False,
             "choices": [("C1", "东校区"), ("C2", "西校区")]},
        ]
        cfg = {"短号": "<短号占位>", "所在校区": "南校区"}
        check = inspect_form_readiness(
            cfg, fields, {}, smart_match=True,
            custom_aliases="短号 = 校园虚拟短号, 集团短号",
        )
        self.assertEqual(check["chosen"]["f1"], "<短号占位>")
        self.assertNotIn("f2", check["chosen"], "选项不存在时绝不静默乱选")
        self.assertFalse(check["ready"])
        self.assertEqual([f["label"] for f in check["missing_fields"]], ["校区"])


class KeepAliveAndCalibrationSkipTest(unittest.TestCase):
    def test_http_keep_alive_reuses_single_tcp_connection_and_recovers_drop(self):
        stats = {"connections": 0, "requests": 0, "drop_next": False}

        class KeepAliveServer(ThreadingHTTPServer):
            def get_request(self):
                sock, addr = super().get_request()
                stats["connections"] += 1
                return sock, addr

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or "0")
                _ = self.rfile.read(length)
                stats["requests"] += 1
                if stats["drop_next"]:
                    stats["drop_next"] = False
                    self.close_connection = True
                    return
                body = json.dumps({"ok": True, "seq": stats["requests"]}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "keep-alive")
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_args):
                pass

        server = KeepAliveServer(("127.0.0.1", 0), Handler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with patch("urllib.request.getproxies", return_value={}):
                ep = Endpoint(f"http://127.0.0.1:{port}", "EXAMPLE", keep_alive=True)
                try:
                    for expected_seq in (1, 2, 3):
                        status, data, _ = ep.post_json({"ping": expected_seq}, timeout=5)
                        self.assertEqual(status, 200)
                        self.assertEqual(data["seq"], expected_seq)
                    # 3 次连续 GraphQL 请求全部复用同一条 TCP 连接
                    self.assertEqual(stats["connections"], 1)
                    self.assertEqual(ep.reused_requests, 2)

                    # 同一域名切换新表单 token 时保持热连接不关闭
                    ep.setup(f"http://127.0.0.1:{port}", "TOKEN2")
                    status, data, _ = ep.post_json({"ping": 4}, timeout=5)
                    self.assertEqual(status, 200)
                    self.assertEqual(stats["connections"], 1)

                    # 模拟服务端断开空闲连接：Endpoint 自动透明重连一次并成功
                    stats["drop_next"] = True
                    status, data, _ = ep.post_json({"ping": 5}, timeout=5)
                    self.assertEqual(status, 200)
                    self.assertEqual(stats["connections"], 2)
                finally:
                    ep.close()
        finally:
            server.shutdown()
            server.server_close()

    def test_non_countdown_and_prefetched_form_skip_calibration_and_double_fetch(self):
        from jsj_desktop.data.config_store import ConfigStore

        payload = _non_countdown_payload(
            rename_map={"电话": "手机号码"},
        )
        ep = CountingEndpoint(payload)
        with tempfile.TemporaryDirectory() as tmp:
            store = ConfigStore(Path(tmp) / "报名信息.json")
            store.write("https://jsj.top/f/EXAMPLE", {
                "姓名": "<姓名占位>",
                "学号": "<学号占位>",
                "培养层次": "硕士",
                "年级": "2024级",
                "班级": "甲班",
                "电话": "<电话占位>",
            })
            # 1) 预拉取一次
            prefetched = ep.fetch_form()
            self.assertEqual(ep.check_calls, 1)

            # 2) 运行引擎：复用预读结构 + 非倒计时跳过 6 次校时 → 0 次额外查询直接提交
            t0 = time.perf_counter()
            ctx = TaskContext(
                "t1", store,
                RunConfig(link="https://jsj.top/f/EXAMPLE", auto_reply=True),
                sink=EventSink(), endpoint=ep, prefetched_form=prefetched,
            )
            summary = run(ctx)
            elapsed = time.perf_counter() - t0

            self.assertTrue(summary["success"])
            self.assertEqual(ep.check_calls, 1, "不应二次重复请求表单结构")
            self.assertEqual(ep.calibrate_calls, 0, "非倒计时表单必须跳过 6 次校时")
            self.assertEqual(ep.submit_calls, 1)
            self.assertLess(elapsed, 0.4, "免校时冲刺不应包含 0.9s 校时休眠")
            self.assertTrue(ep.closed)

    def test_future_countdown_form_still_runs_full_clock_calibration(self):
        from jsj_desktop.data.config_store import ConfigStore

        # sample_form.json 的 startTime 为 2030-01-01，属于未来定时开放表单
        ep = CountingEndpoint(load_fixture())
        stop_ev = threading.Event()

        class StopOnWaitSink(EventSink):
            def state(self, **kwargs):
                if kwargs.get("state") == "waiting":
                    stop_ev.set()

        with tempfile.TemporaryDirectory() as tmp:
            store = ConfigStore(Path(tmp) / "报名信息.json")
            store.write("https://jsj.top/f/EXAMPLE", {
                "姓名": "<姓名占位>",
                "学号": "<学号占位>",
                "培养层次": "硕士",
                "年级": "2024级",
                "班级": "甲班",
                "电话": "<电话占位>",
            })
            ctx = TaskContext(
                "t1", store,
                RunConfig(link="https://jsj.top/f/EXAMPLE", auto_reply=True),
                sink=StopOnWaitSink(), endpoint=ep, stop_event=stop_ev,
            )
            with patch("time.sleep", return_value=None):
                summary = run(ctx)
            self.assertEqual(summary["state"], "stopped")
            self.assertEqual(ep.calibrate_calls, 6, "定时抢报表单仍保持完整 6 次校时")

    def test_already_opened_countdown_form_uses_fetch_date_and_skips_calibration(self):
        from datetime import datetime, timezone
        from jsj_desktop.data.config_store import ConfigStore

        payload = copy.deepcopy(load_fixture())
        payload["data"]["publishedForm"]["interceptionSetting"][
            "byTimeRangeCloseRule"]["startTime"] = "2020-01-01T10:00:00+08:00"
        now_gmt = datetime.now(timezone.utc).strftime("%a, %d %b %Y %H:%M:%S GMT")
        ep = CountingEndpoint(payload, date_header=now_gmt)
        with tempfile.TemporaryDirectory() as tmp:
            store = ConfigStore(Path(tmp) / "报名信息.json")
            store.write("https://jsj.top/f/EXAMPLE", {
                "姓名": "<姓名占位>", "学号": "<学号占位>",
                "培养层次": "硕士", "年级": "2024级", "班级": "甲班",
                "电话": "<电话占位>",
            })
            ctx = TaskContext(
                "t1", store,
                RunConfig(link="https://jsj.top/f/EXAMPLE", auto_reply=True),
                sink=EventSink(), endpoint=ep,
            )
            summary = run(ctx)
            self.assertTrue(summary["success"])
            self.assertEqual(ep.calibrate_calls, 0,
                             "已过开放时间的表单应利用 Date 头直冲，免去 6 次校时")
            self.assertEqual(ep.submit_calls, 1)


class MultiTaskWatcherCoordinatorTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.q = queue.Queue()
        self.manager = TaskManager(self.q, data_dir=Path(self.tmp.name))

    def tearDown(self):
        self.manager.stop_all()
        self.tmp.cleanup()

    def _wait_tasks_done(self, task_ids, timeout=5.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if all(not self.manager.get(tid).running for tid in task_ids):
                return
            time.sleep(0.01)
        self.fail("等待后台抢报线程结束超时")

    def test_multi_task_parallel_grab_with_single_prefetch_and_synonym_match(self):
        # 准备 3 个任务，分别绑定 3 套不同人员的档案（档案存「电话」，新表单问「联系电话」）
        t2 = self.manager.create("任务 2")["id"]
        t3 = self.manager.create("任务 3")["id"]
        tids = ["t1", t2, t3]
        for idx, tid in enumerate(tids, 1):
            p = self.manager.profiles.add(f"成员{idx}", {
                "姓名": f"<姓名占位{idx}>",
                "学号": f"<学号占位{idx}>",
                "培养层次": "硕士",
                "年级": "2024级",
                "班级": "甲班",
                "电话": f"<电话占位{idx}>",
            })
            pid = p["active"]
            self.manager.profiles.apply(pid, self.manager.get(tid).config_store, "")
            self.manager.bind_profile(tid, pid)

        payload = _non_countdown_payload(rename_map={"电话": "联系电话"})
        created_endpoints = []

        def factory(base_url, token):
            ep = CountingEndpoint(payload)
            ep.setup(base_url, token)
            created_endpoints.append(ep)
            return ep

        coord = WatcherCoordinator(self.manager, endpoint_factory=factory)
        res = coord.execute_capture(
            "https://jsj.top", "FastTok9", "https://jsj.top/f/FastTok9",
            options={"action": "auto_start", "target": "all_idle",
                     "active_task": "t1", "smart_match": True},
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["started_tasks"], tids)
        self.assertEqual(res["pending_tasks"], [])
        self._wait_tasks_done(tids)

        # 全程 3 个任务只发生过 1 次 CHECK_QUERY、0 次校时、各 1 次提交且数据完全隔离
        self.assertEqual(sum(ep.check_calls for ep in created_endpoints), 1)
        self.assertEqual(sum(ep.calibrate_calls for ep in created_endpoints), 0)
        self.assertEqual(sum(ep.submit_calls for ep in created_endpoints), 3)
        for idx, tid in enumerate(tids, 1):
            t = self.manager.get(tid)
            self.assertEqual(t.exit_code, 0)
            self.assertEqual(t.attributes["field_1"], f"<姓名占位{idx}>")
            self.assertEqual(t.attributes["field_6"], f"<电话占位{idx}>")

    def test_partial_immediate_rush_and_quick_fill_syncs_back_to_profiles(self):
        t2 = self.manager.create("任务 2")["id"]
        # 任务 1 已提前存有「微信号」与「参加校区」，任务 2 缺少这两项新字段
        p1 = self.manager.profiles.add("成员甲", {
            "姓名": "<甲>", "学号": "<学号甲>", "培养层次": "硕士",
            "年级": "2024级", "班级": "甲班", "电话": "<电话甲>",
            "微信号": "<微信甲>", "参加校区": "东校区",
        })["active"]
        self.manager.profiles.apply(p1, self.manager.get("t1").config_store, "")
        self.manager.bind_profile("t1", p1)

        p2 = self.manager.profiles.add("成员乙", {
            "姓名": "<乙>", "学号": "<学号乙>", "培养层次": "硕士",
            "年级": "2024级", "班级": "甲班", "电话": "<电话乙>",
        })["active"]
        self.manager.profiles.apply(p2, self.manager.get(t2).config_store, "")
        self.manager.bind_profile(t2, p2)

        payload = _non_countdown_payload(extra_fields=[
            {"__typename": "TextField", "label": "微信号", "apiCode": "field_wx",
             "type": "text", "validations": ["presence"]},
            {"__typename": "RadioButton", "label": "参加校区", "apiCode": "field_cp",
             "type": "radio", "validations": ["presence"],
             "choices": [{"value": "C1", "name": "东校区"},
                         {"value": "C2", "name": "西校区"}]},
        ])
        endpoints = []

        def factory(base_url, token):
            ep = CountingEndpoint(payload)
            ep.setup(base_url, token)
            endpoints.append(ep)
            return ep

        coord = WatcherCoordinator(self.manager, endpoint_factory=factory)
        res = coord.execute_capture(
            "https://jsj.top", "MixTok1", "https://jsj.top/f/MixTok1",
            options={"action": "auto_start", "target": "all_idle",
                     "active_task": "t1", "smart_match": True},
        )
        # 任务 1 无需等待任务 2 补填，已立即先行启动！
        self.assertEqual(res["started_tasks"], ["t1"])
        self.assertEqual([x["task_id"] for x in res["pending_tasks"]], [t2])
        self._wait_tasks_done(["t1"])
        self.assertEqual(self.manager.get("t1").attributes["field_wx"], "<微信甲>")
        self.assertEqual(self.manager.get("t1").attributes["field_cp"], "C1")

        # 极速补填提交时：漏填必填项会拦截提示，补齐后立即开抢并写回成员乙的档案
        bad = coord.complete_pending_tasks(res, {t2: {"微信号": "<微信乙>"}},
                                           sync_profile=True)
        self.assertFalse(bad["ok"])

        good = coord.complete_pending_tasks(
            res,
            {t2: {"微信号": "<微信乙>", "参加校区": "西校区"}},
            sync_profile=True,
        )
        self.assertTrue(good["ok"])
        self.assertEqual(good["started_tasks"], [t2])
        self._wait_tasks_done([t2])
        self.assertEqual(self.manager.get(t2).attributes["field_wx"], "<微信乙>")
        self.assertEqual(self.manager.get(t2).attributes["field_cp"], "C2")

        # 验证新填字段已同步持久化到成员乙的个人档案中，下次活动直接全自动
        updated_prof = self.manager.profiles.get(p2)
        self.assertEqual(updated_prof["values"]["微信号"], "<微信乙>")
        self.assertEqual(updated_prof["values"]["参加校区"], "西校区")


@unittest.skipUnless(HAS_TK, "当前 Python 未安装 Tcl/Tk")
class WatcherGuiIntegrationTest(unittest.TestCase):
    def test_header_toggle_watcher_dialog_and_quick_fill_dialog(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(
                os.environ, {"JSJ_DATA_DIR": tmp}):
            Path(tmp, "settings.json").write_text(
                json.dumps({"theme_mode": "dark", "check_update_on_startup": False}),
                encoding="utf-8",
            )
            try:
                win = MainWindow(data_dir=Path(tmp))
            except tk.TclError as exc:
                if "display" in str(exc).lower():
                    self.skipTest(str(exc))
                raise
            self.addCleanup(gc.collect)
            self.addCleanup(win.destroy)
            win.withdraw()

            # 顶栏一键开启极速监听并持久化
            self.assertFalse(win._watcher_enabled)
            win.watcher_toggle_btn.invoke()
            self.assertTrue(win._watcher_enabled)
            self.assertTrue(win.manager.settings.load()["watcher_enabled"])

            # 打开监听配置窗口并验证亮/暗主题切换不报错
            win._show_watcher()
            self.assertIsNotNone(win.watcher_window)
            win._set_header_theme("light")
            win._set_header_theme("dark")
            win.watcher_window._hide()

            # 模拟捕获到需要补填新字段的结果，验证极速补填弹窗渲染与提交回调
            payload = _non_countdown_payload(extra_fields=[
                {"__typename": "RadioButton", "label": "讲座场次",
                 "apiCode": "field_slot", "type": "radio",
                 "validations": ["presence"],
                 "choices": [{"value": "S1", "name": "第一场"},
                             {"value": "S2", "name": "第二场"}]},
            ])
            win.manager.write_config("t1", "", {
                "姓名": "<占位>", "学号": "<占位>", "培养层次": "硕士",
                "年级": "2024级", "班级": "甲班", "电话": "<占位>",
            })
            win.watcher_coordinator.endpoint_factory = (
                lambda base_url, token: FakeEndpoint(payload=payload)
            )
            capture = win.watcher_coordinator.execute_capture(
                "https://jsj.top", "GuiTok1", "https://jsj.top/f/GuiTok1",
                options={"action": "dry_run", "target": "active",
                         "active_task": "t1", "smart_match": True},
            )
            self.assertEqual(len(capture["pending_tasks"]), 1)
            win._handle_watcher_result(capture)
            qf = win.quick_fill_window
            self.assertIsNotNone(qf)
            self.assertIn("field_slot", qf._controls)
            qf._controls["field_slot"]["shared_var"].set("第二场")
            qf._submit()
            deadline = time.monotonic() + 3.0
            while win.manager.get("t1").running and time.monotonic() < deadline:
                win.update()
                time.sleep(0.01)
            self.assertEqual(win.manager.get("t1").attributes.get("field_slot"), "S2")

    def test_pinned_action_strip_rush_speed_presets_and_stop_buttons(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(
                os.environ, {"JSJ_DATA_DIR": tmp}):
            Path(tmp, "settings.json").write_text(
                json.dumps({"theme_mode": "dark", "check_update_on_startup": False}),
                encoding="utf-8",
            )
            try:
                win = MainWindow(data_dir=Path(tmp))
            except tk.TclError as exc:
                if "display" in str(exc).lower():
                    self.skipTest(str(exc))
                raise
            self.addCleanup(gc.collect)
            self.addCleanup(win.destroy)
            win.withdraw()

            # 1) 验证置顶固定操控条存在「启动脚本 / 脚本演练 / 停止 / 停止全部」且与左栏同步
            self.assertEqual(win.top_btn_start.cget("text"), "启动脚本")
            self.assertEqual(win.top_btn_dry.cget("text"), "脚本演练")
            self.assertEqual(win.top_btn_stop.cget("text"), "停止")
            self.assertEqual(win.top_btn_stop_all.cget("text"), "停止全部")
            self.assertEqual(str(win.top_btn_stop.cget("state")), "disabled")

            # 2) 验证冲刺速度档位在主界面、监听面板与持久化配置之间实时同步
            win._set_rush_interval("0.02")
            self.assertEqual(win.interval_var.get(), "0.02")
            self.assertEqual(win._rush_snapshot["interval"], "0.02")
            self.assertEqual(win.manager.settings.load()["watcher_interval"], "0.02")
            win._show_watcher()
            self.assertEqual(win.watcher_window.btn_start.cget("text"), "启动脚本")
            self.assertEqual(win.watcher_window.btn_dry.cget("text"), "脚本演练")
            self.assertEqual(win.watcher_window.btn_stop.cget("text"), "停止")
            win.watcher_window._apply_speed_preset("0.03")
            self.assertEqual(win.interval_var.get(), "0.03")
            self.assertEqual(win.manager.settings.load()["watcher_interval"], "0.03")

    def test_watcher_enabled_at_startup_preserves_saved_personal_info_and_link(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(
                os.environ, {"JSJ_DATA_DIR": tmp}):
            root = Path(tmp)
            # 模拟旧版本已保存好个人档案、报名信息、表单链接，并且开启了极速监听
            (root / "settings.json").write_text(
                json.dumps({
                    "theme_mode": "dark",
                    "check_update_on_startup": False,
                    "watcher_enabled": True,
                    "tasks": [{"id": "t1", "name": "任务 1", "profile_id": "p1"}],
                }, ensure_ascii=False),
                encoding="utf-8",
            )
            (root / "profiles.json").write_text(
                json.dumps({
                    "active": "p1",
                    "profiles": [{
                        "id": "p1",
                        "name": "旧版档案",
                        "values": {
                            "姓名": "<旧版姓名占位>",
                            "学号": "<旧版学号占位>",
                            "电话": "<旧版电话占位>",
                        },
                    }],
                }, ensure_ascii=False),
                encoding="utf-8",
            )
            t1_dir = root / "tasks" / "t1"
            t1_dir.mkdir(parents=True, exist_ok=True)
            (t1_dir / "报名信息.json").write_text(
                json.dumps({
                    "表单链接": "https://jsj.top/f/EXAMPLE",
                    "姓名": "<旧版姓名占位>",
                    "学号": "<旧版学号占位>",
                    "电话": "<旧版电话占位>",
                }, ensure_ascii=False),
                encoding="utf-8",
            )
            try:
                win = MainWindow(data_dir=root)
            except tk.TclError as exc:
                if "display" in str(exc).lower():
                    self.skipTest(str(exc))
                raise
            self.addCleanup(gc.collect)
            self.addCleanup(win.destroy)
            win.withdraw()

            # 启动时即便 watcher_enabled=True，已保存的个人资料与表单链接绝不能被清空！
            self.assertEqual(win.link_var.get(), "https://jsj.top/f/EXAMPLE")
            self.assertEqual(win.cfg.get("姓名"), "<旧版姓名占位>")
            self.assertEqual(win.cfg.get("学号"), "<旧版学号占位>")
            self.assertEqual(win.cfg.get("电话"), "<旧版电话占位>")
            self.assertEqual(win._selected_profile_id(), "p1")
            self.assertEqual(len(win.profiles_lib["profiles"]), 1)

            # 即使在字段控件为空时触发静默保存，也不得清空磁盘上已保存的个人资料
            win.field_widgets.clear()
            self.assertTrue(win._save_config(silent=True))
            on_disk = json.loads((t1_dir / "报名信息.json").read_text(encoding="utf-8"))
            self.assertEqual(on_disk.get("姓名"), "<旧版姓名占位>")
            self.assertEqual(on_disk.get("学号"), "<旧版学号占位>")

    def test_empty_config_auto_recovers_from_backup_and_active_profile(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            q = queue.Queue()
            t1_dir = root / "tasks" / "t1"
            t1_dir.mkdir(parents=True, exist_ok=True)
            # 模拟曾受初版 2.3.0 影响的场景：报名信息.json 被写成空壳，但 backup.json 与 profiles.json 仍在
            (t1_dir / "报名信息.json").write_text(
                json.dumps({"表单链接": ""}, ensure_ascii=False),
                encoding="utf-8",
            )
            (t1_dir / "报名信息.backup.json").write_text(
                json.dumps({
                    "表单链接": "https://jsj.top/f/EXAMPLE",
                    "姓名": "<备份姓名占位>",
                    "学号": "<备份学号占位>",
                }, ensure_ascii=False),
                encoding="utf-8",
            )
            (root / "profiles.json").write_text(
                json.dumps({
                    "active": "p1",
                    "profiles": [{
                        "id": "p1",
                        "name": "旧版档案",
                        "values": {"电话": "<档案电话占位>"},
                    }],
                }, ensure_ascii=False),
                encoding="utf-8",
            )
            mgr = TaskManager(q, data_dir=root)
            try:
                eff = mgr.effective_config("t1")
                self.assertEqual(eff.get("表单链接"), "https://jsj.top/f/EXAMPLE")
                self.assertEqual(eff.get("姓名"), "<备份姓名占位>")
                self.assertEqual(eff.get("学号"), "<备份学号占位>")
                self.assertEqual(eff.get("电话"), "<档案电话占位>")

                # 再次写入空配置时，非空备份文件不得被空文件覆盖破坏
                mgr.get("t1").config_store.write("", {})
                backup_after = mgr.get("t1").config_store.read_backup()
                self.assertEqual(backup_after.get("姓名"), "<备份姓名占位>")
            finally:
                mgr.stop_all()


class NativeClipboardAndInstantStopTest(unittest.TestCase):
    def test_zero_width_chars_and_sequence_based_recopy_response(self):
        from jsj_desktop.watcher import (
            NativeClipboardMonitor,
            prevent_background_throttling,
        )

        # QQ 富文本常见的零宽空格不能破坏链接提取
        dirty = "报名通知\u200b：https://\u200bjsj.top/f/ZwTok88\ufeff快抢"
        self.assertEqual(
            extract_form_links(dirty),
            [("https://jsj.top", "ZwTok88", "https://jsj.top/f/ZwTok88")],
        )

        # 后台防降频/防 App Nap 接口在当前平台安全可调
        self.assertIsInstance(prevent_background_throttling(), bool)

        tracker = ClipboardTracker()
        # 开启监听前剪贴板已有某链接（seq=100）：作为基线不误触
        tracker.seed("https://jsj.top/f/SameTok9", seq=100)
        self.assertEqual(
            tracker.poll_event("https://jsj.top/f/SameTok9", seq=100), []
        )

        # 用户切到 QQ 对同一条链接点了一次「复制」（系统序列号递增为 101）→ 必须立即触发！
        ev1 = tracker.poll_event(
            "https://jsj.top/f/SameTok9", seq=101,
            active_tokens=set(), debounce_seconds=0.5,
        )
        self.assertEqual(len(ev1), 1)
        self.assertTrue(ev1[0]["accepted"])

        # 0.1s 内手抖连按第二次 Ctrl+C（seq=102）→ 防抖拦截并给出明确原因（不静默）
        ev2 = tracker.poll_event(
            "https://jsj.top/f/SameTok9", seq=102,
            active_tokens=set(), debounce_seconds=0.5,
        )
        self.assertFalse(ev2[0]["accepted"])
        self.assertIn("防连按", ev2[0]["reason"])

        # 任务仍在运行该表单时再复制（seq=103）→ 提示正在运行中
        ev3 = tracker.poll_event(
            "https://jsj.top/f/SameTok9", seq=103,
            active_tokens={"SameTok9"}, debounce_seconds=0.0,
        )
        self.assertFalse(ev3[0]["accepted"])
        self.assertIn("运行中", ev3[0]["reason"])

        # 任务停止/结束后，用户再次复制同一链接（seq=104）→ 立即再次触发！
        ev4 = tracker.poll_event(
            "https://jsj.top/f/SameTok9", seq=104,
            active_tokens=set(), debounce_seconds=0.0,
        )
        self.assertTrue(ev4[0]["accepted"])

        # 验证后台守护监听器可通过注入 fallback_reader 在毫秒级捕获变更
        captured = []
        done = threading.Event()
        box = {"text": "初始无链接"}

        def on_change(text, seq):
            captured.append((text, seq))
            done.set()

        mon = NativeClipboardMonitor(
            on_clipboard_change=on_change,
            interval=0.01,
            fallback_reader=lambda: box["text"],
        )
        mon._backend = None  # 强制走可注入通道做跨平台确定性测试
        try:
            mon.start()
            t0 = time.perf_counter()
            box["text"] = "群通知 https://jsj.top/f/FastBg1"
            self.assertTrue(done.wait(0.3), "后台剪贴板线程未在预期毫秒级时间内响应")
            self.assertLess(time.perf_counter() - t0, 0.25)
            self.assertIn("FastBg1", captured[0][0])
        finally:
            mon.stop()

    def test_instant_stop_aborts_blocking_network_socket_immediately(self):
        entered_request = threading.Event()
        release_server = threading.Event()

        class HangingHandler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or "0")
                _ = self.rfile.read(length)
                entered_request.set()
                # 模拟网络卡死/长耗时阻塞 10 秒
                release_server.wait(10.0)
                try:
                    body = b'{"data":{"publishedForm":null}}'
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                except OSError:
                    pass

            def log_message(self, *_args):
                pass

        class QuietServer(ThreadingHTTPServer):
            def handle_error(self, *_args):
                pass

        server = QuietServer(("127.0.0.1", 0), HangingHandler)
        port = server.server_address[1]
        srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
        srv_thread.start()
        tmp = tempfile.TemporaryDirectory()
        q = queue.Queue()
        manager = TaskManager(q, data_dir=Path(tmp.name))
        try:
            with patch("urllib.request.getproxies", return_value={}):
                ep = Endpoint(f"http://127.0.0.1:{port}", "HangTok1",
                              keep_alive=True)
                ep.set_from_link = lambda _text: True
                r = manager.start(
                    "t1",
                    {"link": f"http://127.0.0.1:{port}/f/HangTok1",
                     "auto_reply": True},
                    endpoint=ep,
                )
                self.assertTrue(r["ok"])
                self.assertTrue(entered_request.wait(2.0), "请求未到达测试服务器")
                self.assertTrue(manager.get("t1").running)

                # 点击停止：必须毫秒级打断底层阻塞 Socket，绝不等 10 秒超时！
                t0 = time.perf_counter()
                stop_res = manager.stop("t1")
                stop_call_elapsed = time.perf_counter() - t0
                self.assertTrue(stop_res["ok"])
                self.assertFalse(manager.get("t1").running,
                                 "点击停止后任务状态必须立即变为非运行")
                self.assertLess(stop_call_elapsed, 0.1,
                                "stop() 不得阻塞主线程")

                manager.get("t1").thread.join(timeout=1.0)
                self.assertFalse(manager.get("t1").thread.is_alive(),
                                 "后台线程未在 Socket abort 后立即退出")
        finally:
            release_server.set()
            manager.stop_all()
            server.shutdown()
            server.server_close()
            tmp.cleanup()

    def test_quick_mode_preserves_custom_rush_speed_interval(self):
        from jsj_desktop.data.config_store import ConfigStore

        class CollectLogs(EventSink):
            def __init__(self):
                self.logs = []

            def log(self, level, text):
                self.logs.append(text)

        payload = _non_countdown_payload()
        ep = CountingEndpoint(payload)
        sink = CollectLogs()
        with tempfile.TemporaryDirectory() as tmp:
            store = ConfigStore(Path(tmp) / "报名信息.json")
            store.write("https://jsj.top/f/EXAMPLE", {
                "姓名": "<姓名占位>", "学号": "<学号占位>",
                "培养层次": "硕士", "年级": "2024级", "班级": "甲班",
                "电话": "<电话占位>",
            })
            ctx = TaskContext(
                "t1", store,
                RunConfig(link="https://jsj.top/f/EXAMPLE", quick=True,
                          lead="-2", interval="0.02", timeout="25",
                          auto_reply=True),
                sink=sink, endpoint=ep,
            )
            summary = run(ctx)
            self.assertTrue(summary["success"])
            joined = "\n".join(sink.logs)
            self.assertIn("间隔 0.02s", joined,
                          "--quick 模式不得覆盖用户设定的冲刺间隔速度")


if __name__ == "__main__":
    unittest.main()
