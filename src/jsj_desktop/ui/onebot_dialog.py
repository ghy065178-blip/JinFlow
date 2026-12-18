# -*- coding: utf-8 -*-
"""OneBot v11 协议控制插件独立配置窗口（适配 NapCatQQ / LLOneBot · Chrono Carbon 主题）。"""
import tkinter as tk
from tkinter import (BOTH, END, LEFT, RIGHT, X, Y, BooleanVar, StringVar,
                     messagebox, simpledialog, ttk)

from ..plugins.onebot_v11 import ONEBOT_DEFAULT_HOST, ONEBOT_DEFAULT_PORT
from .theme import PALETTE, font_family
from .watcher_dialog import (ACTION_CHOICES, SPEED_PRESETS, TARGET_CHOICES,
                             _clear_cb_selection)
from .widgets import ScrollableFrame, SpecularBar

SETUP_GUIDE_TEXT = """【NapCatQQ / LLOneBot 接入配置指引】

在上面开启「启用 OneBot v11 协议监听」后，本软件会在本机同时开放 HTTP POST 与反向 WebSocket 两个本地接收入口（完全离线本机回环，不上传任何消息）：

■ 方式一：NapCatQQ WebUI 配置
  1. 打开 NapCatQQ WebUI →「网络配置」→「新建」；
  2. 推荐选择「HTTP 客户端（HTTP POST 上报）」或「WebSocket 客户端（反向 WS）」；
     - HTTP 客户端 URL 填：上方显示并可复制的 HTTP 上报地址（例如 http://127.0.0.1:5710/onebot/v11/http）；
     - 若用反向 WebSocket，地址填：上方 ws://127.0.0.1:5710/onebot/v11/ws；
  3. 勾选「启用」，MessagePostFormat 可选 Array（消息段）或 String（CQ 码），本插件均支持；
  4. 如设置了上方的 Token / Secret，需在 NapCatQQ 的 Token / Secret 栏填写完全一致的字符串。

■ 方式二：LLOneBot（LiteLoaderQQNT 插件）配置
  1. 打开 QQ 设置 → LLOneBot →「OneBot v11」页签；
  2. 打开「启用 HTTP 事件上报」或「启用反向 WebSocket 服务」；
  3. 将上方的 HTTP 上报地址填入「HTTP 事件上报地址」（或 WS 地址填入「反向 WebSocket 地址」）；
  4. 如需仅监听指定群或管理员通知，在下方填入「监听群号白名单」或勾选「仅群主/管理员触发」并保存应用即可。

提示：启用 OneBot v11 协议监听时，「剪贴板极速监听」会自动关闭并禁用，二者互斥运行；若想切换回手工复制监听，只需取消勾选上方 OneBot 开关即可。"""


