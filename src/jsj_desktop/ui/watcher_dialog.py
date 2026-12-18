# -*- coding: utf-8 -*-
"""剪贴板极速监听配置面板与多任务新字段极速补填弹窗（Chrono Carbon 主题）。"""
import tkinter as tk
from tkinter import (BOTH, END, LEFT, RIGHT, X, Y, BooleanVar, StringVar, ttk)
import webbrowser

from ..core.mapping import is_likely_personal_field
from ..core.rules import is_visible
from .theme import PALETTE, font_family
from .widgets import ScrollableFrame, SpecularBar

ACTION_CHOICES = (
    ("auto_start", "自动填入并立即开抢（推荐 · 突发非倒计时秒抢）"),
    ("fill_only", "仅自动填入并预读表单（不自动启动）"),
    ("dry_run", "自动演练自检（--dry-run，只验证不真实提交）"),
)

TARGET_CHOICES = (
    ("all_idle", "全部空闲任务并行开抢（多人多档案同时抢）"),
    ("active", "仅当前选中的单个任务"),
)

SPEED_PRESETS = (
    ("极速 0.02s", "0.02"),
    ("高频 0.03s", "0.03"),
    ("标准 0.05s", "0.05"),
    ("稳健 0.10s", "0.10"),
)


def bring_window_to_front(win):
    """跨平台（Windows / macOS）将窗口唤醒并短暂置顶，方便在 QQ 界面复制后直接补填。"""
    try:
        win.deiconify()
        win.lift()
        win.attributes("-topmost", True)
        win.after(260, lambda: _safe_untopmost(win))
        win.focus_force()
    except tk.TclError:
        pass


def _safe_untopmost(win):
    try:
        if win.winfo_exists():
            win.attributes("-topmost", False)
    except tk.TclError:
        pass


def _clear_cb_selection(widget):
    try:
        widget.selection_clear()
    except (tk.TclError, AttributeError):
        pass


class WatcherDialog(tk.Toplevel):
    """剪贴板极速监听配置、冲刺速度调节、手动启停演练与最近捕获历史窗口。"""

    def __init__(self, parent, on_change=None, on_replay=None,
                 on_clear_dedup=None):
        super().__init__(parent)
        self.parent = parent
        self.on_change = on_change
        self.on_replay = on_replay
        self.on_clear_dedup = on_clear_dedup
        self.title("剪贴板极速监听 · 冲刺调速与秒级抢报")
        self.geometry("760x740")
        self.minsize(680, 620)
        self.configure(bg=PALETTE["bg"])
        self.transient(parent)

        self.enabled_var = BooleanVar(value=False)
        self.action_var = StringVar(value=ACTION_CHOICES[0][1])
        self.target_var = StringVar(value=TARGET_CHOICES[0][1])
        self.smart_match_var = BooleanVar(value=True)
        self.sync_profile_var = BooleanVar(value=True)
        self.open_browser_var = BooleanVar(value=True)
        self.include_kw_var = StringVar()
        self.exclude_kw_var = StringVar()
        self.status_var = StringVar(value="")
        self._history_items = []

        self._build()
        self.protocol("WM_DELETE_WINDOW", self._hide)
        self.load_from_settings()
        self.sync_run_buttons()

    def retheme(self):
        self.configure(bg=PALETTE["bg"])
        if hasattr(self, "aliases_text"):
            self.aliases_text.configure(
                bg=PALETTE["input"], fg=PALETTE["text"],
                insertbackground=PALETTE["text"])

    def _build(self):
        SpecularBar(self, height=2, bg_key="bg").pack(fill=X, padx=16, pady=(2, 0))
        head = ttk.Frame(self, style="Header.TFrame", padding=(14, 10))
        head.pack(fill=X, padx=16, pady=(8, 6))
        ttk.Label(head, text="剪贴板极速监听 · 后台常驻秒级响应",
                  style="HeaderTitle.TLabel").pack(anchor="w")
        ttk.Label(
            head,
            text="采用系统原生剪贴板中断 + 后台防休眠 + HTTPS 热连接池：即使软件长时间放在后台，"
                 "在 QQ 群点「复制」也能毫秒级预读并按下方冲刺速度开抢。",
            style="HeaderMuted.TLabel", wraplength=700, justify=LEFT,
        ).pack(anchor="w", pady=(4, 0))

        # ---- 1) 监听开关与联动策略 ----
        core = ttk.LabelFrame(self, text="监听开关与联动策略", padding=10)
        core.pack(fill=X, padx=16, pady=(2, 6))
        core.columnconfigure(1, weight=1)

        self.enabled_cb = ttk.Checkbutton(
            core,
            text="开启剪贴板极速监听（后台防休眠常驻，忽略开启前旧剪贴板，新复制即刻触发）",
            variable=self.enabled_var,
            style="Card.TCheckbutton",
            command=self._save_and_notify,
        )
        self.enabled_cb.grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 6))

        self.mutex_hint_lbl = ttk.Label(
            core,
            text="⚠ 已开启 OneBot v11 协议监听（NapCatQQ / LLOneBot），剪贴板极速监听已自动关闭并禁用；"
                 "关闭 OneBot 插件后可重新启用。",
            style="Warnbox.TLabel",
            wraplength=680,
            justify=LEFT,
            padding=(8, 6),
        )
        self.mutex_hint_lbl.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(6, 0))
        self.mutex_hint_lbl.grid_remove()

        ttk.Label(core, text="捕获后动作", style="CardKey.TLabel", width=13).grid(
            row=1, column=0, sticky="w", pady=3)
        self.action_cb = ttk.Combobox(
            core, textvariable=self.action_var, state="readonly",
            values=[label for _k, label in ACTION_CHOICES])
        self.action_cb.grid(row=1, column=1, sticky="ew", pady=3)
        self.action_cb.bind("<<ComboboxSelected>>", self._on_combo_changed)

        ttk.Label(core, text="目标任务范围", style="CardKey.TLabel", width=13).grid(
            row=2, column=0, sticky="w", pady=3)
        self.target_cb = ttk.Combobox(
            core, textvariable=self.target_var, state="readonly",
            values=[label for _k, label in TARGET_CHOICES])
        self.target_cb.grid(row=2, column=1, sticky="ew", pady=3)
        self.target_cb.bind("<<ComboboxSelected>>", self._on_combo_changed)

        # ---- 2) 冲刺参数（控制冲刺速度）+ 启动脚本 / 脚本演练 / 停止 ----
        rush = ttk.LabelFrame(
            self, text="冲刺参数与脚本启停控制（与主界面实时同步，可自由控制冲刺速度）",
            padding=10,
        )
        rush.pack(fill=X, padx=16, pady=(0, 6))
        param_row = ttk.Frame(rush, style="Card.TFrame")
        param_row.pack(fill=X)
        for col, (lbl, var) in enumerate((
            ("提前量(秒)", self.parent.lead_var),
            ("间隔(秒) · 越小越快", self.parent.interval_var),
            ("时长(秒)", self.parent.timeout_var),
        )):
            param_row.columnconfigure(col, weight=1, uniform="w-rush")
            cell = ttk.Frame(param_row, style="Card.TFrame")
            cell.grid(row=0, column=col, sticky="ew",
                      padx=(0 if col == 0 else 6, 0 if col == 2 else 6))
            ttk.Label(cell, text=lbl, style="InsetKey.TLabel").pack(anchor="w")
            ent = ttk.Entry(cell, textvariable=var, style="Param.TEntry")
            ent.pack(fill=X, pady=(2, 0))
            ent.bind("<FocusOut>", lambda _e: self._save_and_notify())

        preset_row = ttk.Frame(rush, style="Card.TFrame")
        preset_row.pack(fill=X, pady=(8, 6))
        ttk.Label(preset_row, text="冲刺速度档位：",
                  style="CardMuted.TLabel").pack(side=LEFT, padx=(0, 6))
        for label, val in SPEED_PRESETS:
            ttk.Button(
                preset_row, text=label, style="Sm.TButton",
                command=lambda v=val: self._apply_speed_preset(v),
            ).pack(side=LEFT, padx=2)

        ctrl_row = ttk.Frame(rush, style="Card.TFrame")
        ctrl_row.pack(fill=X, pady=(4, 0))
        ctrl_row.columnconfigure(0, weight=12)
        ctrl_row.columnconfigure(1, weight=10)
        ctrl_row.columnconfigure(2, weight=10)
        self.btn_start = ttk.Button(
            ctrl_row, text="启动脚本", style="Primary.TButton",
            command=lambda: self.parent._start(False))
        self.btn_start.grid(row=0, column=0, sticky="ew", padx=(0, 6))
        self.btn_dry = ttk.Button(
            ctrl_row, text="脚本演练",
            command=lambda: self.parent._start(True))
        self.btn_dry.grid(row=0, column=1, sticky="ew", padx=(0, 6))
        self.btn_stop = ttk.Button(
            ctrl_row, text="停止", style="Danger.TButton",
            command=self.parent._stop_running_tasks)
        self.btn_stop.grid(row=0, column=2, sticky="ew")

        # ---- 3) 字段变化适配与防误触过滤 ----
        adapt = ttk.LabelFrame(self, text="字段变化适配与防误触过滤", padding=10)
        adapt.pack(fill=X, padx=16, pady=(0, 6))
        adapt.columnconfigure(1, weight=1)

        ttk.Checkbutton(
            adapt,
            text="启用字段标签智能同义匹配（如「电话↔手机号码」「学院↔所在院系」自动对齐）",
            variable=self.smart_match_var,
            style="Card.TCheckbutton",
            command=self._save_and_notify,
        ).grid(row=0, column=0, columnspan=2, sticky="w")
        ttk.Checkbutton(
            adapt,
            text="遇到新字段弹窗补填后，默认同步保存回各任务绑定的个人档案",
            variable=self.sync_profile_var,
            style="Card.TCheckbutton",
            command=self._save_and_notify,
        ).grid(row=1, column=0, columnspan=2, sticky="w", pady=(4, 0))
        ttk.Checkbutton(
            adapt,
            text="表单启用了验证码时，自动调用系统浏览器打开链接兜底",
            variable=self.open_browser_var,
            style="Card.TCheckbutton",
            command=self._save_and_notify,
        ).grid(row=2, column=0, columnspan=2, sticky="w", pady=(4, 6))

        ttk.Label(adapt, text="必须含关键词", style="CardKey.TLabel", width=13).grid(
            row=3, column=0, sticky="w", pady=2)
        inc_entry = ttk.Entry(adapt, textvariable=self.include_kw_var)
        inc_entry.grid(row=3, column=1, sticky="ew", pady=2)
        inc_entry.bind("<FocusOut>", lambda _e: self._save_and_notify())

        ttk.Label(adapt, text="排除关键词", style="CardKey.TLabel", width=13).grid(
            row=4, column=0, sticky="w", pady=2)
        exc_entry = ttk.Entry(adapt, textvariable=self.exclude_kw_var)
        exc_entry.grid(row=4, column=1, sticky="ew", pady=2)
        exc_entry.bind("<FocusOut>", lambda _e: self._save_and_notify())

        ttk.Label(adapt, text="自定义同义词", style="CardKey.TLabel", width=13).grid(
            row=5, column=0, sticky="nw", pady=(4, 2))
        alias_wrap = ttk.Frame(adapt, style="Card.TFrame")
        alias_wrap.grid(row=5, column=1, sticky="ew", pady=(4, 2))
        self.aliases_text = tk.Text(
            alias_wrap, height=2, wrap="word",
            bg=PALETTE["input"], fg=PALETTE["text"],
            insertbackground=PALETTE["text"],
            font=(font_family(), 9), relief="flat", padx=8, pady=4)
        self.aliases_text.pack(fill=X)
        self.aliases_text.bind("<FocusOut>", lambda _e: self._save_and_notify())

        # ---- 4) 本次会话捕获记录 ----
        hist = ttk.LabelFrame(self, text="本次会话捕获记录", padding=8)
        hist.pack(fill=BOTH, expand=True, padx=16, pady=(0, 6))
        cols = ("ts", "form", "result")
        self.tree = ttk.Treeview(hist, columns=cols, show="headings", height=4)
        self.tree.heading("ts", text="时间")
        self.tree.heading("form", text="表单 / 链接")
        self.tree.heading("result", text="分发状态")
        self.tree.column("ts", width=78, stretch=False, anchor="w")
        self.tree.column("form", width=280, anchor="w")
        self.tree.column("result", width=310, anchor="w")
        sb = ttk.Scrollbar(hist, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side=LEFT, fill=BOTH, expand=True)
        sb.pack(side=RIGHT, fill=Y, padx=(4, 0))

        bar = ttk.Frame(self, padding=(16, 0, 16, 12))
        bar.pack(fill=X)
        ttk.Button(bar, text="清空防重记录",
                   command=self._clear_dedup).pack(side=LEFT)
        ttk.Button(bar, text="重新触发选中项",
                   command=self._replay_selected).pack(side=LEFT, padx=8)
        ttk.Label(bar, textvariable=self.status_var,
                  style="CardHint.TLabel").pack(side=LEFT, padx=6)
        ttk.Button(bar, text="关闭", command=self._hide).pack(side=RIGHT)
        ttk.Button(bar, text="保存设置", style="Primary.TButton",
                   command=self._save_and_notify).pack(side=RIGHT, padx=8)

    def _apply_speed_preset(self, interval_value):
        self.parent.interval_var.set(str(interval_value))
        self._save_and_notify()

    def sync_run_buttons(self):
        t = self.parent.manager.get(self.parent.active_task)
        active_running = bool(t and t.running)
        any_running = self.parent.manager.any_running()
        try:
            self.btn_start.configure(state="disabled" if active_running else "normal")
            self.btn_dry.configure(state="disabled" if active_running else "normal")
            self.btn_stop.configure(
                state="normal" if (active_running or any_running) else "disabled")
        except tk.TclError:
            pass

    def _on_combo_changed(self, event):
        _clear_cb_selection(event.widget)
        self._save_and_notify()

    def _selected_code(self, choices, text, fallback):
        for code, label in choices:
            if label == text:
                return code
        return fallback

    def _label_for_code(self, choices, code):
        for k, label in choices:
            if k == code:
                return label
        return choices[0][1]

    def sync_mutex_state(self, onebot_enabled):
        blocked = bool(onebot_enabled)
        try:
            if blocked:
                self.enabled_var.set(False)
                self.enabled_cb.configure(state="disabled")
                self.mutex_hint_lbl.grid()
            else:
                self.enabled_cb.configure(state="normal")
                self.mutex_hint_lbl.grid_remove()
        except tk.TclError:
            pass

    def load_from_settings(self):
        s = self.parent.manager.settings.load()
        onebot_on = bool(s.get("onebot_enabled", False))
        self.enabled_var.set(False if onebot_on else bool(s.get("watcher_enabled", False)))
        self.action_var.set(self._label_for_code(
            ACTION_CHOICES, s.get("watcher_action", "auto_start")))
        self.target_var.set(self._label_for_code(
            TARGET_CHOICES, s.get("watcher_target", "all_idle")))
        self.smart_match_var.set(bool(s.get("watcher_smart_match", True)))
        self.sync_profile_var.set(bool(s.get("watcher_sync_profile", True)))
        self.open_browser_var.set(bool(s.get("watcher_open_browser_on_captcha", True)))
        self.include_kw_var.set(str(s.get("watcher_include_keywords") or ""))
        self.exclude_kw_var.set(str(s.get("watcher_exclude_keywords") or ""))
        self.aliases_text.delete("1.0", END)
        self.aliases_text.insert("1.0", str(s.get("watcher_custom_aliases") or ""))
        _clear_cb_selection(self.action_cb)
        _clear_cb_selection(self.target_cb)
        self.sync_mutex_state(onebot_on)

    def collect_settings(self):
        return {
            "watcher_enabled": bool(self.enabled_var.get()),
            "watcher_action": self._selected_code(
                ACTION_CHOICES, self.action_var.get(), "auto_start"),
            "watcher_target": self._selected_code(
                TARGET_CHOICES, self.target_var.get(), "all_idle"),
            "watcher_smart_match": bool(self.smart_match_var.get()),
            "watcher_sync_profile": bool(self.sync_profile_var.get()),
            "watcher_open_browser_on_captcha": bool(self.open_browser_var.get()),
            "watcher_include_keywords": self.include_kw_var.get().strip(),
            "watcher_exclude_keywords": self.exclude_kw_var.get().strip(),
            "watcher_custom_aliases": self.aliases_text.get("1.0", END).strip(),
            "watcher_lead": self.parent.lead_var.get().strip() or "-6",
            "watcher_interval": self.parent.interval_var.get().strip() or "0.05",
            "watcher_timeout": self.parent.timeout_var.get().strip() or "40",
        }

    def _save_and_notify(self):
        data = self.parent.manager.settings.load()
        collected = self.collect_settings()
        if bool(data.get("onebot_enabled", False)) and collected.get("watcher_enabled"):
            collected["watcher_enabled"] = False
            self.enabled_var.set(False)
            self.status_var.set("⚠ OneBot 插件开启中，剪贴板监听已互斥禁用")
        else:
            self.status_var.set("✓ 设置与冲刺参数已保存")
        data.update(collected)
        self.parent.manager.settings.save(data)
        if callable(self.on_change):
            self.on_change(data)

    def refresh_history(self, items, seen_count=0):
        self._history_items = list(items or [])
        self.tree.delete(*self.tree.get_children())
        for idx, item in enumerate(self._history_items):
            title = item.get("form_name") or item.get("form_url") or item.get("token") or "—"
            stage = item.get("stage", "")
            if stage == "dispatched":
                started = len(item.get("started_tasks") or [])
                pending = len(item.get("pending_tasks") or [])
                summary = f"已启动 {started} 个任务" + (
                    f"，{pending} 个待补填" if pending else "")
            elif stage == "filled_only":
                summary = f"已填入 {len(item.get('target_tasks') or [])} 个任务"
            else:
                summary = str(item.get("error") or stage)
            self.tree.insert("", END, iid=str(idx),
                             values=(item.get("ts", ""), title, summary))
        self.status_var.set(f"本次防抖记录：{seen_count} 个链接")

    def _clear_dedup(self):
        if callable(self.on_clear_dedup):
            self.on_clear_dedup()

    def _replay_selected(self):
        sel = self.tree.selection()
        if not sel:
            self.status_var.set("请先在列表中选中一条记录")
            return
        idx = int(sel[0])
        if 0 <= idx < len(self._history_items) and callable(self.on_replay):
            self.on_replay(self._history_items[idx])

    def show(self):
        self.load_from_settings()
        self.sync_run_buttons()
        self.deiconify()
        self.lift()

    def _hide(self):
        self._save_and_notify()
        self.withdraw()