class OneBotDialog(tk.Toplevel):
    """OneBot v11（NapCatQQ / LLOneBot）独立控制插件窗口。"""

    def __init__(self, parent, on_change=None, on_clear_dedup=None,
                 on_test_event=None):
        super().__init__(parent)
        self.parent = parent
        self.on_change = on_change
        self.on_clear_dedup = on_clear_dedup
        self.on_test_event = on_test_event

        self.title("OneBot v11 控制插件 · NapCatQQ / LLOneBot")
        self.geometry("800x790")
        self.minsize(700, 650)
        self.configure(bg=PALETTE["bg"])
        self.transient(parent)

        self.enabled_var = BooleanVar(value=False)
        self.host_var = StringVar(value=ONEBOT_DEFAULT_HOST)
        self.port_var = StringVar(value=str(ONEBOT_DEFAULT_PORT))
        self.secret_var = StringVar(value="")
        self.http_url_var = StringVar(value=f"http://{ONEBOT_DEFAULT_HOST}:{ONEBOT_DEFAULT_PORT}/onebot/v11/http")
        self.ws_url_var = StringVar(value=f"ws://{ONEBOT_DEFAULT_HOST}:{ONEBOT_DEFAULT_PORT}/onebot/v11/ws")

        self.action_var = StringVar(value=ACTION_CHOICES[0][1])
        self.target_var = StringVar(value=TARGET_CHOICES[0][1])
        self.groups_var = StringVar()
        self.senders_var = StringVar()
        self.admin_only_var = BooleanVar(value=False)
        self.allow_private_var = BooleanVar(value=False)
        self.expand_short_var = BooleanVar(value=False)
        self.include_kw_var = StringVar()
        self.exclude_kw_var = StringVar()

        self.live_status_var = StringVar(value="● 插件未启动")
        self.status_var = StringVar(value="")
        self._loading = False
        self._event_items = []

        self._build()
        self.protocol("WM_DELETE_WINDOW", self._hide)
        self.load_from_settings()
        self.sync_run_buttons()

    def retheme(self):
        self.configure(bg=PALETTE["bg"])
        if hasattr(self, "scroll"):
            self.scroll.bind_wheel_tree()

    def _build(self):
        SpecularBar(self, height=2, bg_key="bg").pack(fill=X, padx=16, pady=(2, 0))
        head = ttk.Frame(self, style="Header.TFrame", padding=(14, 10))
        head.pack(fill=X, padx=16, pady=(8, 6))
        top_row = ttk.Frame(head, style="HeaderFill.TFrame")
        top_row.pack(fill=X)
        ttk.Label(
            top_row,
            text="OneBot v11 协议监听控制插件（NapCatQQ / LLOneBot）",
            style="HeaderTitle.TLabel",
        ).pack(side=LEFT)
        ttk.Label(
            top_row,
            textvariable=self.live_status_var,
            style="Teal.TLabel",
        ).pack(side=RIGHT)
        ttk.Label(
            head,
            text="无需打开 QQ 窗口或手动复制，直接通过本地 HTTP POST / 反向 WebSocket 毫秒级接收群内表单链接"
                 "（支持纯文本、CQ 码、QQ 卡片/小程序 JSON 卡片）并按「冲刺参数」立即开抢。",
            style="HeaderMuted.TLabel",
            wraplength=740,
            justify=LEFT,
        ).pack(anchor="w", pady=(4, 0))

        self.scroll = ScrollableFrame(self)
        self.scroll.pack(fill=BOTH, expand=True, padx=16, pady=(2, 6))
        container = self.scroll.body
        container.columnconfigure(0, weight=1)

        mutex_banner = ttk.Label(
            container,
            text="⚠ 互斥保护机制：开启 OneBot v11 协议监听时，系统会自动关闭并禁用「剪贴板极速监听」功能按钮；"
                 "同一时刻只保留单一监听入口，关闭 OneBot 后可重新开启剪贴板监听。",
            style="Warnbox.TLabel",
            wraplength=730,
            justify=LEFT,
            padding=(10, 8),
        )
        mutex_banner.grid(row=0, column=0, sticky="ew", pady=(0, 8))

        # ---- 1) 插件开关与协议接入 ----
        proto = ttk.LabelFrame(container, text="1. 插件开关与 NapCatQQ / LLOneBot 接入端口", padding=10)
        proto.grid(row=1, column=0, sticky="ew", pady=(0, 8))
        proto.columnconfigure(1, weight=1)
        proto.columnconfigure(3, weight=1)

        self.enabled_cb = ttk.Checkbutton(
            proto,
            text="开启 OneBot v11 协议监听（自动关闭并禁用剪贴板极速监听，按「冲刺参数」全速抢报）",
            variable=self.enabled_var,
            style="Card.TCheckbutton",
            command=self._save_and_notify,
        )
        self.enabled_cb.grid(row=0, column=0, columnspan=4, sticky="w", pady=(0, 8))

        ttk.Label(proto, text="监听地址", style="CardKey.TLabel").grid(row=1, column=0, sticky="w", pady=3, padx=(0, 6))
        host_ent = ttk.Entry(proto, textvariable=self.host_var, style="Mono.TEntry")
        host_ent.grid(row=1, column=1, sticky="ew", pady=3, padx=(0, 12))
        host_ent.bind("<FocusOut>", lambda _e: self._sync_endpoint_preview())

        ttk.Label(proto, text="监听端口", style="CardKey.TLabel").grid(row=1, column=2, sticky="w", pady=3, padx=(0, 6))
        port_ent = ttk.Entry(proto, textvariable=self.port_var, style="Mono.TEntry", width=10)
        port_ent.grid(row=1, column=3, sticky="ew", pady=3)
        port_ent.bind("<FocusOut>", lambda _e: self._sync_endpoint_preview())

        ttk.Label(proto, text="Token / Secret", style="CardKey.TLabel").grid(row=2, column=0, sticky="w", pady=3, padx=(0, 6))
        sec_ent = ttk.Entry(proto, textvariable=self.secret_var, style="Mono.TEntry", show="*")
        sec_ent.grid(row=2, column=1, columnspan=3, sticky="ew", pady=3)
        ttk.Label(
            proto,
            text="留空表示免密钥本机接收；若 NapCatQQ / LLOneBot 填写了 Token 或 HMAC Secret，请在此填写一致密钥。",
            style="CardHint.TLabel",
            wraplength=700,
            justify=LEFT,
        ).grid(row=3, column=0, columnspan=4, sticky="w", pady=(2, 6))

        ttk.Label(proto, text="HTTP 上报地址", style="CardKey.TLabel").grid(row=4, column=0, sticky="w", pady=3, padx=(0, 6))
        http_row = ttk.Frame(proto, style="Card.TFrame")
        http_row.grid(row=4, column=1, columnspan=3, sticky="ew", pady=3)
        ttk.Entry(http_row, textvariable=self.http_url_var, state="readonly", style="Mono.TEntry").pack(
            side=LEFT, fill=X, expand=True)
        ttk.Button(http_row, text="复制 HTTP 地址", style="Sm.TButton",
                   command=lambda: self._copy_text(self.http_url_var.get(), "HTTP 上报地址")).pack(
            side=LEFT, padx=(6, 0))

        ttk.Label(proto, text="反向 WS 地址", style="CardKey.TLabel").grid(row=5, column=0, sticky="w", pady=3, padx=(0, 6))
        ws_row = ttk.Frame(proto, style="Card.TFrame")
        ws_row.grid(row=5, column=1, columnspan=3, sticky="ew", pady=3)
        ttk.Entry(ws_row, textvariable=self.ws_url_var, state="readonly", style="Mono.TEntry").pack(
            side=LEFT, fill=X, expand=True)
        ttk.Button(ws_row, text="复制 WS 地址", style="Sm.TButton",
                   command=lambda: self._copy_text(self.ws_url_var.get(), "反向 WebSocket 地址")).pack(
            side=LEFT, padx=(6, 0))
        ttk.Button(ws_row, text="配置指引…", style="Sm.TButton",
                   command=self._show_setup_guide).pack(side=LEFT, padx=(6, 0))

        # ---- 2) 群聊与发送者过滤 + 联动策略 ----
        flt = ttk.LabelFrame(container, text="2. 群聊来源过滤与多任务联动策略", padding=10)
        flt.grid(row=2, column=0, sticky="ew", pady=(0, 8))
        flt.columnconfigure(1, weight=1)

        ttk.Label(flt, text="捕获后动作", style="CardKey.TLabel", width=14).grid(row=0, column=0, sticky="w", pady=3)
        self.action_cb = ttk.Combobox(
            flt, textvariable=self.action_var, state="readonly",
            values=[label for _k, label in ACTION_CHOICES])
        self.action_cb.grid(row=0, column=1, sticky="ew", pady=3)
        self.action_cb.bind("<<ComboboxSelected>>", self._on_combo_changed)

        ttk.Label(flt, text="目标任务范围", style="CardKey.TLabel", width=14).grid(row=1, column=0, sticky="w", pady=3)
        self.target_cb = ttk.Combobox(
            flt, textvariable=self.target_var, state="readonly",
            values=[label for _k, label in TARGET_CHOICES])
        self.target_cb.grid(row=1, column=1, sticky="ew", pady=3)
        self.target_cb.bind("<<ComboboxSelected>>", self._on_combo_changed)

        ttk.Label(flt, text="群号白名单", style="CardKey.TLabel", width=14).grid(row=2, column=0, sticky="w", pady=3)
        ttk.Entry(flt, textvariable=self.groups_var, style="Mono.TEntry").grid(row=2, column=1, sticky="ew", pady=3)
        ttk.Label(flt, text="多个群号用英文逗号分隔，留空表示监听所有群消息", style="CardHint.TLabel").grid(
            row=3, column=1, sticky="w", pady=(0, 4))

        ttk.Label(flt, text="发送者 QQ 白名单", style="CardKey.TLabel", width=14).grid(row=4, column=0, sticky="w", pady=3)
        ttk.Entry(flt, textvariable=self.senders_var, style="Mono.TEntry").grid(row=4, column=1, sticky="ew", pady=3)

        chk_row = ttk.Frame(flt, style="Card.TFrame")
        chk_row.grid(row=5, column=0, columnspan=2, sticky="w", pady=(4, 4))
        ttk.Checkbutton(
            chk_row, text="仅群主 / 管理员触发（上方 QQ 白名单依然放行）",
            variable=self.admin_only_var, style="Card.TCheckbutton",
            command=self._save_and_notify,
        ).pack(side=LEFT, padx=(0, 12))
        ttk.Checkbutton(
            chk_row, text="允许私聊触发",
            variable=self.allow_private_var, style="Card.TCheckbutton",
            command=self._save_and_notify,
        ).pack(side=LEFT, padx=(0, 12))
        ttk.Checkbutton(
            chk_row, text="尝试展开短链接",
            variable=self.expand_short_var, style="Card.TCheckbutton",
            command=self._save_and_notify,
        ).pack(side=LEFT)

        ttk.Label(flt, text="必须含关键词", style="CardKey.TLabel", width=14).grid(row=6, column=0, sticky="w", pady=3)
        ttk.Entry(flt, textvariable=self.include_kw_var).grid(row=6, column=1, sticky="ew", pady=3)
        ttk.Label(flt, text="排除关键词", style="CardKey.TLabel", width=14).grid(row=7, column=0, sticky="w", pady=3)
        ttk.Entry(flt, textvariable=self.exclude_kw_var).grid(row=7, column=1, sticky="ew", pady=3)

        # ---- 3) 冲刺参数与脚本启停控制 ----
        rush = ttk.LabelFrame(
            container,
            text="3. 冲刺参数与脚本启停（与主界面实时同步，决定 OneBot 捕获后开抢速度）",
            padding=10,
        )
        rush.grid(row=3, column=0, sticky="ew", pady=(0, 8))
        param_row = ttk.Frame(rush, style="Card.TFrame")
        param_row.pack(fill=X)
        for col, (lbl, var) in enumerate((
            ("提前量(秒)", self.parent.lead_var),
            ("间隔(秒) · 越小越快", self.parent.interval_var),
            ("时长(秒)", self.parent.timeout_var),
        )):
            param_row.columnconfigure(col, weight=1, uniform="ob-rush")
            cell = ttk.Frame(param_row, style="Card.TFrame")
            cell.grid(row=0, column=col, sticky="ew",
                      padx=(0 if col == 0 else 6, 0 if col == 2 else 6))
            ttk.Label(cell, text=lbl, style="InsetKey.TLabel").pack(anchor="w")
            ent = ttk.Entry(cell, textvariable=var, style="Param.TEntry")
            ent.pack(fill=X, pady=(2, 0))
            ent.bind("<FocusOut>", lambda _e: self._save_and_notify())

        preset_row = ttk.Frame(rush, style="Card.TFrame")
        preset_row.pack(fill=X, pady=(8, 6))
        ttk.Label(preset_row, text="冲刺速度档位：", style="CardMuted.TLabel").pack(side=LEFT, padx=(0, 6))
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

        # ---- 4) 最近接收协议事件 ----
        ev = ttk.LabelFrame(container, text="4. 最近协议事件与捕获日志", padding=8)
        ev.grid(row=4, column=0, sticky="nsew", pady=(0, 4))
        cols = ("ts", "source", "detail")
        self.tree = ttk.Treeview(ev, columns=cols, show="headings", height=5)
        self.tree.heading("ts", text="时间")
        self.tree.heading("source", text="来源（通道 · 群/发送者）")
        self.tree.heading("detail", text="表单链接 / 处理状态")
        self.tree.column("ts", width=76, stretch=False, anchor="w")
        self.tree.column("source", width=230, anchor="w")
        self.tree.column("detail", width=390, anchor="w")
        sb = ttk.Scrollbar(ev, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side=LEFT, fill=BOTH, expand=True)
        sb.pack(side=RIGHT, fill=Y, padx=(4, 0))

        self.scroll.bind_wheel_tree()

        bar = ttk.Frame(self, padding=(16, 4, 16, 12))
        bar.pack(fill=X)
        ttk.Button(bar, text="发送模拟群消息测试",
                   command=self._send_mock_test).pack(side=LEFT)
        ttk.Button(bar, text="清空防重记录",
                   command=self._clear_dedup).pack(side=LEFT, padx=8)
        ttk.Label(bar, textvariable=self.status_var,
                  style="CardHint.TLabel").pack(side=LEFT, padx=6)
        ttk.Button(bar, text="关闭", command=self._hide).pack(side=RIGHT)
        ttk.Button(bar, text="保存并应用", style="Primary.TButton",
                   command=self._save_and_notify).pack(side=RIGHT, padx=8)

    def _sync_endpoint_preview(self):
        host = self.host_var.get().strip() or ONEBOT_DEFAULT_HOST
        try:
            port = int(self.port_var.get().strip() or ONEBOT_DEFAULT_PORT)
        except ValueError:
            port = ONEBOT_DEFAULT_PORT
        self.http_url_var.set(f"http://{host}:{port}/onebot/v11/http")
        self.ws_url_var.set(f"ws://{host}:{port}/onebot/v11/ws")

    def _copy_text(self, text, label):
        try:
            self.clipboard_clear()
            self.clipboard_append(str(text))
            self.status_var.set(f"✓ 已复制{label}")
        except tk.TclError:
            pass

    def _show_setup_guide(self):
        messagebox.showinfo("NapCatQQ / LLOneBot 接入配置指引", SETUP_GUIDE_TEXT, parent=self)

    def _send_mock_test(self):
        url = simpledialog.askstring(
            "模拟 OneBot v11 群消息测试",
            "请输入模拟推送的金数据表单链接（将走真实本地 HTTP / 解析 / 过滤链路）：",
            initialvalue=self.parent.link_var.get().strip() or "https://jsj.top/f/EXAMPLE",
            parent=self,
        )
        if not url or not url.strip():
            return
        self._save_and_notify()
        if callable(self.on_test_event):
            res = self.on_test_event(url.strip())
            if res and res.get("ok"):
                self.status_var.set(f"✓ 已发送模拟测试事件（通道：{res.get('via', 'http')}）")
            elif res:
                self.status_var.set(f"⚠ 测试失败：{res.get('error', '未知错误')}")

    def _clear_dedup(self):
        if callable(self.on_clear_dedup):
            self.on_clear_dedup()
            self.status_var.set("✓ 已清空 OneBot 防重缓存")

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

    @staticmethod
    def _selected_code(choices, text, fallback):
        for code, label in choices:
            if label == text:
                return code
        return fallback

    @staticmethod
    def _label_for_code(choices, code):
        for k, label in choices:
            if k == code:
                return label
        return choices[0][1]

    def load_from_settings(self):
        self._loading = True
        try:
            s = self.parent.manager.settings.load()
            self.enabled_var.set(bool(s.get("onebot_enabled", False)))
            self.host_var.set(str(s.get("onebot_host") or ONEBOT_DEFAULT_HOST))
            self.port_var.set(str(s.get("onebot_port") or ONEBOT_DEFAULT_PORT))
            self.secret_var.set(str(s.get("onebot_secret") or ""))
            self.action_var.set(self._label_for_code(
                ACTION_CHOICES, s.get("watcher_action", "auto_start")))
            self.target_var.set(self._label_for_code(
                TARGET_CHOICES, s.get("watcher_target", "all_idle")))
            self.groups_var.set(str(s.get("onebot_groups") or ""))
            self.senders_var.set(str(s.get("onebot_senders") or ""))
            self.admin_only_var.set(bool(s.get("onebot_admin_only", False)))
            self.allow_private_var.set(bool(s.get("onebot_allow_private", False)))
            self.expand_short_var.set(bool(s.get("onebot_expand_short_url", False)))
            self.include_kw_var.set(str(s.get("onebot_include_keywords") or ""))
            self.exclude_kw_var.set(str(s.get("onebot_exclude_keywords") or ""))
            self._sync_endpoint_preview()
            _clear_cb_selection(self.action_cb)
            _clear_cb_selection(self.target_cb)
        finally:
            self._loading = False

    def collect_settings(self):
        try:
            port = int(self.port_var.get().strip() or ONEBOT_DEFAULT_PORT)
            if not (1 <= port <= 65535):
                port = ONEBOT_DEFAULT_PORT
        except ValueError:
            port = ONEBOT_DEFAULT_PORT
        return {
            "onebot_enabled": bool(self.enabled_var.get()),
            "onebot_host": self.host_var.get().strip() or ONEBOT_DEFAULT_HOST,
            "onebot_port": port,
            "onebot_secret": self.secret_var.get().strip(),
            "onebot_groups": self.groups_var.get().strip(),
            "onebot_senders": self.senders_var.get().strip(),
            "onebot_admin_only": bool(self.admin_only_var.get()),
            "onebot_allow_private": bool(self.allow_private_var.get()),
            "onebot_expand_short_url": bool(self.expand_short_var.get()),
            "onebot_include_keywords": self.include_kw_var.get().strip(),
            "onebot_exclude_keywords": self.exclude_kw_var.get().strip(),
            "watcher_action": self._selected_code(
                ACTION_CHOICES, self.action_var.get(), "auto_start"),
            "watcher_target": self._selected_code(
                TARGET_CHOICES, self.target_var.get(), "all_idle"),
            "watcher_lead": self.parent.lead_var.get().strip() or "-6",
            "watcher_interval": self.parent.interval_var.get().strip() or "0.05",
            "watcher_timeout": self.parent.timeout_var.get().strip() or "40",
        }

    def _save_and_notify(self):
        if self._loading:
            return
        self._sync_endpoint_preview()
        collected = self.collect_settings()
        data = self.parent.manager.settings.load()
        data.update(collected)
        if collected["onebot_enabled"]:
            data["watcher_enabled"] = False
        self.parent.manager.settings.save(data)
        self.status_var.set("✓ OneBot 配置与冲刺参数已保存")
        if callable(self.on_change):
            self.on_change(data)

    def refresh_status(self, snapshot, events=None):
        snap = dict(snapshot or {})
        if snap.get("running"):
            ws_n = int(snap.get("ws_clients") or 0)
            client = snap.get("bot_client") or "待接入"
            self_id = snap.get("self_id")
            parts = [f"● 监听中 :{snap.get('port', ONEBOT_DEFAULT_PORT)}"]
            if self_id:
                parts.append(f"Bot {self_id}")
            if ws_n:
                parts.append(f"WS 已连 {ws_n}")
            elif client != "待接入":
                parts.append(client)
            self.live_status_var.set(" · ".join(parts))
            self.http_url_var.set(str(snap.get("http_endpoint") or self.http_url_var.get()))
            self.ws_url_var.set(str(snap.get("ws_endpoint") or self.ws_url_var.get()))
        else:
            err = snap.get("last_error")
            self.live_status_var.set(f"● 已停止（{err}）" if err else "● 插件未启动")

        if events is not None and hasattr(self, "tree"):
            self._event_items = list(events)
            self.tree.delete(*self.tree.get_children())
            for idx, item in enumerate(self._event_items[:60]):
                src = f"[{item.get('transport', 'http').upper()}] {item.get('source_desc', '-')}"
                if item.get("accepted"):
                    detail = f"✓ 已分发 {item.get('form_url', '')}"
                else:
                    detail = f"忽略（{item.get('reason', '')}）{item.get('form_url', '')}"
                self.tree.insert("", END, iid=str(idx),
                                 values=(item.get("ts", ""), src, detail))

    def show(self):
        self.load_from_settings()
        self.sync_run_buttons()
        self.deiconify()
        self.lift()

    def _hide(self):
        self._save_and_notify()
        self.withdraw()