class QuickFillDialog(tk.Toplevel):
    """新表单缺项极速补填弹窗：公共新字段一次填写全员复用，个人信息按任务分填，回车立即全员开抢。"""

    def __init__(self, parent, capture_result, sync_profile_default=True,
                 on_submit=None):
        super().__init__(parent)
        self.parent = parent
        self.capture = dict(capture_result or {})
        self.info = dict(self.capture.get("info") or {})
        self.fields = list(self.info.get("fields") or [])
        self.rules = dict(self.info.get("rules") or {})
        self.pending = list(self.capture.get("pending_tasks") or [])
        self.on_submit = on_submit

        form_name = self.info.get("name") or "本次活动表单"
        self.title(f"极速补填新字段 · {form_name}")
        self.geometry("680x580")
        self.minsize(560, 420)
        self.configure(bg=PALETTE["bg"])
        self.transient(parent)

        self.sync_profile_var = BooleanVar(value=bool(sync_profile_default))
        self.error_var = StringVar(value="")
        self._controls = {}

        self._build()
        self._refresh_dynamic_visibility()
        self.bind("<Return>", self._on_enter_key)
        self.protocol("WM_DELETE_WINDOW", self.destroy)
        bring_window_to_front(parent)
        bring_window_to_front(self)
        try:
            self.bell()
        except tk.TclError:
            pass

    def _build(self):
        SpecularBar(self, height=2, bg_key="bg").pack(fill=X, padx=16, pady=(2, 0))
        head = ttk.Frame(self, style="Header.TFrame", padding=(14, 10))
        head.pack(fill=X, padx=16, pady=(8, 6))
        form_name = self.info.get("name") or self.capture.get("form_url") or "新表单"
        open_dt = self.info.get("open_dt")
        open_desc = (open_dt.strftime("定时开放：%Y-%m-%d %H:%M:%S")
                     if hasattr(open_dt, "strftime") and open_dt
                     else "非倒计时 · 补齐后立即冲刺提交")
        ttk.Label(head, text=f"⚡ 发现本次表单新增/变动字段 · {form_name}",
                  style="HeaderTitle.TLabel", wraplength=620).pack(anchor="w")

        started_n = len(self.capture.get("started_tasks") or [])
        pending_n = len(self.pending)
        note = f"{open_desc} · 待补填任务 {pending_n} 个"
        if started_n:
            note = f"✓ 已有 {started_n} 个字段齐全的任务先行开冲！其余 {pending_n} 个任务补齐下方新字段即刻跟进（{open_desc}）"
        ttk.Label(head, text=note, style="HeaderMuted.TLabel",
                  wraplength=620, justify=LEFT).pack(anchor="w", pady=(4, 0))

        self.scroll = ScrollableFrame(self)
        self.scroll.pack(fill=BOTH, expand=True, padx=16, pady=(4, 6))

        candidate_fields = self._collect_candidate_fields()
        first_focus = None

        for idx, f in enumerate(candidate_fields):
            api = f["api"]
            multi_task = len(self.pending) > 1
            personal = is_likely_personal_field(f["label"])
            split_default = multi_task and personal

            card = tk.Frame(
                self.scroll.body, bg=PALETTE["surface"],
                highlightbackground=PALETTE["action"] if f.get("required") else PALETTE["border"],
                highlightthickness=1, padx=12, pady=10,
            )
            card.grid(row=idx, column=0, sticky="ew", pady=5)
            self.scroll.body.columnconfigure(0, weight=1)

            title_row = tk.Frame(card, bg=PALETTE["surface"])
            title_row.pack(fill=X)
            tk.Label(title_row, text=f["label"], bg=PALETTE["surface"],
                     fg=PALETTE["text"],
                     font=(font_family(), 10, "bold")).pack(side=LEFT)
            if f.get("required") or (f.get("choices") and not f.get("multi")):
                tk.Label(title_row, text=" *必填", bg=PALETTE["surface"],
                         fg=PALETTE["teal_text"],
                         font=(font_family(), 9, "bold")).pack(side=LEFT, padx=(4, 0))

            shared_var = StringVar()
            task_vars = {}
            per_task_box = tk.Frame(card, bg=PALETTE["surface"])
            shared_box = tk.Frame(card, bg=PALETTE["surface"])

            if multi_task:
                mode_state = {"split": split_default}

                def make_toggle(f_api=api, st=mode_state, s_box=shared_box,
                                p_box=per_task_box):
                    def _toggle():
                        st["split"] = not st["split"]
                        self._controls[f_api]["mode"] = (
                            "per_task" if st["split"] else "shared")
                        if st["split"]:
                            s_box.pack_forget()
                            p_box.pack(fill=X, pady=(6, 0))
                            toggle_btn.configure(text="改为全部任务统一填")
                        else:
                            p_box.pack_forget()
                            s_box.pack(fill=X, pady=(6, 0))
                            toggle_btn.configure(text="按各任务分别填")
                        self._refresh_dynamic_visibility()
                    return _toggle

                toggle_btn = ttk.Button(
                    title_row,
                    text="改为全部任务统一填" if split_default else "按各任务分别填",
                    style="Sm.TButton",
                )
                toggle_btn.configure(command=make_toggle())
                toggle_btn.pack(side=RIGHT)

            w_shared = self._create_input_widget(shared_box, f, shared_var)
            w_shared.pack(fill=X)
            if first_focus is None and not split_default:
                first_focus = w_shared

            for r_i, task_item in enumerate(self.pending):
                tid = task_item["task_id"]
                t_label = task_item["task_name"]
                if task_item.get("profile_name"):
                    t_label = f"{t_label}（{task_item['profile_name']}）"
                tv = StringVar(value=self._initial_display_for_task(f, task_item))
                task_vars[tid] = tv
                row_f = tk.Frame(per_task_box, bg=PALETTE["surface"])
                row_f.pack(fill=X, pady=2)
                tk.Label(row_f, text=t_label, width=18, anchor="w",
                         bg=PALETTE["surface"], fg=PALETTE["muted"],
                         font=(font_family(), 9)).pack(side=LEFT, padx=(0, 8))
                w_task = self._create_input_widget(row_f, f, tv)
                w_task.pack(side=LEFT, fill=X, expand=True)
                if first_focus is None and split_default and r_i == 0:
                    first_focus = w_task

            if split_default:
                per_task_box.pack(fill=X, pady=(6, 0))
            else:
                shared_box.pack(fill=X, pady=(6, 0))
                for tv in task_vars.values():
                    if tv.get().strip():
                        shared_var.set(tv.get().strip())
                        break

            choices = f.get("choices") or []
            if choices and f.get("multi"):
                tk.Label(
                    card,
                    text="多选可用逗号分隔；可选项：" + " / ".join(n for _v, n in choices),
                    bg=PALETTE["surface"], fg=PALETTE["dim"],
                    font=(font_family(), 9), wraplength=590, justify=LEFT,
                ).pack(anchor="w", pady=(4, 0))

            self._controls[api] = {
                "field": f,
                "card": card,
                "mode": "per_task" if split_default else "shared",
                "shared_var": shared_var,
                "task_vars": task_vars,
            }

        self.scroll.bind_wheel_tree()
        if first_focus is not None:
            try:
                first_focus.focus_set()
            except tk.TclError:
                pass

        err_lbl = ttk.Label(self, textvariable=self.error_var,
                            style="Warnbox.TLabel", wraplength=630)
        err_lbl.pack(fill=X, padx=16, pady=(0, 4))
        self._err_lbl = err_lbl
        err_lbl.pack_forget()

        foot = ttk.Frame(self, padding=(16, 4, 16, 14))
        foot.pack(fill=X)
        ttk.Checkbutton(
            foot,
            text="同步保存到各任务绑定的个人档案（下次直接全自动）",
            variable=self.sync_profile_var,
            style="Card.TCheckbutton",
        ).pack(anchor="w", pady=(0, 8))

        btns = ttk.Frame(foot)
        btns.pack(fill=X)
        ttk.Button(btns, text="🌐 浏览器打开表单",
                   command=self._open_in_browser).pack(side=LEFT)
        if self.parent.manager.any_running():
            ttk.Button(btns, text="停止运行中任务", style="Danger.TButton",
                       command=self.parent._stop_running_tasks).pack(
                side=LEFT, padx=8)
        ttk.Button(btns, text="取消", command=self.destroy).pack(side=RIGHT)
        ttk.Button(
            btns, text="🚀 立即补齐并开抢 (Enter)",
            style="Primary.TButton",
            command=self._submit,
        ).pack(side=RIGHT, padx=8)

    def _collect_candidate_fields(self):
        missing_apis = {
            f["api"]
            for item in self.pending
            for f in (item.get("missing_fields") or [])
        }
        result = []
        for f in self.fields:
            api = f["api"]
            if api in missing_apis or api in self.rules:
                all_have = all(
                    self._task_already_valid(f, item.get("chosen") or {})
                    for item in self.pending
                )
                if not all_have:
                    result.append(f)
        return result

    @staticmethod
    def _task_already_valid(field, chosen):
        cur = chosen.get(field["api"])
        choices = field.get("choices") or []
        if choices:
            valid_codes = {v for v, _n in choices}
            if field.get("multi"):
                return (isinstance(cur, list) and bool(cur)
                        and all(x in valid_codes for x in cur)) \
                    or (not field.get("required") and not cur)
            return cur in valid_codes
        return bool(cur) or not field.get("required")

    @staticmethod
    def _initial_display_for_task(field, task_item):
        cur = (task_item.get("chosen") or {}).get(field["api"])
        if cur in (None, "", []):
            return ""
        choices = field.get("choices") or []
        code_to_name = {v: n for v, n in choices}
        if isinstance(cur, list):
            return "，".join(code_to_name.get(x, str(x)) for x in cur)
        return str(code_to_name.get(cur, cur))

    def _create_input_widget(self, parent, field, var):
        choices = field.get("choices") or []
        if choices and not field.get("multi"):
            cb = ttk.Combobox(parent, textvariable=var, state="readonly",
                              values=[n for _v, n in choices])
            cb.bind("<<ComboboxSelected>>", self._on_input_changed)
            return cb
        entry = ttk.Entry(parent, textvariable=var)
        entry.bind("<KeyRelease>", self._on_input_changed)
        return entry

    def _on_input_changed(self, event=None):
        if event is not None:
            _clear_cb_selection(event.widget)
        self._refresh_dynamic_visibility()

    def _raw_to_code(self, field, raw):
        text = str(raw or "").strip()
        if not text:
            return None
        choices = field.get("choices") or []
        if not choices:
            return text
        name_map = {n: v for v, n in choices}
        stripped_map = {str(n).strip(): v for v, n in choices}
        code_map = {str(v): v for v, _n in choices}
        if field.get("multi"):
            codes = []
            for part in text.replace("，", ",").split(","):
                tok = part.strip()
                if tok in name_map:
                    codes.append(name_map[tok])
                elif tok in stripped_map:
                    codes.append(stripped_map[tok])
                elif tok in code_map:
                    codes.append(code_map[tok])
            return codes if codes else None
        if text in name_map:
            return name_map[text]
        if text in stripped_map:
            return stripped_map[text]
        if text in code_map:
            return code_map[text]
        return None

    def _chosen_for_task(self, task_item):
        tid = task_item["task_id"]
        chosen = dict(task_item.get("chosen") or {})
        for api, ctrl in self._controls.items():
            f = ctrl["field"]
            raw = (ctrl["task_vars"][tid].get()
                   if ctrl["mode"] == "per_task"
                   else ctrl["shared_var"].get())
            code = self._raw_to_code(f, raw)
            if code is not None:
                chosen[api] = code
        return chosen

    def _refresh_dynamic_visibility(self):
        per_task_chosen = [self._chosen_for_task(item) for item in self.pending]
        for api, ctrl in self._controls.items():
            f = ctrl["field"]
            visible_any = any(
                is_visible(f, self.rules, ch) for ch in per_task_chosen
            ) if per_task_chosen else True
            if visible_any:
                ctrl["card"].grid()
            else:
                ctrl["card"].grid_remove()
        self.scroll._on_configure(None)

    def _collect_per_task_config_values(self):
        out = {}
        for item in self.pending:
            tid = item["task_id"]
            chosen = self._chosen_for_task(item)
            vals = {}
            for api, ctrl in self._controls.items():
                f = ctrl["field"]
                if not is_visible(f, self.rules, chosen):
                    continue
                raw = (ctrl["task_vars"][tid].get()
                       if ctrl["mode"] == "per_task"
                       else ctrl["shared_var"].get()).strip()
                if not raw:
                    continue
                if f.get("multi"):
                    vals[f["label"]] = [
                        p.strip() for p in raw.replace("，", ",").split(",")
                        if p.strip()
                    ]
                else:
                    vals[f["label"]] = raw
            out[tid] = vals
        return out

    def _on_enter_key(self, _event=None):
        self._submit()
        return "break"

    def _open_in_browser(self):
        url = str(self.capture.get("form_url") or "").strip()
        if url:
            webbrowser.open(url)

    def _submit(self):
        per_task_values = self._collect_per_task_config_values()
        if callable(self.on_submit):
            result = self.on_submit(
                self.capture,
                per_task_values,
                bool(self.sync_profile_var.get()),
            )
            if result and not result.get("ok"):
                err_text = "；".join(result.get("errors") or ["请补齐所有必填字段"])
                self.error_var.set("⚠ " + err_text)
                self._err_lbl.pack(fill=X, padx=16, pady=(0, 4))
                return
        self.destroy()
