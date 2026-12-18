# -*- coding: utf-8 -*-
"""主窗口：与旧版 control_panel.html 完全一致的单页可视化操控面板。

布局、文案、操作入口、交互逻辑与功能行为逐项对齐原面板：
    header（品牌 / 连接状态 / 北京时间）
    taskbar（多开任务标签 + 每任务独立刷新 + 新建/关闭/刷新）
    cards（运行状态 / 倒计时 / 提交尝试 / 时钟偏差 / 最新反馈）
    main 左栏（运行配置 + 报名信息/个人信息档案）  右栏（实时终端）
    toast（右下角浮动提示）
差异只在实现机制：本地 HTTP + SSE + 子进程 stdout 抓取 → 原生窗口 +
线程安全事件队列 + 结构化应答。附加的高级设置/预览/迁移入口放在菜单与弹窗。
启动检查发现新版本时，在顶部显示应用内更新入口。
"""
import json
import os
import queue
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
import tkinter as tk
from tkinter import (BOTH, END, LEFT, RIGHT, X, Y, BooleanVar, StringVar,
                     Tk, filedialog, messagebox, simpledialog, ttk)
import webbrowser

from .. import __app_name__, __release_revision__, __version__
from ..core.constants import (CONFIG_LINK_KEY, CST, MAX_TASKS,
                              format_beijing_time, now_beijing)
from ..core.mapping import match_config_to_chosen
from ..core.rules import is_visible
from ..data import autostart as data_autostart
from ..data import paths as data_paths
from ..plugins import OneBotConfig, OneBotPlugin
from ..tasks.manager import TaskManager
from ..watcher import (
    ClipboardTracker,
    NativeClipboardMonitor,
    WatcherCoordinator,
    prevent_background_throttling,
)
from .theme import (PALETTE, apply as apply_theme, detect_system_mode,
                    font_family, normalize_mode, refresh_tree)
from .widgets import (LiquidDock, LogView, ScrollableFrame, SpecularBar,
                      StatusCard)

TIME_MODE_TEXTS = ["使用表单返回的开放时间",
                   "手动指定另一个时间",
                   "不等待，立即提交"]
THEME_CHOICES = (("dark", "黑色"), ("system", "跟随系统"), ("light", "白色"))


class MainWindow(Tk):
    def __init__(self, data_dir=None, start_task="t1"):
        super().__init__()
        self._configured_size = None
        self._window_transition_after = None
        self._poll_after = None
        self._toast_after = None
        self._update_result_after = None
        self._startup_update_after = None
        self._closed = False
        self.title("JinFlow")
        self.geometry("1380x860")
        self.minsize(1080, 700)

        self.event_queue = queue.Queue()
        self.manager = TaskManager(self.event_queue, data_dir=data_dir)
        saved = self.manager.settings.load()
        self.theme_mode = normalize_mode(saved.get("theme_mode", "system"))
        self.theme_mode_var = StringVar(value=self.theme_mode)
        self.system_mode = detect_system_mode()
        self._resolved_theme = apply_theme(self, self.theme_mode,
                                           self.system_mode)
        self.configure(bg=PALETTE["bg"])
        self.active_task = start_task if self.manager.get(start_task) else "t1"
        self.task_ui = {}
        self.form = {"ok": False, "fields": [], "rules": {}, "name": "",
                     "status": "", "captcha": False, "open_time": ""}
        self.cfg = {}
        self.profiles_lib = {"profiles": [], "active": "", "exists": False}
        self.profile_ids = []
        self.field_defs = []
        self.field_widgets = {}
        self.field_rows = {}
        self._profiles_loading = False
        self._question_dialog = None
        self._question_req = None
        self._last_clock = ""
        self._last_theme_probe = 0.0
        self._tab_sig = None
        self._task_buttons_map = {}
        self._available_update = None
        self._manual_update_check = False
        prevent_background_throttling()
        self.lead_var = StringVar(value=str(saved.get("watcher_lead", "-6")))
        self.interval_var = StringVar(value=str(saved.get("watcher_interval", "0.05")))
        self.timeout_var = StringVar(value=str(saved.get("watcher_timeout", "40")))
        self._rush_snapshot = {
            "lead": self.lead_var.get().strip() or "-6",
            "interval": self.interval_var.get().strip() or "0.05",
            "timeout": self.timeout_var.get().strip() or "40",
        }
        self._task_payloads_snapshot = {}
        for _rv in (self.lead_var, self.interval_var, self.timeout_var):
            _rv.trace_add("write", self._on_rush_vars_changed)

        self.clipboard_tracker = ClipboardTracker()
        self.watcher_coordinator = WatcherCoordinator(self.manager)
        self.native_clipboard = NativeClipboardMonitor(
            on_clipboard_change=self._on_native_clipboard_change,
            interval=0.015,
            fallback_reader=self._read_clipboard_safe,
        )
        self._watcher_settings = dict(saved)
        self._onebot_enabled = bool(saved.get("onebot_enabled", False))
        self._watcher_enabled = (
            False if self._onebot_enabled
            else bool(saved.get("watcher_enabled", False))
        )
        if self._onebot_enabled and saved.get("watcher_enabled"):
            saved["watcher_enabled"] = False
            self._watcher_settings["watcher_enabled"] = False
            self.manager.settings.save(saved)
        self._launch_at_startup = bool(saved.get("launch_at_startup", False))
        self._minimize_on_close = bool(saved.get("minimize_on_close", False))
        self._last_clipboard_poll = 0.0
        self.watcher_window = None
        self.onebot_window = None
        self.quick_fill_window = None
        self.onebot_plugin = OneBotPlugin(
            on_link_captured=self._on_onebot_link_captured,
            on_event_ignored=self._on_onebot_event_ignored,
            on_status_change=self._on_onebot_status_change,
            active_tokens_provider=self.watcher_coordinator.active_tokens,
        )

        self._build_menu()
        self._build_specular_top()
        self._build_header()
        self._build_cards()
        self._build_action_strip()
        self._build_main()
        self._build_dock()
        self._build_overlays()

        self.mask_var.set(bool(saved.get("mask_logs", False)))
        self.autoscroll_var.set(bool(saved.get("auto_scroll", True)))
        self.update_var.set(bool(saved.get("check_update_on_startup", True)))
        self.autostart_var.set(self._launch_at_startup)
        self.minimize_close_var.set(self._minimize_on_close)
        self._sync_watcher_indicators()
        self._sync_dock_status()
        self.protocol("WM_DELETE_WINDOW", self._on_window_close)
        if sys.platform == "darwin":
            try:
                self.createcommand("::tk::mac::Quit", self.close)
            except tk.TclError:
                pass
        # 所有支持的桌面系统都合并窗口尺寸事件，避免原生重排与状态重绘互相抢占。
        self.bind("<Configure>", self._on_window_configure, add="+")
        if sys.platform == "win32":
            self.bind("<F11>", self._toggle_fullscreen)
            self.bind("<Escape>", self._leave_fullscreen)
        self._poll_after = self.after(80, self._poll)
        self._init_task(replay=True)
        # 必须在 _init_task 完成加载本地配置与档案之后再启动监听，防止空缓存覆写已保存的个人资料
        if self._onebot_enabled:
            self._start_onebot_plugin(announce=False)
        elif self._watcher_enabled:
            self._start_native_watcher()
        if self.update_var.get():
            self._startup_update_after = self.after_idle(self._auto_check_update)
        self._report_update_result()

    # ==================== 通用小组件 ====================
    def _panel(self, parent, title, tag="", fast_scroll=False):
        """复刻原 HTML 的 .panel / .panel-h / .panel-b，并采用 Liquid Glass 高光边框。

        左栏长滚动区域默认启用轻量绘制（fast_scroll=True），避免滚动时对高卡片
        逐像素重复平铺 9-slice 图片，从而显著提升滑块拖动与滚轮浏览帧率。
        """
        if fast_scroll:
            outer = tk.Frame(parent, bg=PALETTE["glass"],
                             highlightbackground=PALETTE["border"],
                             highlightthickness=1)
            glint = tk.Frame(outer, height=1, bg=PALETTE["specular"])
            glint.pack(fill=X, padx=18, pady=(0, 0))
            head = ttk.Frame(outer, style="CardHead.TFrame", padding=(10, 7))
            head.pack(fill=X, padx=4, pady=(4, 0))
            ttk.Label(head, text=title, style="PanelTitle.TLabel").pack(side=LEFT)
            tag_label = ttk.Label(head, text=tag, style="PanelTag.TLabel")
            tag_label.pack(side=RIGHT)
            body = ttk.Frame(outer, style="Card.TFrame", padding=(10, 9))
            body.pack(fill=X, padx=4, pady=(0, 5))
            return outer, body, tag_label
        outer = ttk.Frame(parent, style="Glass.TFrame")
        head = ttk.Frame(outer, style="CardHead.TFrame", padding=(10, 7))
        head.pack(fill=X, padx=7, pady=(6, 0))
        ttk.Label(head, text=title, style="PanelTitle.TLabel").pack(side=LEFT)
        tag_label = ttk.Label(head, text=tag, style="PanelTag.TLabel")
        tag_label.pack(side=RIGHT)
        body = ttk.Frame(outer, style="Card.TFrame", padding=(9, 8))
        body.pack(fill=X, padx=7, pady=(0, 6))
        return outer, body, tag_label

    @staticmethod
    def _normalize_choice_value(field, raw):
        """将单选字段的值规范化为当前表单的精确选项名，绝不静默替换成其它选项。"""
        if raw is None:
            return ""
        text = str(raw).strip()
        if not text:
            return ""
        choices = field.get("choices") or []
        exact_names = {n: n for _v, n in choices}
        if text in exact_names:
            return exact_names[text]
        stripped_names = {str(n).strip(): n for _v, n in choices}
        if text in stripped_names:
            return stripped_names[text]
        code_to_name = {str(v): n for v, n in choices}
        if text in code_to_name:
            return code_to_name[text]
        return text

    @staticmethod
    def _clear_combobox_selection(widget):
        try:
            widget.selection_clear()
        except (tk.TclError, AttributeError):
            pass

    def _toggle_zoom_window(self):
        try:
            if sys.platform == "darwin":
                current = bool(self.attributes("-fullscreen"))
                self.attributes("-fullscreen", not current)
            elif sys.platform == "win32":
                self.state("normal" if self.state() == "zoomed" else "zoomed")
            else:
                current = bool(self.attributes("-zoomed"))
                self.attributes("-zoomed", not current)
        except tk.TclError:
            pass

    def _build_specular_top(self):
        self.specular_bar = SpecularBar(self, height=2, bg_key="bg")
        self.specular_bar.pack(fill=X, padx=0, pady=(0, 0))

    # ==================== 布局 ====================
    def _build_menu(self):
        menubar = tk.Menu(self)
        file_menu = tk.Menu(menubar, tearoff=0)
        file_menu.add_command(label="导入旧版数据…", command=self._import_legacy)
        file_menu.add_command(label="导入档案文件…", command=self._import_profiles)
        file_menu.add_command(label="导出当前档案库…", command=self._export_profiles)
        file_menu.add_separator()
        file_menu.add_command(label="打开本地数据目录", command=self._open_data_dir)
        file_menu.add_separator()
        file_menu.add_command(label="退出", command=self.close)
        menubar.add_cascade(label="文件", menu=file_menu)

        task_menu = tk.Menu(menubar, tearoff=0)
        task_menu.add_command(label="新建任务", command=self._new_task)
        task_menu.add_command(label="重命名当前任务", command=self._rename_task)
        task_menu.add_command(label="关闭当前任务", command=self._close_task)
        task_menu.add_separator()
        task_menu.add_command(label="剪贴板极速监听设置…", command=self._show_watcher)
        task_menu.add_command(label="开启 / 关闭剪贴板极速监听", command=self._toggle_watcher)
        self._task_menu = task_menu
        self._task_menu_watcher_idx = task_menu.index("end")
        task_menu.add_separator()
        task_menu.add_command(label="预览提交数据…", command=self._preview)
        task_menu.add_command(label="停止全部任务", command=self._stop_all)
        menubar.add_cascade(label="任务", menu=task_menu)

        plugin_menu = tk.Menu(menubar, tearoff=0)
        plugin_menu.add_command(
            label="OneBot v11 控制插件（NapCatQQ / LLOneBot）…",
            command=self._show_onebot,
        )
        plugin_menu.add_command(
            label="开启 / 关闭 OneBot v11 协议监听",
            command=self._toggle_onebot,
        )
        menubar.add_cascade(label="插件", menu=plugin_menu)

        help_menu = tk.Menu(menubar, tearoff=0)
        help_menu.add_command(label="使用说明", command=self._show_guide)
        help_menu.add_command(label="设置与关于…", command=self._show_settings)
        help_menu.add_command(label="隐私与数据安全", command=self._show_privacy)
        help_menu.add_separator()
        help_menu.add_command(label="检查更新与升级…", command=self._show_update)
        help_menu.add_command(label="关于", command=self._about)
        menubar.add_cascade(label="帮助", menu=help_menu)
        self.config(menu=menubar)

    def _build_header(self):
        top = ttk.Frame(self, style="Header.TFrame", padding=(14, 8))
        top.pack(fill=X, padx=14, pady=(6, 8))
        self.header = top

        def activate_banner(_event):
            self.update_banner.invoke()
            return "break"

        self._brand_icon = None
        self._window_icon = None
        self._brand_logo_name = None
        try:
            scaling = self.winfo_fpixels("1i") / (72 if sys.platform == "darwin" else 96)
            size = min((48, 72, 96), key=lambda pixels: abs(pixels - 36 * max(scaling, 1.0)))
            header_icon = data_paths.resource_path("packaging/icons/app-%d.png" % size)
            self._brand_icon = tk.PhotoImage(master=self, file=header_icon)
            icon_path = data_paths.resource_path("packaging/icons/app.png")
            self._window_icon = tk.PhotoImage(master=self, file=icon_path)
            self.iconphoto(True, self._window_icon, self._brand_icon)
            rendered_retina = False
            if sys.platform == "darwin":
                try:
                    logo_name = "jsj_hd_logo_%d" % id(self)
                    self.tk.call("::tk::mac::iconBitmap", logo_name, 36, 36,
                                 "-imageFile", icon_path)
                    self._brand_logo_name = logo_name
                    tk.Label(top, bitmap=logo_name, background=PALETTE["ambient"],
                             borderwidth=0, highlightthickness=0).pack(
                        side=LEFT, padx=(0, 10))
                    rendered_retina = True
                except tk.TclError:
                    pass
            if not rendered_retina:
                ttk.Label(top, image=self._brand_icon, style="Header.TLabel").pack(
                    side=LEFT, padx=(0, 10))
        except (OSError, tk.TclError):
            ttk.Label(top, text="JF", style="Brand.TLabel").pack(
                side=LEFT, padx=(0, 10))
        brand = ttk.Frame(top, style="HeaderFill.TFrame")
        brand.pack(side=LEFT)
        title_row = ttk.Frame(brand, style="HeaderFill.TFrame")
        title_row.pack(anchor="w")
        ttk.Label(title_row, text="JinFlow",
                  style="HeaderTitle.TLabel").pack(side=LEFT)
        ttk.Label(title_row, text="CHRONO CARBON v%s" % __version__,
                  style="HeaderBadge.TLabel").pack(side=LEFT, padx=(8, 0), pady=(2, 0))
        ttk.Label(brand, text="配置编辑 · 实时终端监控",
                  style="HeaderMuted.TLabel").pack(anchor="w")

        spacer = ttk.Frame(top, style="HeaderFill.TFrame")
        spacer.pack(side=LEFT, fill=X, expand=True)

        self.watcher_toggle_btn = ttk.Button(
            top, text="⚡ 极速监听：关", style="Sm.TButton",
            cursor="hand2", command=self._toggle_watcher)
        self.watcher_toggle_btn.pack(side=LEFT, padx=(0, 6))

        self.onebot_toggle_btn = ttk.Button(
            top, text="🤖 OneBot：关", style="Sm.TButton",
            cursor="hand2", command=self._show_onebot)
        self.onebot_toggle_btn.pack(side=LEFT, padx=(0, 8))

        conn = ttk.Frame(top, style="Pill.TFrame", padding=(10, 5))
        conn.pack(side=LEFT, padx=(0, 8))
        self.conn_text = ttk.Label(conn, text="●  实时监控已连接", style="Connected.TLabel")
        self.conn_text.pack(side=LEFT)

        clock = ttk.Frame(top, style="Inset.TFrame", padding=(10, 5))
        clock.pack(side=LEFT, padx=(0, 8))
        self.clock_var = StringVar(value="--:--:--")
        ttk.Label(clock, text="北京时间 ", style="ClockKey.TLabel").pack(side=LEFT, padx=(0, 4))
        ttk.Label(clock, textvariable=self.clock_var,
                  style="Clock.TLabel", width=8).pack(side=LEFT)

        self.header_theme_buttons = ttk.Frame(top, style="Pill.TFrame", padding=3)
        self.header_theme_buttons.pack(side=LEFT)
        self.header_theme_widgets = {}
        for value, label in THEME_CHOICES:
            button = ttk.Button(
                self.header_theme_buttons, text=label,
                style="SegmentActive.TButton" if value == self.theme_mode
                else "Segment.TButton",
                command=lambda selected=value: self._set_header_theme(selected))
            button.pack(side=LEFT, padx=1)
            self.header_theme_widgets[value] = button
        self.update_banner = ttk.Button(
            top, text="更新", style="Update.Primary.TButton", takefocus=True,
            cursor="hand2", command=self._open_available_update)
        self.update_banner.bind("<Return>", activate_banner)

    def _build_taskbar(self):
        """在三栏工作台左侧构建垂直多开任务矩阵轨（最多 8 个独立任务）。"""
        rail = self.task_rail
        head = ttk.Frame(rail, style="RailFill.TFrame", padding=(10, 10, 10, 6))
        head.pack(fill=X)
        ttk.Label(head, text="多开任务", style="Teal.TLabel").pack(side=LEFT)
        self.task_count_label = ttk.Label(head, text="(1/%d)" % MAX_TASKS,
                                          style="RailHint.TLabel")
        self.task_count_label.pack(side=LEFT, padx=(4, 0))
        self.btn_task_refresh = ttk.Button(
            head, text="↻ 刷新状态", style="Sm.TButton",
            command=self._refresh_all)
        self.btn_task_refresh.pack(side=RIGHT)

        tk.Frame(rail, height=1, background=PALETTE["border"]).pack(fill=X, padx=8)

        self.task_buttons = ttk.Frame(rail, style="RailFill.TFrame", padding=(8, 8))
        self.task_buttons.pack(fill=BOTH, expand=True)

        foot = ttk.Frame(rail, style="RailFill.TFrame", padding=(8, 6, 8, 10))
        foot.pack(fill=X, side="bottom")
        self.task_hint = ttk.Label(foot, text="", style="RailHint.TLabel",
                                   wraplength=186, justify=LEFT)
        self.task_hint.pack(anchor="w", pady=(0, 8))
        self.btn_task_add = ttk.Button(foot, text="+ 新建任务",
                                       style="RailAdd.TButton",
                                       command=self._new_task)
        self.btn_task_add.pack(fill=X, pady=(0, 6))
        act_row = ttk.Frame(foot, style="RailFill.TFrame")
        act_row.pack(fill=X)
        act_row.columnconfigure(0, weight=1, uniform="rail-act")
        act_row.columnconfigure(1, weight=1, uniform="rail-act")
        ttk.Button(act_row, text="重命名", style="Sm.TButton",
                   command=self._rename_task).grid(row=0, column=0, sticky="ew", padx=(0, 3))
        self.btn_task_close = ttk.Button(act_row, text="关闭当前",
                                         style="Sm.TButton",
                                         command=self._close_task)
        self.btn_task_close.grid(row=0, column=1, sticky="ew", padx=(3, 0))

    def _build_cards(self):
        cards = ttk.Frame(self)
        cards.pack(fill=X, padx=14, pady=(0, 8))
        self.cards = {}
        specs = [
            ("state", "运行状态", "空闲", "尚未启动脚本", "control_border", "STATE", False),
            ("count", "距开放 / 倒计时", "--", "开放时间未知", "action", "T-MINUS", True),
            ("attempt", "提交尝试", "0", "待提交字段 0 项", "control_border", "TRIES", False),
            ("offset", "服务器时钟偏差", "--", "进程未启动", "control_border", "OFFSET", False),
            ("last", "最新反馈", "--", "自动应答 0 次", "control_border", "SIGNAL", False),
        ]
        for i, (key, label, value, note, accent, tag, is_hero) in enumerate(specs):
            c = StatusCard(cards, label, note, accent_key=accent,
                           tag=tag, is_hero=is_hero)
            c.value.configure(text=value)
            c.grid(row=0, column=i, sticky="nsew",
                   padx=(0 if i == 0 else 5, 0 if i == len(specs) - 1 else 5))
            cards.columnconfigure(i, weight=1, uniform="status")
            self.cards[key] = c

    def _build_action_strip(self):
        """置顶固定操控与冲刺调速栏：不随长表单滚走，随时可调冲刺速度、启动、演练或一键停止。"""
        strip = tk.Frame(
            self, bg=PALETTE["surface"],
            highlightbackground=PALETTE["border"],
            highlightthickness=1, padx=10, pady=6,
        )
        strip.pack(fill=X, padx=14, pady=(0, 8))
        self.action_strip = strip

        self.top_btn_start = ttk.Button(
            strip, text="启动脚本", style="Primary.TButton",
            command=lambda: self._start(False))
        self.top_btn_start.pack(side=LEFT, padx=(0, 6))

        self.top_btn_dry = ttk.Button(
            strip, text="脚本演练",
            command=lambda: self._start(True))
        self.top_btn_dry.pack(side=LEFT, padx=(0, 6))

        self.top_btn_stop = ttk.Button(
            strip, text="停止", style="Danger.TButton",
            command=self._stop, state="disabled")
        self.top_btn_stop.pack(side=LEFT, padx=(0, 6))

        self.top_btn_stop_all = ttk.Button(
            strip, text="停止全部", style="SmDanger.TButton",
            command=self._stop_all, state="disabled")
        self.top_btn_stop_all.pack(side=LEFT, padx=(0, 12))

        tk.Frame(strip, width=1, bg=PALETTE["border"]).pack(
            side=LEFT, fill=Y, padx=(0, 10), pady=2)

        ttk.Label(strip, text="冲刺参数", style="Teal.TLabel").pack(
            side=LEFT, padx=(0, 8))
        for label, var, width in (
            ("提前量(s)", self.lead_var, 5),
            ("间隔(s)", self.interval_var, 6),
            ("时长(s)", self.timeout_var, 5),
        ):
            ttk.Label(strip, text=label, style="InsetKey.TLabel").pack(
                side=LEFT, padx=(0, 3))
            ent = ttk.Entry(strip, textvariable=var, width=width,
                            style="Param.TEntry")
            ent.pack(side=LEFT, padx=(0, 8))
            ent.bind("<FocusOut>", lambda _e: self._persist_rush_params())

        for p_label, p_val in (("极速0.02s", "0.02"),
                               ("标准0.05s", "0.05"),
                               ("稳健0.10s", "0.10")):
            ttk.Button(
                strip, text=p_label, style="Sm.TButton",
                command=lambda v=p_val: self._set_rush_interval(v),
            ).pack(side=LEFT, padx=2)

        ttk.Button(
            strip, text="监听设置…", style="Sm.TButton",
            command=self._show_watcher,
        ).pack(side=RIGHT)
        ttk.Button(
            strip, text="OneBot插件…", style="Sm.TButton",
            command=self._show_onebot,
        ).pack(side=RIGHT, padx=(0, 6))

    def _build_main(self):
        main = ttk.Frame(self)
        main.pack(fill=BOTH, expand=True, padx=14, pady=(0, 6))
        self.task_rail = ttk.Frame(main, style="Rail.TFrame", width=210)
        self.task_rail.pack(side=LEFT, fill=Y, padx=(0, 8))
        self.task_rail.pack_propagate(False)
        self._build_taskbar()

        self.main_pane = tk.PanedWindow(
            main, orient=tk.HORIZONTAL, borderwidth=0, sashwidth=6,
            sashrelief="flat", opaqueresize=False, background=PALETTE["border"])
        self.main_pane.pack(side=LEFT, fill=BOTH, expand=True)
        self._left_wrap_labels = []
        self.left_scroll = ScrollableFrame(
            self.main_pane, on_width_change=self._on_left_width_changed)
        self.term_frame = ttk.Frame(self.main_pane)
        self.main_pane.add(self.left_scroll, width=450, minsize=360,
                           stretch="never")
        self.main_pane.add(self.term_frame, minsize=390, stretch="always")
        self._build_left_nav()
        self._build_console()
        self._build_info()
        self._build_logs()
        # 所有左栏控件创建完成后，统一挂上滚轮/触控板/触摸滚动支持
        self.left_scroll.bind_wheel_tree()

    def _build_left_nav(self):
        """中栏顶部 4 格快速定位锚点条：长表单一键跳转不迷路。"""
        bar = tk.Frame(self.left_scroll.body, bg=PALETTE["surface"],
                       highlightbackground=PALETTE["border"],
                       highlightthickness=1, padx=6, pady=5)
        bar.pack(fill=X, pady=(0, 10))
        self._left_nav_bar = bar
        for col, (label, target_fn) in enumerate((
                ("运行配置", lambda: self.left_scroll.scroll_to_top()),
                ("信息档案", lambda: self.left_scroll.scroll_to_widget(
                    getattr(self, "_profile_section", None))),
                ("填写字段", lambda: self.left_scroll.scroll_to_widget(
                    getattr(self, "fields_box", None))),
                ("底部保存", lambda: self.left_scroll.scroll_to_bottom()))):
            bar.columnconfigure(col, weight=1, uniform="nav-pill")
            ttk.Button(bar, text=label, style="NavPill.TButton",
                       command=target_fn).grid(row=0, column=col, sticky="ew", padx=2)

    def _build_dock(self):
        self.dock = LiquidDock(self, [
            ("⚡", "极速监听", "teal_text", self._show_watcher),
            ("🤖", "OneBot插件", "purple", self._show_onebot),
            ("◈", "预览提交数据", "teal_text", self._preview),
            ("＋", "新建任务", "green", self._new_task),
            ("✓", "保存信息", "teal_text", lambda: self._save_config(False)),
            ("⌂", "打开数据目录", "muted", self._open_data_dir),
            ("↑", "检查更新", "blue", self._show_update),
            ("⚙", "设置与关于", "muted", self._show_settings),
        ])
        self.dock.pack(fill=X, side="bottom")

    def _sync_dock_status(self):
        dock = self.__dict__.get("dock")
        if dock is not None:
            mask_on = bool(self.mask_var.get()) if hasattr(self, "mask_var") else False
            onebot_on = bool(self.__dict__.get("_onebot_enabled", False))
            watch_on = bool(self.__dict__.get("_watcher_enabled", False))
            if onebot_on:
                listen_txt = "OneBot v11 运行中（剪贴板已互斥禁用）"
            elif watch_on:
                listen_txt = "剪贴板监听：开启"
            else:
                listen_txt = "剪贴板监听：关闭"
            dock.set_status("%s · 日志脱敏：%s · 本地原子存储保护"
                            % (listen_txt, "开启" if mask_on else "关闭"))

    def _on_left_width_changed(self, width):
        wrap = max(240, int(width) - 42)
        kept = []
        for label in self._left_wrap_labels:
            try:
                if label.winfo_exists():
                    label.configure(wraplength=wrap)
                    kept.append(label)
            except tk.TclError:
                pass
        self._left_wrap_labels = kept

    def _register_wrap_label(self, label):
        self._left_wrap_labels.append(label)
        return label

    def _build_overlays(self):
        self._build_toast()
        self._build_preview_window()
        self._build_settings()

    # -------------------- 运行配置（左栏） --------------------
    def _build_console(self):
        outer, body, _tag = self._panel(self.left_scroll.body, "运行配置",
                                       "原脚本参数", fast_scroll=True)
        outer.pack(fill=X, pady=(0, 12))
        ttk.Label(body, text="本次表单链接（完整 URL 或末尾 token）",
                  style="CardMuted.TLabel").pack(anchor="w")
        row = ttk.Frame(body, style="Card.TFrame")
        row.pack(fill=X, pady=(4, 0))
        self.link_var = StringVar()
        self.link_entry = ttk.Entry(row, textvariable=self.link_var, style="Mono.TEntry")
        self.link_entry.pack(side=LEFT, fill=X, expand=True)
        ttk.Button(row, text="读取表单",
                   command=lambda: self._load_form(False)).pack(side=LEFT, padx=(6, 0))
        self._register_wrap_label(ttk.Label(
            body, text="每次活动链接不同，读取后自动按本次表单结构生成下方填写项。"
            "粘贴完整 URL（如 https://jsj.top/f/xxxxx）或末尾 token。",
            style="CardHint.TLabel", wraplength=380)).pack(anchor="w", pady=(4, 10))

        grid = ttk.Frame(body, style="Inset.TFrame", padding=(10, 8))
        grid.pack(fill=X)
        self.form_labels = {}
        for i, (k, label, initial) in enumerate([
                ("name", "表单名称", "未读取"), ("status", "状态", "--"),
                ("open", "开放时间", "--"), ("captcha", "验证码", "--"),
                ("fields", "字段数", "--")]):
            ttk.Label(grid, text=label, style="InsetKey.TLabel").grid(
                row=i, column=0, sticky="w", pady=2)
            v = ttk.Label(grid, text=initial, style="Inset.TLabel",
                          wraplength=280, justify=LEFT)
            v.grid(row=i, column=1, sticky="w", padx=10, pady=2)
            self.form_labels[k] = v
        self.warn_label = self._register_wrap_label(ttk.Label(
            body, text="", style="Warnbox.TLabel",
            wraplength=350, justify=LEFT, padding=(10, 8)))

        ttk.Label(body, text="运行方式", style="CardMuted.TLabel").pack(
            anchor="w", pady=(12, 4))
        opts = ttk.Frame(body, style="Card.TFrame")
        opts.pack(fill=X)
        self._warn_anchor = opts
        self.quick_var = BooleanVar(value=False)
        self.dry_var = BooleanVar(value=False)
        self.auto_reply_var = BooleanVar(value=True)
        for text, var in [("快速模式 --quick", self.quick_var),
                          ("仅演练 --dry-run", self.dry_var),
                          ("自动应答终端提问", self.auto_reply_var)]:
            ttk.Checkbutton(opts, text=text, variable=var,
                            style="Card.TCheckbutton").pack(side=LEFT, padx=(0, 10))

        ttk.Label(body, text="目标开放时间来源（交互模式由平台自动应答）",
                  style="CardMuted.TLabel").pack(anchor="w", pady=(12, 4))
        self.time_mode_var = StringVar(value="1")
        self.time_mode_cb = ttk.Combobox(body, values=TIME_MODE_TEXTS,
                                          state="readonly")
        self.time_mode_cb.bind("<<ComboboxSelected>>", self._on_time_mode)
        self.time_mode_cb.pack(fill=X)
        self.manual_time_var = StringVar()
        ttk.Entry(body, textvariable=self.manual_time_var, style="Mono.TEntry").pack(
            fill=X, pady=(6, 0))
        ttk.Label(body, text="手动时间：2026-11-20 20:00:00（北京时间）",
                  style="CardHint.TLabel").pack(anchor="w")
        self._set_time_mode("1")

        ttk.Label(body, text="冲刺参数", style="CardMuted.TLabel").pack(
            anchor="w", pady=(12, 4))
        grid3 = ttk.Frame(body, style="Card.TFrame")
        grid3.pack(fill=X)
        for i, (label, var) in enumerate([("提前量(秒)", self.lead_var),
                                          ("间隔(秒)", self.interval_var),
                                          ("时长(秒)", self.timeout_var)]):
            cell = tk.Frame(grid3, bg=PALETTE["input"],
                            highlightbackground=PALETTE["border"],
                            highlightthickness=1, padx=6, pady=5)
            cell.grid(row=0, column=i, sticky="ew",
                      padx=(0 if i == 0 else 4, 0 if i == 2 else 4))
            grid3.columnconfigure(i, weight=1, uniform="rush-param")
            ttk.Label(cell, text=label, style="InsetKey.TLabel").pack(anchor="w")
            ent = ttk.Entry(cell, textvariable=var, style="Param.TEntry")
            ent.pack(fill=X, pady=(3, 0))
            ent.bind("<FocusOut>", lambda _e: self._persist_rush_params())
        speed_row = ttk.Frame(body, style="Card.TFrame")
        speed_row.pack(fill=X, pady=(6, 0))
        ttk.Label(speed_row, text="速度档位：", style="CardHint.TLabel").pack(side=LEFT)
        for p_label, p_val in (("极速 0.02s", "0.02"),
                               ("高频 0.03s", "0.03"),
                               ("标准 0.05s", "0.05"),
                               ("稳健 0.10s", "0.10")):
            ttk.Button(
                speed_row, text=p_label, style="Sm.TButton",
                command=lambda v=p_val: self._set_rush_interval(v),
            ).pack(side=LEFT, padx=2)
        self._register_wrap_label(ttk.Label(
            body, text="提前量为正数＝开放前开始冲；默认 -6 表示开放后 6 秒起跑"
            "（原脚本默认值）。间隔越小冲刺越快。", style="CardHint.TLabel",
            wraplength=380)).pack(anchor="w", pady=(6, 10))

        btns = ttk.Frame(body, style="Card.TFrame")
        btns.pack(fill=X)
        btns.columnconfigure(0, weight=14)
        btns.columnconfigure(1, weight=10)
        btns.columnconfigure(2, weight=8)
        btns.columnconfigure(3, weight=8)
        self.btn_start = ttk.Button(btns, text="启动脚本",
                                    style="Primary.TButton",
                                    command=lambda: self._start(False))
        self.btn_start.grid(row=0, column=0, sticky="ew", padx=(0, 5))
        self.btn_dry = ttk.Button(btns, text="演练自检",
                                  command=lambda: self._start(True))
        self.btn_dry.grid(row=0, column=1, sticky="ew", padx=(0, 5))
        self.btn_stop = ttk.Button(btns, text="停止", style="Danger.TButton",
                                   command=self._stop, state="disabled")
        self.btn_stop.grid(row=0, column=2, sticky="ew", padx=(0, 5))
        self.btn_stop_all = ttk.Button(btns, text="全停", style="SmDanger.TButton",
                                       command=self._stop_all, state="disabled")
        self.btn_stop_all.grid(row=0, column=3, sticky="ew")

    def _on_time_mode(self, _event=None):
        idx = self.time_mode_cb.current()
        if 0 <= idx < len(TIME_MODE_TEXTS):
            self.time_mode_var.set(str(idx + 1))
        self._clear_combobox_selection(self.time_mode_cb)

    def _set_time_mode(self, value):
        try:
            idx = int(str(value)) - 1
        except (TypeError, ValueError):
            idx = 0
        idx = max(0, min(len(TIME_MODE_TEXTS) - 1, idx))
        self.time_mode_var.set(str(idx + 1))
        self.time_mode_cb.current(idx)
        self._clear_combobox_selection(self.time_mode_cb)

    # -------------------- 报名信息（左栏） --------------------
    def _build_info(self):
        outer, body, tag_label = self._panel(self.left_scroll.body, "报名信息",
                                             "按表单结构动态生成", fast_scroll=True)
        outer.pack(fill=X, pady=(0, 8))
        self.field_tag = tag_label

        prof = tk.Frame(body, bg=PALETTE["surface"],
                        highlightbackground=PALETTE["border"], highlightthickness=1,
                        padx=10, pady=9)
        prof.pack(fill=X, pady=(0, 12))
        self._profile_section = prof
        tk.Label(prof, text="个人信息档案 · 保存多套，一键切换",
                 bg=PALETTE["surface"], fg=PALETTE["teal"],
                 font=(font_family(), 9, "bold")).pack(anchor="w", pady=(0, 8))

        profile_select_row = ttk.Frame(prof, style="Card.TFrame")
        profile_select_row.pack(fill=X)
        self.profile_sel = ttk.Combobox(profile_select_row, state="readonly", values=[])
        self.profile_sel.pack(side=LEFT, fill=X, expand=True)
        self.profile_sel.bind("<<ComboboxSelected>>", self._on_profile_select)

        profile_button_row = ttk.Frame(prof, style="Card.TFrame")
        profile_button_row.pack(fill=X, pady=(6, 0))
        for column in range(4):
            profile_button_row.columnconfigure(column, weight=1,
                                                uniform="profile-actions")
        self.profile_btns = {}
        for column, (key, text, cmd) in enumerate([
                ("apply", "应用", self._apply_profile),
                ("update", "更新", self._update_profile),
                ("rename", "重命名", self._rename_profile),
                ("delete", "删除", self._delete_profile)]):
            b = ttk.Button(profile_button_row, text=text,
                           style=("SmDanger.TButton"
                                  if key == "delete" else "Sm.TButton"),
                           command=cmd)
            b.grid(row=0, column=column, sticky="ew", padx=2)
            self.profile_btns[key] = b

        row2 = ttk.Frame(prof, style="Card.TFrame")
        row2.pack(fill=X, pady=(8, 0))
        self.profile_name_var = StringVar()
        ttk.Entry(row2, textvariable=self.profile_name_var).pack(
            side=LEFT, fill=X, expand=True)
        ttk.Button(row2, text="把当前信息存为新档案",
                   style="SmPrimary.TButton",
                   command=self._add_profile).pack(side=LEFT, padx=(6, 0))
        self.profile_hint = self._register_wrap_label(ttk.Label(
            prof, text="", style="InsetKey.TLabel",
            wraplength=360, justify=LEFT))
        self.profile_hint.pack(anchor="w", pady=(8, 0))

        self.fields_box = ttk.Frame(body, style="Card.TFrame")
        self.fields_box.pack(fill=X)
        self.fields_box.columnconfigure(0, weight=1)

        bottom = ttk.Frame(body, style="Card.TFrame")
        bottom.pack(fill=X, pady=(12, 0))
        ttk.Button(bottom, text="保存信息", style="Primary.TButton",
                   command=lambda: self._save_config(False)).pack(side=LEFT)
        ttk.Button(bottom, text="重新载入", command=self._reload_config) \
            .pack(side=LEFT, padx=6)
        self._register_wrap_label(ttk.Label(
            body, text="保存后写入「报名信息.json」；联动隐藏的字段不会写入，"
            "与原脚本行为一致。", style="CardHint.TLabel",
            wraplength=380)).pack(anchor="w", pady=(8, 0))

    # -------------------- 实时终端（右栏） --------------------
    def _build_logs(self):
        outer = ttk.Frame(self.term_frame, style="Glass.TFrame", padding=(7, 6))
        outer.pack(fill=BOTH, expand=True)
        head = ttk.Frame(outer, style="CardHead.TFrame", padding=(8, 6))
        head.pack(fill=X)
        ttk.Label(head, text="实时终端", style="PanelTitle.TLabel").pack(side=LEFT)
        self.wait_label = ttk.Label(head, text="", style="PanelWarn.TLabel")
        self.wait_label.pack(side=LEFT, padx=(8, 0))
        spacer = ttk.Frame(head, style="CardHead.TFrame")
        spacer.pack(side=LEFT, fill=X, expand=True)
        self.autoscroll_var = BooleanVar(value=True)
        ttk.Checkbutton(head, text="自动滚动", variable=self.autoscroll_var,
                        style="Head.TCheckbutton").pack(side=LEFT, padx=(8, 4))
        ttk.Button(head, text="清空", style="Sm.TButton",
                   command=self._clear_logs).pack(side=LEFT, padx=4)
        ttk.Button(head, text="导出日志", style="Sm.TButton",
                   command=self._export_logs).pack(side=LEFT)

        self.log_view = LogView(outer)
        self.log_view.frame.pack(fill=BOTH, expand=True, pady=(5, 0))

        send_bar = ttk.Frame(outer, style="CardHead.TFrame", padding=(10, 7))
        send_bar.pack(fill=X)
        self.stdin_var = StringVar()
        entry = ttk.Entry(send_bar, textvariable=self.stdin_var, style="Mono.TEntry")
        entry.pack(side=LEFT, fill=X, expand=True)
        entry.bind("<Return>", lambda _e: self._send_entry())
        ttk.Button(send_bar, text="发送", style="Primary.TButton",
                   command=self._send_entry).pack(side=LEFT, padx=(8, 0))

        keycap_bar = ttk.Frame(outer, style="Card.TFrame", padding=(10, 6))
        keycap_bar.pack(fill=X)
        ttk.Label(keycap_bar, text="快捷应答：", style="CardMuted.TLabel").pack(
            side=LEFT, padx=(0, 6))
        for label, value in [("回车", ""), ("1", "1"), ("2", "2"), ("3", "3"),
                             ("m", "m"), ("q", "q")]:
            ttk.Button(keycap_bar, text=label, style="Keycap.TButton",
                       command=lambda v=value: self._send_quick(v)) \
                .pack(side=LEFT, padx=3)
        self.stdin_hint = tk.Label(
            outer, bg=PALETTE["glass"], fg=PALETTE["dim"],
            font=(font_family(), 9), anchor="w", justify=LEFT,
            text="向脚本终端发送一行（回车发送）；自动应答关闭时在此手动回复。")
        self.stdin_hint.pack(fill=X, padx=10, pady=(0, 6))

    # -------------------- 浮层：toast / 预览 / 设置 --------------------
    def _build_toast(self):
        # Toast remains inside the main toplevel. A separate overrideredirect
        # window can become a new macOS Space/focus target in full-screen mode.
        outer = tk.Frame(self, bg=PALETTE["glass"],
                         highlightbackground=PALETTE["border_hover"],
                         highlightthickness=1)
        accent = tk.Frame(outer, bg=PALETTE["aurora_cyan"], width=4)
        accent.pack(side=LEFT, fill=Y)
        label = tk.Label(outer, text="", bg=PALETTE["surface2"],
                         fg=PALETTE["text"], font=(font_family(), 10),
                         wraplength=360, justify=LEFT, padx=14, pady=10)
        label.pack(side=LEFT, fill=BOTH, expand=True)
        self.toast_win = outer
        self.toast_accent = accent
        self.toast_label = label

    def _build_preview_window(self):
        win = tk.Toplevel(self)
        win.title("本次将提交的信息（按联动规则自动选取）")
        win.geometry("680x440")
        win.configure(bg=PALETTE["bg"])
        win.withdraw()
        SpecularBar(win, height=2, bg_key="bg").pack(fill=X, padx=14, pady=(2, 0))
        head = ttk.Frame(win, style="Header.TFrame", padding=(14, 10))
        head.pack(fill=X, padx=14, pady=(8, 4))
        ttk.Label(head, text="本次将提交的信息（按联动规则自动选取）",
                  style="HeaderTitle.TLabel").pack(anchor="w")
        ttk.Label(head, text="仅显示当前可见且将参与提交的字段与编码值（尚未发送）。",
                  style="HeaderMuted.TLabel").pack(anchor="w", pady=(2, 0))
        body = ttk.Frame(win, style="Glass.TFrame", padding=(10, 10))
        body.pack(fill=BOTH, expand=True, padx=14, pady=(4, 14))
        cols = ("field", "display", "value")
        self.preview_tree = ttk.Treeview(body, columns=cols, show="headings")
        for col, name, width in [("field", "字段", 150),
                                 ("display", "显示值", 210),
                                 ("value", "提交值", 240)]:
            self.preview_tree.heading(col, text=name)
            self.preview_tree.column(col, width=width, anchor="w")
        sb = ttk.Scrollbar(body, orient="vertical",
                           command=self.preview_tree.yview)
        self.preview_tree.configure(yscrollcommand=sb.set)
        self.preview_tree.pack(side=LEFT, fill=BOTH, expand=True)
        sb.pack(side=RIGHT, fill=Y, padx=(4, 0))
        win.protocol("WM_DELETE_WINDOW", win.withdraw)
        self.preview_window = win

    def _build_settings(self):
        """附加设置与关于：不占用主界面，从「帮助」菜单或底部 Dock 打开。"""
        win = tk.Toplevel(self)
        win.title("设置与关于")
        win.geometry("680x680")
        win.configure(bg=PALETTE["bg"])
        win.withdraw()
        SpecularBar(win, height=2, bg_key="bg").pack(fill=X, padx=14, pady=(2, 0))
        parent = ttk.Frame(win, padding=14)
        parent.pack(fill=BOTH, expand=True)
        parent.columnconfigure(0, weight=1)

        box = ttk.LabelFrame(parent, text="本地数据与隐私", padding=12)
        box.pack(fill=X)
        self.datadir_var = StringVar(value=str(data_paths.data_dir()))
        row = ttk.Frame(box)
        row.pack(fill=X, pady=(4, 8))
        ttk.Entry(row, textvariable=self.datadir_var,
                  state="readonly").pack(side=LEFT, fill=X, expand=True)
        ttk.Button(row, text="打开目录", command=self._open_data_dir) \
            .pack(side=LEFT, padx=6)
        ttk.Label(box, text=(
            "· 报名信息按任务隔离保存于 tasks/<任务>/报名信息.json，写入前自动生成备份；\n"
            "· 多人档案保存于 profiles.json，支持新建 / 更新 / 重命名 / 删除 / 切换 / 导入导出；\n"
            "· 仓库与发布包不包含任何真实姓名、学号、电话、表单 token 或运行日志；\n"
            "· 运行日志默认只存在于内存，导出文件由用户自行选择保存位置。"),
            style="CardHint.TLabel", justify=LEFT).pack(anchor="w")

        adv = ttk.LabelFrame(parent, text="高级选项", padding=12)
        adv.pack(fill=X, pady=(10, 0))
        theme_row = ttk.Frame(adv, style="Card.TFrame")
        theme_row.pack(fill=X, pady=(0, 8))
        ttk.Label(theme_row, text="界面主题", style="CardMuted.TLabel") \
            .pack(side=LEFT, padx=(0, 12))
        self.theme_buttons = ttk.Frame(theme_row, style="Card.TFrame")
        self.theme_buttons.pack(side=LEFT)
        for value, label in THEME_CHOICES:
            ttk.Radiobutton(
                self.theme_buttons, text=label, value=value,
                variable=self.theme_mode_var, style="Theme.TRadiobutton",
                command=self._on_theme_changed).pack(side=LEFT, padx=(0, 10))
        self.mask_var = BooleanVar(value=False)
        self.modify_var = BooleanVar(value=False)
        ttk.Checkbutton(adv, text="日志脱敏显示（仅影响显示，不影响提交数据）",
                        variable=self.mask_var, command=self._on_mask_changed,
                        style="Card.TCheckbutton").pack(anchor="w")
        ttk.Checkbutton(adv, text="启动时逐项确认信息（等价于终端输入 m）",
                        variable=self.modify_var,
                        style="Card.TCheckbutton").pack(anchor="w", pady=(6, 0))
        self.update_var = BooleanVar(value=True)
        ttk.Checkbutton(adv, text="启动时自动检查新版本（需联网访问 GitHub）",
                        variable=self.update_var,
                        command=self._on_update_check_changed,
                        style="Card.TCheckbutton").pack(anchor="w", pady=(6, 0))
        self.autostart_var = BooleanVar(value=False)
        ttk.Checkbutton(adv, text="开机自动启动 JinFlow（支持 Windows / macOS）",
                        variable=self.autostart_var,
                        command=self._on_autostart_changed,
                        style="Card.TCheckbutton").pack(anchor="w", pady=(6, 0))
        self.minimize_close_var = BooleanVar(value=False)
        ttk.Checkbutton(adv, text="关闭窗口退出时最小化（后台保留监听与任务，菜单「文件 → 退出」可彻底退出）",
                        variable=self.minimize_close_var,
                        command=self._on_minimize_close_changed,
                        style="Card.TCheckbutton").pack(anchor="w", pady=(6, 0))

        env = ttk.LabelFrame(parent, text="运行环境", padding=12)
        env.pack(fill=X, pady=(10, 0))
        system, arch = data_paths.platform_label()
        self.env_text = (
            "应用版本：%s %s\n"
            "操作系统：%s · 架构：%s\n"
            "Python  ：%s（%s）\n"
            "界面    ：tkinter/ttk %s（原生窗口，无需终端）\n"
            "数据目录：%s" % (__app_name__, __version__, system, arch,
                             sys.version.split()[0], sys.platform,
                             getattr(tk, "TkVersion", "?"),
                             data_paths.data_dir()))
        ttk.Label(env, text=self.env_text, style="Card.TLabel",
                  justify=LEFT).pack(anchor="w")

        about = ttk.LabelFrame(parent, text="说明与合规", padding=12)
        about.pack(fill=X, pady=(10, 0))
        ttk.Label(about, text=(
            "本工具沿用原有业务逻辑：动态读取表单字段与联动规则、只提交当前可见字段、"
            "按服务器时间校准、开放瞬间高频提交、重复提交保护。\n"
            "仅适用于未启用验证码的表单。请遵守目标平台服务条款与活动规则，"
            "仅用于本人合法报名，勿用于批量刷单或干扰服务。\n"
            "本项目为开源桌面客户端，与表单平台官方无关联。"),
            style="CardHint.TLabel", justify=LEFT, wraplength=600).pack(anchor="w")
        win.protocol("WM_DELETE_WINDOW", win.withdraw)
        self.settings_window = win

    def _show_settings(self):
        self.settings_window.deiconify()
        self.settings_window.lift()

    def _show_preview(self):
        self.preview_window.deiconify()
        self.preview_window.lift()

    # ==================== 事件循环 ====================
    def _toggle_fullscreen(self, _event=None):
        self.attributes("-fullscreen", not self.attributes("-fullscreen"))
        return "break"

    def _leave_fullscreen(self, _event=None):
        if self.attributes("-fullscreen"):
            self.attributes("-fullscreen", False)
            return "break"

    def _on_window_configure(self, event):
        size = (event.width, event.height)
        if event.widget is not self or size == self._configured_size:
            return
        self._configured_size = size
        if self._window_transition_after is not None:
            self.after_cancel(self._window_transition_after)
        self._window_transition_after = self.after(100, self._finish_window_transition)

    def _finish_window_transition(self):
        self._window_transition_after = None
        self._render_task_tabs()
        self._tick_countdown()
        self._render_state()

    def _poll(self):
        self._poll_after = None
        # Yield to native painting even when a running task keeps the queue busy.
        deadline = time.monotonic() + 0.008
        delay = 16
        try:
            while time.monotonic() < deadline:
                kind, tid, payload = self.event_queue.get_nowait()
                if kind == "startup_update":
                    if not self._manual_update_check:
                        self._show_update_banner(payload)
                    continue
                if kind == "watcher_triggered":
                    if isinstance(payload, dict):
                        src = payload.get("source") or "极速监听"
                        f_url = payload.get("url") or ""
                    else:
                        src = "极速监听"
                        f_url = str(payload or "")
                    self._toast("⚡ [%s] 秒级捕获群链接，正在按冲刺参数启动：%s" % (src, f_url))
                    continue
                if kind == "watcher_ignored":
                    self._toast(str(payload), "warn")
                    continue
                if kind == "watcher_result":
                    self._handle_watcher_result(payload)
                    continue
                if kind == "onebot_status":
                    ob_win = self.__dict__.get("onebot_window")
                    if ob_win is not None:
                        try:
                            if ob_win.winfo_exists():
                                ob_plugin = self.__dict__.get("onebot_plugin")
                                if ob_plugin is not None:
                                    ob_win.refresh_status(
                                        ob_plugin.status_snapshot(),
                                        ob_plugin.recent_events(),
                                    )
                        except tk.TclError:
                            pass
                    continue
                self.manager.apply_event(kind, tid, payload)
                self._handle_event(kind, tid, payload)
        except queue.Empty:
            busy_listen = (
                self.__dict__.get("_watcher_enabled", False)
                or self.__dict__.get("_onebot_enabled", False)
            )
            delay = 25 if busy_listen else 100
        now = now_beijing()
        clock = now.strftime("%Y-%m-%d %H:%M:%S")
        left_scroll = self.__dict__.get("left_scroll")
        scrolling = bool(left_scroll is not None and left_scroll.is_scrolling)
        transitioning = self._window_transition_after is not None or scrolling
        if clock != self._last_clock:
            self.clock_var.set(format_beijing_time(now))
            self._last_clock = clock
            if not transitioning:
                self._render_task_tabs()
                if self._tick_countdown():
                    self._render_state()
        nc = self.__dict__.get("native_clipboard")
        if (not transitioning
                and self.__dict__.get("_watcher_enabled", False)
                and (nc is None or not nc.has_native_backend)
                and time.monotonic() - self.__dict__.get("_last_clipboard_poll", 0.0) >= 0.04):
            self._last_clipboard_poll = time.monotonic()
            self._poll_clipboard()
        if (not transitioning and self.theme_mode == "system" and
                time.monotonic() - self._last_theme_probe >= 2.0):
            self._last_theme_probe = time.monotonic()
            system_mode = detect_system_mode()
            if system_mode != self.system_mode:
                self.system_mode = system_mode
                self._apply_theme(persist=False)
        if not self._closed:
            self._poll_after = self.after(delay, self._poll)

    def _handle_event(self, kind, tid, payload):
        if kind == "question":
            self._show_question(tid, payload)
            return
        if kind == "form_result":
            if tid == self.active_task:
                self._handle_form_result(payload)
            return
        transitioning = self._window_transition_after is not None
        if not transitioning and kind in ("tasks", "state", "finished"):
            self._render_task_tabs()
        if tid != self.active_task:
            return
        if kind == "log":
            self._append_log(payload)
        elif kind == "state":
            if not transitioning:
                self._render_state()
        elif kind == "form":
            self.form = dict(payload)
            self._render_form_info()
            self._render_fields()
        elif kind == "preview":
            self._render_preview(payload)
        elif kind == "finished":
            if not transitioning:
                self._render_state()
            self._toast("任务结束：%s（共尝试 %s 次）" %
                        (payload.get("phase", ""), payload.get("attempt", 0)),
                        "ok" if payload.get("success") else "warn")
        self._update_buttons()

    def _tick_countdown(self):
        t = self.manager.get(self.active_task)
        if not t or t.stats["state"] not in ("waiting", "starting", "preparing"):
            return
        open_time = t.stats.get("open_time") or ""
        if not open_time:
            return
        try:
            dt = datetime.strptime(open_time, "%Y-%m-%d %H:%M:%S") \
                .replace(tzinfo=CST)
            remain = max(0.0, (dt - datetime.now(CST)).total_seconds())
            t.stats["countdown"] = remain
            return True
        except ValueError:
            pass

    def _toast(self, text, kind="info"):
        color = {"ok": PALETTE["green"], "err": PALETTE["red"],
                 "warn": PALETTE["amber"]}.get(kind, PALETTE["action"])
        self.toast_accent.configure(bg=color)
        self.toast_label.configure(text=text)
        self.toast_win.place(relx=1.0, rely=1.0, anchor="se", x=-22, y=-48)
        self.toast_win.tkraise()
        if self._toast_after:
            try:
                self.after_cancel(self._toast_after)
            except Exception:
                pass
        self._toast_after = self.after(3200, self.toast_win.place_forget)

    # ==================== 任务切换与刷新 ====================
    def _render_task_tabs(self):
        tasks = self.manager.list()
        sig = tuple((t["id"], t["name"]) for t in tasks)
        if sig != self._tab_sig:
            for child in self.task_buttons.winfo_children():
                child.destroy()
            self._task_buttons_map = {}
            for t in tasks:
                card = tk.Frame(self.task_buttons, bg=PALETTE["surface"],
                                highlightbackground=PALETTE["border"],
                                highlightthickness=1)
                card.pack(fill=X, pady=(0, 6))
                strip = tk.Frame(card, width=3, bg=PALETTE["border"])
                strip.pack(side=LEFT, fill=Y)
                inner = tk.Frame(card, bg=PALETTE["surface"], padx=6, pady=5)
                inner.pack(side=LEFT, fill=BOTH, expand=True)
                top_row = tk.Frame(inner, bg=PALETTE["surface"])
                top_row.pack(fill=X)
                main = ttk.Button(
                    top_row, command=lambda tid=t["id"]: self._switch_task(tid))
                main.pack(side=LEFT, fill=X, expand=True)
                rf = ttk.Button(
                    top_row, text="↻", style="Refresh.TButton",
                    command=lambda tid=t["id"]: self._refresh_task(tid, True))
                rf.pack(side=RIGHT, padx=(4, 0))
                state = tk.Label(inner, text="", bg=PALETTE["surface"],
                                 fg=PALETTE["dim"], font=(font_family(), 8),
                                 anchor="w")
                state.pack(fill=X, pady=(3, 0))
                self._task_buttons_map[t["id"]] = (card, main, state, rf, strip)
            self._tab_sig = sig
        for t in tasks:
            item = self._task_buttons_map.get(t["id"])
            if item is None:
                continue
            card, main, state, _rf, strip = item
            active = t["id"] == self.active_task
            try:
                main.configure(text=t["name"], style="TabActive.TButton"
                               if active else "Tab.TButton")
                strip.configure(bg=PALETTE["action"] if active else PALETTE["border"])
                card.configure(highlightbackground=PALETTE["action"] if active
                               else PALETTE["border"])
                if t["running"]:
                    st_text = "运行 PID %s" % t.get("pid")
                    st_color = (PALETTE["amber"] if t.get("state") == "rushing"
                                else PALETTE["green"])
                else:
                    st_text = t.get("phase") or t.get("state") or "空闲"
                    st_color = PALETTE["dim"]
                state.configure(text=st_text, fg=st_color)
            except tk.TclError:
                pass
        try:
            self.btn_task_add.configure(state="disabled" if len(tasks) >= MAX_TASKS
                                        else "normal")
            self.btn_task_close.configure(state="disabled" if len(tasks) <= 1
                                          else "normal")
            if hasattr(self, "task_count_label"):
                self.task_count_label.configure(text="(%d/%d)" % (len(tasks), MAX_TASKS))
        except tk.TclError:
            pass
        self.task_hint.configure(
            text="已开 %d/%d 个任务 · 独立进程与报名信息，可同时运行。" %
            (len(tasks), MAX_TASKS))
        self._update_buttons()

    def _refresh_task(self, tid, is_tab=False):
        """等价于原面板 refreshTask：可只刷新某个任务，不切换、不影响其它任务。"""
        item = self._task_buttons_map.get(tid)
        rf = item[3] if item else None
        if rf:
            old = rf.cget("text")

            def restore(button=rf, label=old):
                try:
                    if button.winfo_exists():
                        button.configure(text=label, state="normal")
                except tk.TclError:
                    pass  # 任务标签在刷新期间被重建，旧按钮已销毁

            try:
                rf.configure(text="…", state="disabled")
            except tk.TclError:
                pass
            self.after(450, restore)
        t = self.manager.get(tid)
        if not t:
            return
        self._render_task_tabs()
        if tid == self.active_task:
            self._render_state()
            self._replay_logs()
            self._toast("已刷新「%s」的状态与终端日志" % t.name, "ok")
        else:
            s = t.stats
            self._toast("已刷新「%s」：%s · %s · 尝试 %s 次" %
                        (t.name, s.get("phase") or "空闲",
                         "运行中" if t.running else "未运行", s.get("attempt", 0)),
                        "ok")

    def _refresh_all(self):
        self._refresh_task(self.active_task, False)

    def _update_buttons(self):
        t = self.manager.get(self.active_task)
        running = bool(t and t.running)
        any_running_fn = getattr(self.manager, "any_running", None)
        any_run = bool(any_running_fn()) if callable(any_running_fn) else running
        pairs = [
            (getattr(self, "btn_start", None), running),
            (getattr(self, "btn_dry", None), running),
            (getattr(self, "btn_stop", None), not (running or any_run)),
            (getattr(self, "btn_stop_all", None), not any_run),
            (getattr(self, "top_btn_start", None), running),
            (getattr(self, "top_btn_dry", None), running),
            (getattr(self, "top_btn_stop", None), not (running or any_run)),
            (getattr(self, "top_btn_stop_all", None), not any_run),
        ]
        for button, disabled in pairs:
            if button is None:
                continue
            try:
                state = "disabled" if disabled else "normal"
                if str(button.cget("state")) != state:
                    button.configure(state=state)
            except tk.TclError:
                pass
        w_win = getattr(self, "watcher_window", None)
        if w_win is not None:
            try:
                if w_win.winfo_exists():
                    w_win.sync_run_buttons()
            except tk.TclError:
                pass
        ob_win = getattr(self, "onebot_window", None)
        if ob_win is not None:
            try:
                if ob_win.winfo_exists():
                    ob_win.sync_run_buttons()
            except tk.TclError:
                pass

    def _save_ui(self):
        self.task_ui[self.active_task] = {
            "link": self.link_var.get(), "quick": self.quick_var.get(),
            "dry": self.dry_var.get(), "auto_reply": self.auto_reply_var.get(),
            "modify": self.modify_var.get(),
            "time_mode": self.time_mode_var.get(),
            "manual_time": self.manual_time_var.get(),
            "lead": self.lead_var.get(), "interval": self.interval_var.get(),
            "timeout": self.timeout_var.get(),
            "profile_sel": self._selected_profile_id(),
            "form": json.loads(json.dumps(self.form, default=str)),
            "cfg": json.loads(json.dumps(self.cfg, default=str)),
        }
        self._refresh_task_payloads_snapshot()

    def _apply_ui(self, u):
        self.link_var.set(u.get("link", ""))
        self.quick_var.set(bool(u.get("quick")))
        self.dry_var.set(bool(u.get("dry")))
        self.auto_reply_var.set(u.get("auto_reply", True))
        self.modify_var.set(bool(u.get("modify")))
        self._set_time_mode(u.get("time_mode", "1"))
        self.manual_time_var.set(u.get("manual_time", ""))
        self.lead_var.set(u.get("lead", "-6"))
        self.interval_var.set(u.get("interval", "0.05"))
        self.timeout_var.set(u.get("timeout", "40"))
        self.form = u.get("form", self.form)
        self.cfg = u.get("cfg", {})

    def _switch_task(self, tid):
        if tid == self.active_task:
            return
        self._save_ui()
        self.active_task = tid
        self._init_task(replay=True)
        self._toast("已切换到「%s」" % self.manager.get(tid).name)

    def _init_task(self, replay=False):
        t = self.manager.get(self.active_task)
        self.cfg = self.manager.effective_config(t.id)
        u = self.task_ui.get(t.id)
        if u:
            self._apply_ui(u)
        else:
            self.link_var.set(t.cfg.get("link") or
                              str(self.cfg.get(CONFIG_LINK_KEY) or ""))
            self.quick_var.set(bool(t.cfg.get("quick")))
            self.dry_var.set(bool(t.cfg.get("dry")))
            self.auto_reply_var.set(t.cfg.get("auto_reply", True))
            self._set_time_mode(str(t.cfg.get("time_mode", "1")))
            self.manual_time_var.set(str(t.cfg.get("manual_time", "")))
            w_cfg = getattr(self, "_watcher_settings", {}) or {}
            self.lead_var.set(str(t.cfg.get("lead") or w_cfg.get("watcher_lead", "-6")))
            self.interval_var.set(str(t.cfg.get("interval") or w_cfg.get("watcher_interval", "0.05")))
            self.timeout_var.set(str(t.cfg.get("timeout") or w_cfg.get("watcher_timeout", "40")))
            self.form = dict(t.form)
        self._render_form_info()
        self._render_fields()
        self._load_profiles()
        preferred_profile = (u.get("profile_sel") if u else "") or t.profile_id
        if preferred_profile:
            self._select_profile(preferred_profile)
        if replay:
            self._replay_logs()
        if self.link_var.get().strip() and not self.form.get("ok"):
            self.after(200, lambda: self._load_form(True))
        self._refresh_task_payloads_snapshot()
        self._render_task_tabs()
        self._render_state()

    def _replay_logs(self):
        t = self.manager.get(self.active_task)
        self.log_view.clear()
        for item in t.logs[-1200:]:
            self._append_log(item)

    def _new_task(self):
        r = self.manager.create("")
        if not r["ok"]:
            self._toast(r["error"], "err")
            return
        self._switch_task(r["id"])
        self._toast("已创建「%s」：可为它选另一位报名人并单独设时间" %
                    self.manager.get(r["id"]).name, "ok")

    def _close_task(self):
        if self.active_task == "t1":
            self._toast("主任务不能关闭", "err")
            return
        if not messagebox.askyesno("关闭任务", "确定关闭当前任务？\n"
                                  "（必须先停止该任务；其目录与配置会保留，不会删除）"):
            return
        r = self.manager.close(self.active_task)
        if not r["ok"]:
            self._toast(r["error"], "err")
            return
        self.task_ui.pop(self.active_task, None)
        self.active_task = "t1"
        self._init_task(replay=True)
        self._toast("已关闭任务", "ok")

    def _rename_task(self):
        t = self.manager.get(self.active_task)
        name = simpledialog.askstring("重命名任务", "任务名称：",
                                      initialvalue=t.name, parent=self)
        if name and name.strip():
            self.manager.rename(t.id, name.strip())
            self._render_task_tabs()

    def _stop_all(self):
        self.manager.stop_all()
        self._render_task_tabs()
        self._render_state()
        self._update_buttons()
        self._toast("已向所有运行中的任务发送停止信号", "warn")

    def _stop_running_tasks(self):
        """监听面板/快捷停止：若多个任务在跑则一键全停，单任务则停当前任务。"""
        running_list = [x for x in self.manager.list() if x.get("running")]
        if len(running_list) > 1:
            self._stop_all()
        else:
            self._stop()

    # ==================== 运行状态 ====================
    def _render_state(self):
        t = self.manager.get(self.active_task)
        s = t.stats
        color_map = {"success": PALETTE["green"], "failed": PALETTE["red"],
                     "waiting": PALETTE["green"], "rushing": PALETTE["teal_text"]}
        self.cards["state"].set(s["phase"] or "空闲",
                                "PID %s · 运行 %.0fs" % (s.get("pid") or "—",
                                                       s.get("uptime") or 0)
                                if t.running else "尚未启动脚本",
                                color_map.get(s["state"], PALETTE["green"] if t.running else PALETTE["text"]))
        cd = s.get("countdown")
        if cd is None or cd == "":
            text = "--"
        elif float(cd) < 0:
            text = "已开放 %.1fs" % abs(float(cd))
        else:
            v = float(cd)
            h, m, sec = int(v // 3600), int((v % 3600) // 60), int(v % 60)
            text = (("%02d:" % h) if h else "") + "%02d:%02d" % (m, sec)
        self.cards["count"].set(text, ("开放 " + s["open_time"])
                                if s.get("open_time") else "开放时间未知",
                                PALETTE["teal_text"])
        self.cards["attempt"].set(s.get("attempt", 0),
                                  "待提交字段 %s 项" % s.get("submit_fields", 0),
                                  PALETTE["text"])
        off = s.get("offset")
        self.cards["offset"].set("--" if off is None else "%+.3fs" % float(off),
                                 "线程运行中" if t.running else
                                 ("退出码 %s" % t.exit_code if t.exit_code is not None
                                  else "进程未启动"), PALETTE["text"])
        self.cards["last"].set(s.get("last") or "--",
                               "自动应答 %s 次" % s.get("replies", 0),
                               color_map.get(s["state"], PALETTE["muted"]))
        self.wait_label.configure(
            text="  脚本等待输入  " if s.get("waiting") else "")
        self._update_buttons()

    def _render_form_info(self):
        f = self.form
        self.form_labels["name"].configure(text=f.get("name") or "未读取")
        self.form_labels["status"].configure(text=f.get("status") or "--")
        self.form_labels["open"].configure(text=f.get("open_time") or "--")
        self.form_labels["captcha"].configure(
            text=("启用（纯接口不可用）" if f.get("captcha") else "未启用（可直接提交）")
            if f.get("ok") else "--",
            style="InsetOk.TLabel" if (f.get("ok") and not f.get("captcha")) else "Inset.TLabel")
        self.form_labels["fields"].configure(
            text=("%d 个（含联动字段）" % len(f.get("fields") or []))
            if f.get("ok") else "--")
        self._show_warn(
            "该表单启用了验证码，原脚本会直接退出，需改用浏览器方案。"
            if f.get("captcha") else "")

    def _show_warn(self, text):
        """等价于原面板 warnbox 的 display:block / none。"""
        if text:
            try:
                self.warn_label.pack_forget()
            except tk.TclError:
                pass
            self.warn_label.configure(text=text)
            self.warn_label.pack(fill=X, pady=(8, 0),
                                 before=self._warn_anchor)
        else:
            self.warn_label.configure(text="")
            try:
                self.warn_label.pack_forget()
            except tk.TclError:
                pass

    def _append_log(self, item):
        self.log_view.append(item.get("ts", ""), item.get("level", "info"),
                             item.get("text", ""), mask=self.mask_var.get(),
                             scroll=self.autoscroll_var.get())

    def _render_preview(self, payload):
        self.preview_tree.delete(*self.preview_tree.get_children())
        for label, shown, value in payload.get("rows", []):
            self.preview_tree.insert("", END, values=(label, shown,
                                                      json.dumps(value, ensure_ascii=False)
                                                      if isinstance(value, (list, dict))
                                                      else str(value)))

    # ==================== 表单 / 字段 ====================
    def _load_form(self, silent=False):
        link = self.link_var.get().strip()
        if not link:
            if not silent:
                self._toast("请先填写表单链接", "err")
            return
        self._toast("正在读取表单结构…")

        def worker():
            try:
                result = self.manager.load_form(self.active_task, link)
            except Exception as e:
                result = {"ok": False, "error": str(e)}
            result = dict(result)
            result["silent"] = bool(silent)
            self.event_queue.put(("form_result", self.active_task, result))

        threading.Thread(target=worker, daemon=True).start()

    def _handle_form_result(self, result):
        if result.get("ok"):
            t = self.manager.get(self.active_task)
            self.form = dict(t.form)
            self.cfg = self.manager.effective_config(t.id)
            self._render_form_info()
            self._render_fields()
            self._toast("已读取表单：%s" % result.get("name", ""), "ok")
        else:
            self.form = {"ok": False, "fields": [], "rules": {}, "name": "",
                         "status": "", "captcha": False, "open_time": ""}
            self._show_warn(str(result.get("error", "")) +
                            "（已切换为离线纯文本编辑，原脚本启动时仍会自行读取结构）")
            self._render_fields()
            if not result.get("silent"):
                self._toast("读取失败：" + str(result.get("error", "")), "err")

    def _render_fields(self):
        for child in self.fields_box.winfo_children():
            child.destroy()
        self.field_widgets = {}
        self.field_rows = {}
        fields = self.form.get("fields") or []
        if fields:
            self.field_defs = fields
            self.field_tag.configure(text="在线结构 · %d 字段" % len(fields))
        else:
            self.field_defs = [{"api": "cfg:" + k, "label": k,
                                "typename": "NameField", "required": True,
                                "multi": False, "choices": []}
                               for k in self.cfg if k != CONFIG_LINK_KEY]
            self.field_tag.configure(text="离线模式 · 纯文本字段")
        if not self.field_defs:
            ttk.Label(self.fields_box,
                      text="暂无字段，请先在上方「读取表单」。",
                      style="CardHint.TLabel").grid(row=0, column=0, sticky="w")
            self.left_scroll.bind_wheel_tree()
            return
        wrap_width = max(240, (self.left_scroll._canvas_width or 440) - 46)
        rules = self.form.get("rules") or {}
        trigger_apis = set()
        for rule in rules.values():
            cg = (rule or {}).get("conditionGroup") or {}
            for grp in (cg.get("conditionGroups") or []):
                for cond in (grp.get("conditions") or []):
                    if cond.get("trigger"):
                        trigger_apis.add(cond["trigger"])
        for i, f in enumerate(self.field_defs):
            is_conditional = f["api"] in rules
            if is_conditional:
                row = tk.Frame(self.fields_box, bg=PALETTE["warnbox"],
                               highlightbackground=PALETTE["action"],
                               highlightthickness=1, padx=8, pady=6)
                lbl_bg = PALETTE["warnbox"]
            else:
                row = ttk.Frame(self.fields_box, style="Card.TFrame", padding=(6, 5))
                lbl_bg = PALETTE["glass"]
            row.grid(row=i, column=0, sticky="ew", pady=3)
            head_row = tk.Frame(row, bg=lbl_bg)
            head_row.grid(row=0, column=0, sticky="ew")
            tk.Label(head_row, text=f["label"], bg=lbl_bg,
                     fg=PALETTE["text"], font=(font_family(), 10)).pack(side=LEFT)
            if f["required"]:
                tk.Label(head_row, text=" *", bg=lbl_bg, fg=PALETTE["teal_text"],
                         font=(font_family(), 10, "bold")).pack(side=LEFT)
            if is_conditional:
                tag_txt, tag_fg = "联动显隐", PALETTE["teal_text"]
            elif f["api"] in trigger_apis:
                tag_txt, tag_fg = "联动源", PALETTE["green"]
            else:
                tag_txt, tag_fg = f["api"], PALETTE["dim"]
            tk.Label(head_row, text=tag_txt, bg=lbl_bg, fg=tag_fg,
                     font=("TkFixedFont", 8)).pack(side=RIGHT)
            choices = f.get("choices") or []
            var = StringVar()
            if choices and not f["multi"]:
                w = ttk.Combobox(row, textvariable=var, state="readonly",
                                 values=[n for _v, n in choices])
                w.bind("<<ComboboxSelected>>",
                       lambda _e, cb=w: self._on_field_combobox_selected(cb))
                if not f.get("required"):
                    def clear_optional(_e, v=var, cb=w):
                        v.set("")
                        self._clear_combobox_selection(cb)
                        self._refresh_visibility()
                        return "break"
                    w.bind("<BackSpace>", clear_optional)
                    w.bind("<Delete>", clear_optional)
            else:
                w = ttk.Entry(row, textvariable=var)
                w.bind("<KeyRelease>", lambda _e: self._refresh_visibility())
            w.grid(row=1, column=0, sticky="ew", pady=(4, 0))
            row.columnconfigure(0, weight=1)
            if choices:
                hint = tk.Label(row, text="可选项：" + " / ".join(n for _v, n in choices),
                                bg=lbl_bg, fg=PALETTE["dim"],
                                font=(font_family(), 9), wraplength=wrap_width,
                                justify=LEFT, anchor="w")
                hint.grid(row=2, column=0, sticky="w", pady=(3, 0))
                self._register_wrap_label(hint)
            self.field_widgets[f["api"]] = {"widget": w, "field": f, "var": var}
            self.field_rows[f["api"]] = row
        # 动态字段控件是新建的，需要重新挂滚动支持
        self.left_scroll.bind_wheel_tree()
        self._load_values()
        self._refresh_visibility()

    def _on_field_combobox_selected(self, widget):
        self._clear_combobox_selection(widget)
        self._refresh_visibility()

    def _codes(self):
        out = {}
        for api, item in self.field_widgets.items():
            f = item["field"]
            choices = f.get("choices") or []
            if not choices:
                continue
            raw = item["var"].get().strip()
            name_map = {n: v for v, n in choices}
            stripped_map = {str(n).strip(): v for v, n in choices}
            code_set = {str(v) for v, _n in choices}
            if f["multi"]:
                codes = []
                for x in raw.replace("，", ",").split(","):
                    tok = x.strip()
                    if tok in name_map:
                        codes.append(name_map[tok])
                    elif tok in stripped_map:
                        codes.append(stripped_map[tok])
                    elif tok in code_set:
                        codes.append(tok)
                if codes:
                    out[api] = codes
            else:
                if raw in name_map:
                    out[api] = name_map[raw]
                elif raw in stripped_map:
                    out[api] = stripped_map[raw]
                elif raw in code_set:
                    out[api] = raw
        return out

    def _refresh_visibility(self):
        codes = self._codes()
        rules = self.form.get("rules") or {}
        for api, row in self.field_rows.items():
            f = next((x for x in self.field_defs if x["api"] == api), None)
            if f is None:
                continue
            if is_visible(f, rules, codes):
                row.grid()
            else:
                row.grid_remove()
        if hasattr(self, "left_scroll"):
            self.left_scroll._on_configure(None)

    def _load_values(self):
        w_cfg = getattr(self, "_watcher_settings", {}) or {}
        use_smart = bool(w_cfg.get("watcher_smart_match", True))
        aliases = str(w_cfg.get("watcher_custom_aliases") or "")
        for api, item in self.field_widgets.items():
            f = item["field"]
            v = self.cfg.get(f["label"])
            if v is None and use_smart and self.cfg:
                matched, _hits = match_config_to_chosen(
                    self.cfg, [f], smart_match=True, custom_aliases=aliases)
                v = matched.get(f["api"])
            if v is None:
                item["var"].set("")
                self._clear_combobox_selection(item["widget"])
                continue
            choices = f.get("choices") or []
            if choices and not f["multi"]:
                normalized = self._normalize_choice_value(f, v)
                item["var"].set(normalized)
                self._clear_combobox_selection(item["widget"])
            elif isinstance(v, list):
                code_to_name = {str(val): n for val, n in choices}
                item["var"].set("，".join(code_to_name.get(str(x), str(x)) for x in v))
            else:
                item["var"].set(str(v))
        self._refresh_visibility()

    def _collect_values(self):
        codes = self._codes()
        rules = self.form.get("rules") or {}
        values = {}
        for api, item in self.field_widgets.items():
            f = item["field"]
            if not is_visible(f, rules, codes):
                continue
            raw = item["var"].get().strip()
            if not raw:
                continue
            choices = f.get("choices") or []
            if f["multi"]:
                values[f["label"]] = [x.strip() for x in
                                      raw.replace("，", ",").split(",")
                                      if x.strip()]
            elif choices:
                values[f["label"]] = self._normalize_choice_value(f, raw)
            else:
                values[f["label"]] = raw
        return values

    def _save_config(self, silent=False):
        link = self.link_var.get().strip()
        if self.field_widgets:
            values = self._collect_values()
        else:
            # 表单尚未渲染任何字段控件时，绝不用空字典覆盖已保存的个人报名资料
            existing = self.manager.effective_config(self.active_task)
            values = {k: v for k, v in existing.items() if k != CONFIG_LINK_KEY}
        r = self.manager.write_config(self.active_task, link, values)
        if r["ok"]:
            self.cfg = r["cfg"]
            self.manager.get(self.active_task).cfg["link"] = link
            for item in self.field_widgets.values():
                self._clear_combobox_selection(item["widget"])
            if not silent:
                self._toast("报名信息已保存并备份", "ok")
        elif not silent:
            self._toast("保存失败：%s" % r.get("error"), "err")
        return r["ok"]

    def _reload_config(self):
        self.cfg = self.manager.effective_config(self.active_task)
        self._load_values()
        self._toast("已重新载入报名信息.json")

    def _preview(self):
        r = self.manager.preview_attributes(self.active_task, self.form)
        if not r["ok"]:
            self._toast("预览失败：" + r["error"], "err")
            return
        self._render_preview(r)
        self._show_preview()
        self._toast("已按联动规则生成 %d 项提交数据（未发送）" %
                    len(r["attributes"]), "ok")

    # ==================== 启动 / 停止 ====================
    def _start(self, dry):
        dialog = getattr(self, "update_window", None)
        if dialog is not None and dialog.installing:
            self._toast("请等待更新完成后启动任务", "warn")
            return
        if not self._save_config(True):
            self._toast("配置保存失败，已取消启动", "err")
            return
        dry = bool(dry) or self.dry_var.get()
        if self.form.get("ok"):
            check = self.manager.preview_attributes(self.active_task, self.form)
            if not check["ok"]:
                self._toast("报名信息有误，已取消启动：" + check["error"], "err")
                return
            self._render_preview(check)
        w_cfg = getattr(self, "_watcher_settings", {}) or {}
        payload = {
            "link": self.link_var.get().strip(),
            "quick": self.quick_var.get(), "dry": dry,
            "time_mode": self.time_mode_var.get(),
            "manual_time": self.manual_time_var.get().strip(),
            "lead": self.lead_var.get().strip(),
            "interval": self.interval_var.get().strip(),
            "timeout": self.timeout_var.get().strip(),
            "auto_reply": self.auto_reply_var.get(),
            "modify": self.modify_var.get(),
            "smart_match": bool(w_cfg.get("watcher_smart_match", True)),
            "custom_aliases": str(w_cfg.get("watcher_custom_aliases") or ""),
        }
        self._persist_rush_params()
        r = self.manager.start(self.active_task, payload)
        if r["ok"]:
            self._toast("演练已启动（不会提交）" if dry else "脚本已启动", "ok")
            self.log_view.focus_set()
        else:
            self._toast("启动失败：" + r["error"], "err")
        self._render_task_tabs()
        self._render_state()
        self._update_buttons()

    def _stop(self):
        t = self.manager.get(self.active_task)
        if t and t.running:
            r = self.manager.stop(self.active_task)
            other_running = self.manager.any_running()
            if r["ok"] and other_running:
                self._toast("已停止脚本（其它并行任务仍在运行，点「停止全部」可全停）", "warn")
            else:
                self._toast("已停止脚本" if r["ok"] else r["error"],
                            "warn" if r["ok"] else "err")
        elif self.manager.any_running():
            res = self.manager.stop_all()
            self._toast("已停止脚本（共停止 %d 个后台运行任务）"
                        % res.get("stopped", 0), "warn")
        else:
            self._toast("当前没有运行中的脚本", "err")
        self._render_task_tabs()
        self._render_state()
        self._update_buttons()

    # ==================== 多人档案 ====================
    def _load_profiles(self):
        self.profiles_lib = self.manager.profiles.load()
        self._render_profiles()

    def _render_profiles(self, prefer=None):
        self._profiles_loading = True
        cur = prefer if prefer is not None else self._selected_profile_id()
        profiles = self.profiles_lib["profiles"]
        self.profile_ids = [p["id"] for p in profiles]
        labels = ["%s（%d 项）" % (p["name"], len(p.get("values") or {}))
                  for p in profiles]
        self.profile_sel.configure(values=labels)
        ids = self.profile_ids
        target = cur if cur in ids else (
            self.profiles_lib["active"] if self.profiles_lib["active"] in ids
            else (ids[0] if ids else None))
        if target:
            self.profile_sel.current(ids.index(target))
        else:
            self.profile_sel.set("")
        self._clear_combobox_selection(self.profile_sel)
        self._profiles_loading = False
        n = len(ids)
        for b in self.profile_btns.values():
            try:
                b.configure(state="normal" if n else "disabled")
            except tk.TclError:
                pass
        cur_prof = self.manager.profiles.get(target) if target else None
        self.profile_hint.configure(text=(
            "当前档案：%s · 共 %d 套。选择下拉即自动填入全部字段并写入"
            "「报名信息.json」；手动改动后点「更新」才会同步回档案。" %
            (cur_prof["name"] if cur_prof else "—", n))
            if n else "还没有档案：填好下方信息，输入名称后点「存为新档案」即可。")

    def _selected_profile_id(self):
        idx = self.profile_sel.current()
        return self.profile_ids[idx] if 0 <= idx < len(self.profile_ids) else ""

    def _select_profile(self, pid):
        if pid in self.profile_ids:
            self._profiles_loading = True
            try:
                self.profile_sel.current(self.profile_ids.index(pid))
                self._clear_combobox_selection(self.profile_sel)
            finally:
                self._profiles_loading = False

    def _on_profile_select(self, _event):
        self._clear_combobox_selection(self.profile_sel)
        if not self._profiles_loading:
            self._apply_profile()

    def _apply_profile(self):
        pid = self._selected_profile_id()
        if not pid:
            self._toast("请先选择一套档案", "err")
            return
        t = self.manager.get(self.active_task)
        r = self.manager.profiles.apply(pid, t.config_store,
                                        self.link_var.get().strip())
        if not r["ok"]:
            self._toast("应用失败：" + r["error"], "err")
            return
        self.cfg = r["cfg"]
        self.manager.bind_profile(t.id, pid)
        self.profiles_lib["active"] = r["active"]
        if str(self.cfg.get(CONFIG_LINK_KEY) or ""):
            self.link_var.set(str(self.cfg[CONFIG_LINK_KEY]))
        self._load_values()
        self._render_profiles(pid)
        missing = []
        for api, item in self.field_widgets.items():
            v = self.cfg.get(item["field"]["label"])
            if v in (None, "") or not item["var"].get().strip():
                if v not in (None, ""):
                    missing.append(item["field"]["label"])
        self._toast("已切换到「%s」，%d 项信息已填入并保存%s" %
                    (r["profile"]["name"], len(r["cfg"]) - 1,
                     "；%d 项未匹配当前表单选项：%s" %
                     (len(missing), "、".join(missing)) if missing else ""),
                    "err" if missing else "ok")

    def _add_profile(self):
        values = self._collect_values()
        if not values:
            self._toast("当前没有可保存的报名信息", "err")
            return
        name = self.profile_name_var.get().strip() or \
            str(values.get("姓名") or "") or \
            ("档案 %d" % (len(self.profiles_lib["profiles"]) + 1))
        r = self.manager.profiles.add(name, values)
        self.profile_name_var.set("")
        self._load_profiles()
        self._render_profiles(r.get("active"))
        self._toast("已保存档案「%s」（%d 项）" % (name, len(values)), "ok")

    def _update_profile(self):
        pid = self._selected_profile_id()
        if not pid:
            self._toast("请先选择一套档案", "err")
            return
        values = self._collect_values()
        if not values and not messagebox.askyesno(
                "更新档案", "当前字段全为空，确定要清空这套档案吗？"):
            return
        self.manager.profiles.update(pid, values)
        self._save_config(True)
        self._load_profiles()
        self._render_profiles(pid)
        self._toast("档案「%s」已更新（%d 项）" %
                    (self.manager.profiles.get(pid)["name"], len(values)), "ok")

    def _rename_profile(self):
        pid = self._selected_profile_id()
        prof = self.manager.profiles.get(pid) if pid else None
        if not prof:
            self._toast("请先选择一套档案", "err")
            return
        name = simpledialog.askstring("重命名", "输入新的档案名称",
                                      initialvalue=prof["name"], parent=self)
        if name and name.strip() and name.strip() != prof["name"]:
            self.manager.profiles.rename(pid, name.strip())
            self._load_profiles()
            self._render_profiles(pid)

    def _delete_profile(self):
        pid = self._selected_profile_id()
        prof = self.manager.profiles.get(pid) if pid else None
        if not prof:
            self._toast("请先选择一套档案", "err")
            return
        if not messagebox.askyesno("删除档案",
                                   "确定删除档案「%s」？\n（只从档案库移除，"
                                   "不会改动当前 报名信息.json）" % prof["name"]):
            return
        self.manager.profiles.delete(pid)
        self._load_profiles()
        self._toast("已删除档案「%s」" % prof["name"], "ok")

    def _export_profiles(self):
        path = filedialog.asksaveasfilename(
            title="导出档案库", defaultextension=".json",
            initialfile="profiles-export.json",
            filetypes=[("JSON 文件", "*.json")])
        if not path:
            return
        self.manager.profiles.export(path)
        self._toast("档案已导出（请妥善保管，文件含个人信息）", "warn")

    def _import_profiles(self):
        path = filedialog.askopenfilename(
            title="导入档案文件", filetypes=[("JSON 文件", "*.json")])
        if not path:
            return
        try:
            r = self.manager.profiles.import_file(path, merge=True)
        except Exception as e:
            self._toast("导入失败：%s" % e, "err")
            return
        if not r["ok"]:
            self._toast("导入失败：%s" % r.get("error"), "err")
            return
        self._load_profiles()
        self._toast("档案已导入（合并到现有档案库）", "ok")

    def _import_legacy(self):
        folder = filedialog.askdirectory(title="选择旧版脚本所在文件夹")
        if not folder:
            return
        root = Path(folder)
        count = 0
        try:
            legacy_cfg = root / "报名信息.json"
            if legacy_cfg.exists():
                with open(legacy_cfg, "r", encoding="utf-8") as fp:
                    data = json.load(fp)
                t = self.manager.get(self.active_task)
                t.config_store.replace_from(data)
                self.cfg = t.config_store.read()
                count += 1
            legacy_profiles = root / "个人档案.json"
            if legacy_profiles.exists():
                self.manager.profiles.import_file(legacy_profiles, merge=True)
                count += 1
            multi = root / "多开任务"
            if multi.is_dir():
                for sub in sorted(multi.iterdir()):
                    f = sub / "报名信息.json"
                    if not f.exists():
                        continue
                    with open(f, "r", encoding="utf-8") as fp:
                        data = json.load(fp)
                    values = {k: v for k, v in data.items() if k != CONFIG_LINK_KEY}
                    name = str(values.get("姓名") or sub.name)
                    self.manager.profiles.add(name, values)
                    count += 1
        except Exception as e:
            self._toast("导入失败：%s" % e, "err")
            return
        self._load_profiles()
        self._reload_config()
        self._toast("已从旧版文件夹导入 %d 份数据（仅写入本机数据目录）" % count, "ok")

    # ==================== 日志 / 应答 ====================
    def _clear_logs(self):
        self.manager.clear_logs(self.active_task)
        self.log_view.clear()
        self._toast("已清空当前任务的日志显示")

    def _export_logs(self):
        path = filedialog.asksaveasfilename(
            title="导出运行日志", defaultextension=".txt",
            initialfile="报名脚本运行日志.txt", filetypes=[("文本文件", "*.txt")])
        if not path:
            return
        with open(path, "w", encoding="utf-8") as fp:
            fp.write(self.log_view.text())
        self._toast("日志已导出（可能包含报名信息，请妥善保管）", "warn")

    def _send_entry(self):
        text = self.stdin_var.get().strip()
        self.stdin_var.set("")
        self._send_quick(text)

    def _send_quick(self, value):
        r = self.manager.send_input(self.active_task, str(value))
        if not r["ok"]:
            self._toast(r["error"], "err")

    def _show_question(self, tid, req):
        if self._question_dialog is not None:
            return
        t = self.manager.get(tid)
        provider = t.provider if t else None

        def answer(value):
            if provider:
                provider.answer(req["id"], value)
            try:
                self._question_dialog.grab_release()
                self._question_dialog.destroy()
            except Exception:
                pass
            self._question_dialog = None
            self._question_req = None

        dlg = tk.Toplevel(self)
        dlg.title("需要补充信息 · %s" % t.name)
        dlg.transient(self)
        dlg.geometry("420x190")
        dlg.configure(bg=PALETTE["bg"])
        ttk.Label(dlg, text="字段【%s】%s" %
                  (req["label"], "（必填）" if req.get("required") else ""),
                  style="Title.TLabel").pack(anchor="w", padx=16, pady=(14, 6))
        choices = req.get("choices") or []
        names = [n for _v, n in choices]
        name_to_code = {n: v for v, n in choices}
        var = StringVar()
        if req["kind"] == "single" and names:
            ttk.Label(dlg, text="请选择一个选项：",
                      style="Muted.TLabel").pack(anchor="w", padx=16)
            cb = ttk.Combobox(dlg, textvariable=var, values=names,
                              state="readonly")
            cb.pack(fill=X, padx=16, pady=6)
            default = req.get("default")
            code_to_name = {str(v): n for v, n in choices}
            default_name = code_to_name.get(str(default), str(default or ""))
            idx = names.index(default_name) if default_name in names else 0
            cb.current(idx)
            var.set(names[idx])
            self._clear_combobox_selection(cb)
            cb.bind("<<ComboboxSelected>>",
                    lambda _e, w=cb: self._clear_combobox_selection(w))
        else:
            ttk.Label(dlg, text=("多个值用逗号分隔；可选项：" + " / ".join(names[:12]))
                      if names else "请输入内容：", style="Hint.TLabel",
                      wraplength=380).pack(anchor="w", padx=16)
            e = ttk.Entry(dlg, textvariable=var)
            e.pack(fill=X, padx=16, pady=6)
            default = req.get("default")
            code_to_name = {v: n for v, n in choices}
            if default:
                if isinstance(default, list):
                    var.set("，".join(code_to_name.get(str(x), str(x))
                                     for x in default))
                else:
                    var.set(code_to_name.get(str(default), str(default)))
            e.focus_set()
        bar = ttk.Frame(dlg)
        bar.pack(fill=X, padx=16, pady=12)

        def ok():
            if req["kind"] == "single" and names:
                answer(name_to_code.get(var.get(), ""))
            elif req["kind"] == "multi":
                answer([name_to_code[x.strip()] for x in
                        var.get().replace("，", ",").split(",")
                        if x.strip() in name_to_code])
            else:
                answer(var.get())

        ttk.Button(bar, text="确定", style="Primary.TButton",
                   command=ok).pack(side=RIGHT, padx=4)
        ttk.Button(bar, text="沿用原值",
                   command=lambda: answer(req.get("default"))).pack(side=RIGHT)
        dlg.protocol("WM_DELETE_WINDOW",
                     lambda: answer(req.get("default")))
        dlg.grab_set()
        self._question_dialog = dlg
        self._question_req = req
        self._toast("「%s」有缺项等待补充，请在弹窗中填写" % t.name, "warn")

    # ==================== 杂项 ====================
    def _apply_theme(self, persist=True):
        old_palette = dict(PALETTE)
        self._resolved_theme = apply_theme(self, self.theme_mode,
                                           self.system_mode)
        refresh_tree(self, old_palette, PALETTE)
        if hasattr(self, "log_view"):
            self.log_view.retheme()
            self._render_state()
        for window_name in ("preview_window", "settings_window",
                            "update_window", "watcher_window",
                            "onebot_window", "quick_fill_window"):
            window = getattr(self, window_name, None)
            try:
                if window is not None and window.winfo_exists():
                    refresh_tree(window, old_palette, PALETTE)
                    retheme = getattr(window, "retheme", None)
                    if retheme:
                        retheme()
            except tk.TclError:
                pass
        self._sync_header_theme_widgets()
        if persist:
            settings = self.manager.settings.load()
            settings["theme_mode"] = self.theme_mode
            self.manager.settings.save(settings)

    def _on_theme_changed(self):
        self.theme_mode = normalize_mode(self.theme_mode_var.get())
        if self.theme_mode == "system":
            self.system_mode = detect_system_mode()
        self._apply_theme()
        self._sync_header_theme_widgets()
        self._toast("界面主题已切换为%s" % {
            "dark": "黑色", "light": "白色", "system": "跟随系统"
        }[self.theme_mode])

    def _set_header_theme(self, mode):
        self.theme_mode_var.set(mode)
        self._on_theme_changed()

    def _sync_header_theme_widgets(self):
        for value, button in getattr(self, "header_theme_widgets", {}).items():
            button.configure(style=("SegmentActive.TButton" if value == self.theme_mode
                                     else "Segment.TButton"))

    def _on_mask_changed(self):
        s = self.manager.settings.load()
        s["mask_logs"] = self.mask_var.get()
        self.manager.settings.save(s)
        self._sync_dock_status()
        self._replay_logs()
        self._toast("日志脱敏显示已" + ("开启" if self.mask_var.get() else "关闭") +
                    "（仅影响显示，不影响提交数据）")

    def _open_data_dir(self):
        path = str(data_paths.data_dir())
        try:
            if sys.platform == "win32":
                os.startfile(path)  # noqa: S606
            elif sys.platform == "darwin":
                subprocess.Popen(["open", path])
            else:
                subprocess.Popen(["xdg-open", path])
        except Exception as e:
            self._toast("无法打开目录：%s" % e, "err")

    def _show_guide(self):
        messagebox.showinfo("使用说明", (
            "1) 在左侧「运行配置」粘贴本次表单链接并点「读取表单」；\n"
            "2) 在左侧「报名信息」填写或切换档案，点「保存信息」；\n"
            "3) 确认开放时间来源与冲刺参数，先用「演练自检」验证；\n"
            "4) 点「启动脚本」，在右侧「实时终端」观察等待、冲刺与结果；\n"
            "5) 多人报名用顶部「+ 新建任务」，每个任务独立配置与时间，最多 8 个；\n"
            "6) 开启顶栏或底部「⚡ 极速监听」后，在 QQ 群点一下复制链接即可自动预读并并行开抢。"))

    # -------------------- 冲刺调速与剪贴板极速监听 --------------------
    def _on_rush_vars_changed(self, *_args):
        try:
            self._rush_snapshot = {
                "lead": self.lead_var.get().strip() or "-6",
                "interval": self.interval_var.get().strip() or "0.05",
                "timeout": self.timeout_var.get().strip() or "40",
            }
        except tk.TclError:
            pass

    def _persist_rush_params(self):
        self._on_rush_vars_changed()
        snap = dict(self._rush_snapshot)
        data = self.manager.settings.load()
        changed = (
            data.get("watcher_lead") != snap["lead"]
            or data.get("watcher_interval") != snap["interval"]
            or data.get("watcher_timeout") != snap["timeout"]
        )
        if changed:
            data["watcher_lead"] = snap["lead"]
            data["watcher_interval"] = snap["interval"]
            data["watcher_timeout"] = snap["timeout"]
            self.manager.settings.save(data)
            self._watcher_settings = dict(data)
        # 同步到当前及尚未在运行的空闲任务默认参数
        for item in self.manager.list():
            t_obj = self.manager.get(item["id"])
            if t_obj and not t_obj.running:
                t_obj.cfg["lead"] = snap["lead"]
                t_obj.cfg["interval"] = snap["interval"]
                t_obj.cfg["timeout"] = snap["timeout"]
            ui_cached = self.task_ui.get(item["id"])
            if ui_cached is not None and item["id"] == self.active_task:
                ui_cached["lead"] = snap["lead"]
                ui_cached["interval"] = snap["interval"]
                ui_cached["timeout"] = snap["timeout"]
        self._refresh_task_payloads_snapshot()

    def _set_rush_interval(self, value):
        self.interval_var.set(str(value))
        self._persist_rush_params()
        self._toast("冲刺提交间隔已设为 %ss" % value, "ok")

    def _refresh_task_payloads_snapshot(self):
        snap = dict(getattr(self, "_rush_snapshot", {}) or {})
        out = {}
        for item in self.manager.list():
            tid = item["id"]
            ui_saved = self.task_ui.get(tid)
            if ui_saved:
                out[tid] = {
                    "quick": bool(ui_saved.get("quick")),
                    "time_mode": str(ui_saved.get("time_mode", "1")),
                    "manual_time": str(ui_saved.get("manual_time", "")),
                    "lead": str(ui_saved.get("lead") or snap.get("lead", "-6")),
                    "interval": str(ui_saved.get("interval") or snap.get("interval", "0.05")),
                    "timeout": str(ui_saved.get("timeout") or snap.get("timeout", "40")),
                    "auto_reply": True,
                }
            else:
                t = self.manager.get(tid)
                cfg = dict(t.cfg) if t else {}
                cfg.setdefault("lead", snap.get("lead", "-6"))
                cfg.setdefault("interval", snap.get("interval", "0.05"))
                cfg.setdefault("timeout", snap.get("timeout", "40"))
                out[tid] = cfg
        self._task_payloads_snapshot = out
        return out

    def _sync_prewarm_pool(self):
        if self._watcher_enabled or self._onebot_enabled:
            self.watcher_coordinator.start_prewarm()
        else:
            self.watcher_coordinator.stop_prewarm()

    def _sync_watcher_indicators(self):
        onebot_on = bool(self.__dict__.get("_onebot_enabled", False))
        watch_on = bool(self.__dict__.get("_watcher_enabled", False)) and not onebot_on
        btn = getattr(self, "watcher_toggle_btn", None)
        if btn is not None:
            try:
                if onebot_on:
                    btn.configure(
                        text="⚡ 极速监听：已禁用",
                        style="Sm.TButton",
                        state="disabled",
                    )
                elif watch_on:
                    btn.configure(
                        text="⚡ 极速监听中",
                        style="SmPrimary.TButton",
                        state="normal",
                    )
                else:
                    btn.configure(
                        text="⚡ 极速监听：关",
                        style="Sm.TButton",
                        state="normal",
                    )
            except tk.TclError:
                pass
        ob_btn = getattr(self, "onebot_toggle_btn", None)
        if ob_btn is not None:
            try:
                if onebot_on:
                    ob_btn.configure(text="🤖 OneBot监听中", style="SmPrimary.TButton")
                else:
                    ob_btn.configure(text="🤖 OneBot：关", style="Sm.TButton")
            except tk.TclError:
                pass
        t_menu = self.__dict__.get("_task_menu")
        t_idx = self.__dict__.get("_task_menu_watcher_idx")
        if t_menu is not None and t_idx is not None:
            try:
                t_menu.entryconfigure(
                    t_idx, state="disabled" if onebot_on else "normal")
            except tk.TclError:
                pass
        w_win = getattr(self, "watcher_window", None)
        if w_win is not None:
            try:
                if w_win.winfo_exists():
                    w_win.sync_mutex_state(onebot_on)
            except tk.TclError:
                pass
        self._sync_dock_status()

    def _read_clipboard_safe(self):
        try:
            return str(self.clipboard_get())
        except tk.TclError:
            return None

    def _start_native_watcher(self):
        if self._onebot_enabled:
            self._watcher_enabled = False
            self.native_clipboard.pause()
            self._sync_prewarm_pool()
            self._sync_watcher_indicators()
            return
        self._refresh_task_payloads_snapshot()
        seq, text = self.native_clipboard.start()
        if text is None:
            text = self._read_clipboard_safe() or ""
        self.clipboard_tracker.seed(text, seq=seq)
        self._sync_prewarm_pool()

    def _pause_native_watcher(self):
        self.native_clipboard.pause()
        self._sync_prewarm_pool()

    def _on_native_clipboard_change(self, raw_text, seq):
        """在原生后台监听线程中直接响应（零 GUI 线程依赖，窗口最小化久置仍毫秒级开抢）。"""
        if self._onebot_enabled or not getattr(self, "_watcher_enabled", False):
            return
        w_cfg = dict(getattr(self, "_watcher_settings", {}) or {})
        events = self.clipboard_tracker.poll_event(
            raw_text,
            seq=seq,
            include_keywords=w_cfg.get("watcher_include_keywords", ""),
            exclude_keywords=w_cfg.get("watcher_exclude_keywords", ""),
            active_tokens=self.watcher_coordinator.active_tokens(),
        )
        for ev in events:
            if not ev.get("accepted"):
                reason = ev.get("reason", "")
                self.manager.log(
                    self.active_task, "info",
                    "[极速监听] 忽略剪贴板链接 %s：%s"
                    % (ev.get("form_url", ""), reason))
                self.event_queue.put(("watcher_ignored", self.active_task, reason))
                continue
            self._dispatch_from_any_thread(
                ev["base_url"], ev["token"], ev["form_url"],
                notify_ui=True, source_label="极速监听")

    def _dispatch_from_any_thread(self, base_url, token, form_url,
                                  notify_ui=True, source_label="极速监听"):
        w_cfg = dict(getattr(self, "_watcher_settings", {}) or {})
        rush_snap = dict(getattr(self, "_rush_snapshot", {}) or {})
        options = {
            "action": w_cfg.get("watcher_action", "auto_start"),
            "target": w_cfg.get("watcher_target", "all_idle"),
            "active_task": self.active_task,
            "smart_match": bool(w_cfg.get("watcher_smart_match", True)),
            "custom_aliases": str(w_cfg.get("watcher_custom_aliases") or ""),
            "open_browser_on_captcha": bool(
                w_cfg.get("watcher_open_browser_on_captcha", True)),
            "lead": rush_snap.get("lead") or w_cfg.get("watcher_lead", "-6"),
            "interval": rush_snap.get("interval") or w_cfg.get("watcher_interval", "0.05"),
            "timeout": rush_snap.get("timeout") or w_cfg.get("watcher_timeout", "40"),
            "source_label": source_label,
        }
        payloads = dict(getattr(self, "_task_payloads_snapshot", {}) or {})
        if notify_ui:
            self.event_queue.put((
                "watcher_triggered",
                self.active_task,
                {"url": form_url, "source": source_label},
            ))
        self.watcher_coordinator.dispatch_async(
            base_url, token, form_url,
            options=options, task_payloads=payloads,
        )

    def _toggle_watcher(self):
        if self._onebot_enabled:
            self._watcher_enabled = False
            self._sync_watcher_indicators()
            self._toast("已开启 OneBot v11 协议监听，剪贴板极速监听已互斥禁用；请先关闭 OneBot", "warn")
            return
        data = self.manager.settings.load()
        new_state = not bool(self._watcher_enabled)
        data["watcher_enabled"] = new_state
        self.manager.settings.save(data)
        self._on_watcher_settings_changed(data, announce=True)

    def _on_watcher_settings_changed(self, data, announce=False):
        was_enabled = bool(self._watcher_enabled)
        data = dict(data or {})
        if bool(data.get("onebot_enabled", False)) or self._onebot_enabled:
            if data.get("watcher_enabled"):
                data["watcher_enabled"] = False
                self.manager.settings.save(data)
                if announce:
                    self._toast("OneBot v11 监听开启中，剪贴板极速监听不可同时启用", "warn")
            data["watcher_enabled"] = False
        self._watcher_settings = dict(data)
        self._watcher_enabled = bool(self._watcher_settings.get("watcher_enabled", False))
        if self._watcher_settings.get("watcher_interval"):
            cur_iv = self.interval_var.get().strip()
            if cur_iv != str(self._watcher_settings["watcher_interval"]):
                self.interval_var.set(str(self._watcher_settings["watcher_interval"]))
        self._persist_rush_params()
        if self._watcher_enabled and not was_enabled:
            self._start_native_watcher()
        elif not self._watcher_enabled and was_enabled:
            self._pause_native_watcher()
        self._sync_watcher_indicators()
        win = getattr(self, "watcher_window", None)
        if win is not None:
            try:
                if win.winfo_exists():
                    win.load_from_settings()
                    win.sync_run_buttons()
            except tk.TclError:
                pass
        if announce and not self._onebot_enabled:
            if self._watcher_enabled:
                self._toast("⚡ 已开启后台极速监听（TLS 热连接已就绪，在 QQ 群点复制秒级开抢）", "ok")
            else:
                self._toast("剪贴板极速监听已关闭", "warn")

    # -------------------- 方案一：OneBot v11 控制插件（NapCatQQ / LLOneBot） --------------------
    def _start_onebot_plugin(self, announce=True):
        self._watcher_enabled = False
        self.native_clipboard.pause()
        self._refresh_task_payloads_snapshot()
        cfg = OneBotConfig.from_settings(self._watcher_settings)
        res = self.onebot_plugin.start(cfg)
        if not res.get("ok"):
            self._onebot_enabled = False
            data = self.manager.settings.load()
            data["onebot_enabled"] = False
            self.manager.settings.save(data)
            self._watcher_settings = dict(data)
            self._sync_prewarm_pool()
            self._sync_watcher_indicators()
            self._toast("OneBot v11 启动失败：%s" % res.get("error", "未知错误"), "err")
            return False
        self._sync_prewarm_pool()
        self._sync_watcher_indicators()
        if announce:
            self._toast(
                "🤖 OneBot v11 已启动（%s），剪贴板极速监听已自动关闭并禁用"
                % res.get("http_endpoint", ""),
                "ok",
            )
        return True

    def _stop_onebot_plugin(self):
        self.onebot_plugin.stop()
        self._sync_prewarm_pool()
        self._sync_watcher_indicators()

    def _toggle_onebot(self):
        data = self.manager.settings.load()
        new_state = not bool(self._onebot_enabled)
        data["onebot_enabled"] = new_state
        if new_state:
            data["watcher_enabled"] = False
        self.manager.settings.save(data)
        self._on_onebot_settings_changed(data, announce=True)

    def _on_onebot_settings_changed(self, data, announce=True):
        was_onebot = bool(self._onebot_enabled)
        was_watcher = bool(self._watcher_enabled)
        data = dict(data or {})
        want_onebot = bool(data.get("onebot_enabled", False))
        if want_onebot and data.get("watcher_enabled"):
            data["watcher_enabled"] = False
            self.manager.settings.save(data)
        self._watcher_settings = dict(data)
        if data.get("watcher_interval"):
            cur_iv = self.interval_var.get().strip()
            if cur_iv != str(data["watcher_interval"]):
                self.interval_var.set(str(data["watcher_interval"]))
        self._persist_rush_params()

        if want_onebot:
            if was_watcher:
                self._watcher_enabled = False
                self.native_clipboard.pause()
            self._onebot_enabled = True
            if not was_onebot or not self.onebot_plugin.is_running:
                self._start_onebot_plugin(announce=announce)
            else:
                res = self.onebot_plugin.reconfigure(OneBotConfig.from_settings(data))
                if not res.get("ok"):
                    self._toast("OneBot 重载失败：%s" % res.get("error", ""), "err")
                elif announce:
                    self._toast("🤖 OneBot v11 配置与冲刺参数已更新（剪贴板监听保持禁用）", "ok")
        else:
            self._onebot_enabled = False
            if was_onebot or self.onebot_plugin.is_running:
                self._stop_onebot_plugin()
                if announce:
                    self._toast("OneBot v11 协议监听已关闭，剪贴板极速监听按钮已恢复可用", "warn")

        w_win = getattr(self, "watcher_window", None)
        if w_win is not None:
            try:
                if w_win.winfo_exists():
                    w_win.load_from_settings()
                    w_win.sync_mutex_state(self._onebot_enabled)
                    w_win.sync_run_buttons()
            except tk.TclError:
                pass
        self._sync_watcher_indicators()
        ob_win = getattr(self, "onebot_window", None)
        if ob_win is not None:
            try:
                if ob_win.winfo_exists():
                    ob_win.load_from_settings()
                    ob_win.refresh_status(
                        self.onebot_plugin.status_snapshot(),
                        self.onebot_plugin.recent_events(),
                    )
                    ob_win.sync_run_buttons()
            except tk.TclError:
                pass

    def _on_onebot_link_captured(self, record):
        if not self.__dict__.get("_onebot_enabled", False):
            return
        src = record.get("source_desc") or "OneBot v11"
        self.manager.log(
            self.active_task,
            "rush",
            "🤖 [OneBot v11] 收到来自「%s」的表单链接：%s"
            % (src, record.get("form_url", "")),
        )
        self._dispatch_from_any_thread(
            record["base_url"],
            record["token"],
            record["form_url"],
            notify_ui=True,
            source_label="OneBot v11",
        )

    def _on_onebot_event_ignored(self, record):
        self.manager.log(
            self.active_task,
            "info",
            "[OneBot v11] 忽略事件（%s）%s：%s"
            % (record.get("source_desc", "-"),
               record.get("form_url", ""),
               record.get("reason", "")),
        )
        self.event_queue.put(("onebot_status", self.active_task, None))

    def _on_onebot_status_change(self, snapshot):
        self.event_queue.put(("onebot_status", self.active_task, snapshot))

    def _on_onebot_clear_dedup(self):
        self.onebot_plugin.clear_dedup()
        ob_win = getattr(self, "onebot_window", None)
        if ob_win is not None and ob_win.winfo_exists():
            ob_win.refresh_status(
                self.onebot_plugin.status_snapshot(),
                self.onebot_plugin.recent_events(),
            )
        self._toast("已清空 OneBot 防重缓存", "ok")

    def _on_onebot_test_event(self, form_url):
        res = self.onebot_plugin.inject_test_event(
            form_url=form_url,
            via_http=self.onebot_plugin.is_running,
        )
        ob_win = getattr(self, "onebot_window", None)
        if ob_win is not None and ob_win.winfo_exists():
            ob_win.refresh_status(
                self.onebot_plugin.status_snapshot(),
                self.onebot_plugin.recent_events(),
            )
        return res

    def _show_onebot(self):
        try:
            from .onebot_dialog import OneBotDialog
            win = getattr(self, "onebot_window", None)
            if win is not None and win.winfo_exists():
                win.refresh_status(
                    self.onebot_plugin.status_snapshot(),
                    self.onebot_plugin.recent_events(),
                )
                win.show()
            else:
                self.onebot_window = OneBotDialog(
                    self,
                    on_change=self._on_onebot_settings_changed,
                    on_clear_dedup=self._on_onebot_clear_dedup,
                    on_test_event=self._on_onebot_test_event,
                )
                self.onebot_window.refresh_status(
                    self.onebot_plugin.status_snapshot(),
                    self.onebot_plugin.recent_events(),
                )
        except Exception as e:
            self._toast("无法打开 OneBot 控制插件：%s" % e, "err")

    def _show_watcher(self):
        try:
            from .watcher_dialog import WatcherDialog
            win = getattr(self, "watcher_window", None)
            if win is not None and win.winfo_exists():
                win.refresh_history(
                    self.watcher_coordinator.list_history(),
                    self.clipboard_tracker.seen_count,
                )
                win.show()
            else:
                self.watcher_window = WatcherDialog(
                    self,
                    on_change=self._on_watcher_settings_changed,
                    on_replay=self._on_watcher_replay,
                    on_clear_dedup=self._on_watcher_clear_dedup,
                )
                self.watcher_window.refresh_history(
                    self.watcher_coordinator.list_history(),
                    self.clipboard_tracker.seen_count,
                )
        except Exception as e:
            self._toast("无法打开监听设置：%s" % e, "err")

    def _on_watcher_clear_dedup(self):
        seq, cur = self.native_clipboard.current_snapshot()
        if cur is None:
            cur = self._read_clipboard_safe() or ""
        self.clipboard_tracker.clear_seen(current_text=cur)
        self.clipboard_tracker._last_seq = seq
        win = getattr(self, "watcher_window", None)
        if win is not None and win.winfo_exists():
            win.refresh_history(
                self.watcher_coordinator.list_history(),
                self.clipboard_tracker.seen_count,
            )
        self._toast("已清空防重缓存，再次复制任意链接即刻触发", "ok")

    def _on_watcher_replay(self, item):
        base_url = str(item.get("base_url") or "")
        token = str(item.get("token") or "")
        form_url = str(item.get("form_url") or "")
        if not (base_url and token and form_url):
            self._toast("该记录缺少有效链接，无法重新触发", "err")
            return
        self._trigger_captured_link(base_url, token, form_url)

    def _poll_clipboard(self):
        raw = self._read_clipboard_safe()
        if raw is None:
            return
        w_cfg = getattr(self, "_watcher_settings", {}) or {}
        events = self.clipboard_tracker.poll_event(
            raw,
            seq=None,
            include_keywords=w_cfg.get("watcher_include_keywords", ""),
            exclude_keywords=w_cfg.get("watcher_exclude_keywords", ""),
            active_tokens=self.watcher_coordinator.active_tokens(),
        )
        for ev in events:
            if not ev.get("accepted"):
                self.manager.log(
                    self.active_task, "info",
                    "[极速监听] 忽略剪贴板链接 %s：%s"
                    % (ev.get("form_url", ""), ev.get("reason", "")))
                continue
            self._trigger_captured_link(
                ev["base_url"], ev["token"], ev["form_url"])

    def _collect_all_task_payloads(self):
        self._save_ui()
        return dict(self._task_payloads_snapshot)

    def _trigger_captured_link(self, base_url, token, form_url):
        self._collect_all_task_payloads()
        self._toast("⚡ 秒级捕获群链接，正在预读并联动分发：%s" % form_url)
        self._dispatch_from_any_thread(
            base_url, token, form_url, notify_ui=False)

    def _handle_watcher_result(self, result):
        # 同步各被更新任务的 UI 缓存及当前任务视图
        target_tasks = set(result.get("target_tasks") or [])
        form_url = str(result.get("form_url") or "")
        for tid in target_tasks:
            t_obj = self.manager.get(tid)
            if not t_obj:
                continue
            cached = self.task_ui.get(tid)
            if cached is not None:
                cached["link"] = form_url
                if t_obj.form.get("ok"):
                    cached["form"] = dict(t_obj.form)
                cached["cfg"] = self.manager.effective_config(tid)
        if self.active_task in target_tasks:
            t_cur = self.manager.get(self.active_task)
            if t_cur:
                self.link_var.set(form_url or self.link_var.get())
                if t_cur.form.get("ok"):
                    self.form = dict(t_cur.form)
                self.cfg = self.manager.effective_config(t_cur.id)
                self._render_form_info()
                self._render_fields()
        self._render_task_tabs()
        self._render_state()

        win = getattr(self, "watcher_window", None)
        if win is not None:
            try:
                if win.winfo_exists():
                    win.refresh_history(
                        self.watcher_coordinator.list_history(),
                        self.clipboard_tracker.seen_count,
                    )
            except tk.TclError:
                pass

        stage = result.get("stage", "")
        if stage == "captcha":
            self._toast("该表单启用了验证码，纯接口不可用！" + (
                "已自动打开浏览器填写" if result.get("open_browser") else ""), "err")
            if result.get("open_browser") and form_url:
                try:
                    webbrowser.open(form_url)
                except Exception:
                    pass
            return

        if stage in ("no_idle_task", "fetch_failed"):
            self._toast("极速监听未启动：%s" % result.get("error", ""), "warn")
            return

        if stage == "filled_only":
            from .watcher_dialog import bring_window_to_front
            bring_window_to_front(self)
            self._toast(
                "⚡ 已自动填入并预读表单「%s」（%d 个任务）"
                % (result.get("form_name", ""), len(target_tasks)), "ok")
            return

        if stage == "dispatched":
            started = result.get("started_tasks") or []
            pending = result.get("pending_tasks") or []
            unsupported = result.get("unsupported_tasks") or []
            if pending:
                self._open_quick_fill_dialog(result)
            elif started:
                mode_txt = "演练" if result.get("dry") else "并行开抢"
                self._toast(
                    "🚀 极速监听已%s（%d 个任务，预读 %.0fms）"
                    % (mode_txt, len(started), result.get("fetch_ms") or 0),
                    "ok")
            elif unsupported:
                self._toast("表单含暂不支持自动填写的复杂字段，请用浏览器打开", "err")

    def _open_quick_fill_dialog(self, result):
        from .watcher_dialog import QuickFillDialog
        prev = getattr(self, "quick_fill_window", None)
        if prev is not None:
            try:
                if prev.winfo_exists():
                    prev.destroy()
            except tk.TclError:
                pass
        sync_def = bool((getattr(self, "_watcher_settings", {}) or {})
                        .get("watcher_sync_profile", True))
        self.quick_fill_window = QuickFillDialog(
            self,
            result,
            sync_profile_default=sync_def,
            on_submit=self._on_quick_fill_submit,
        )

    def _on_quick_fill_submit(self, capture_result, per_task_values,
                              sync_profile):
        rush_snap = dict(getattr(self, "_rush_snapshot", {}) or {})
        res = self.watcher_coordinator.complete_pending_tasks(
            capture_result,
            per_task_values,
            sync_profile=sync_profile,
            rush_overrides=rush_snap,
        )
        if not res.get("ok"):
            return res
        # 刷新当前任务的报名字段回显与档案列表
        t_cur = self.manager.get(self.active_task)
        if t_cur:
            self.cfg = self.manager.effective_config(t_cur.id)
            self._load_profiles()
            self._load_values()
        self._render_task_tabs()
        self._render_state()
        self._toast(
            "🚀 补填完成，已立即启动 %d 个任务开抢！"
            % len(res.get("started_tasks") or []), "ok")
        return res

    def _show_privacy(self):
        messagebox.showinfo("隐私与数据安全", (
            "· 仓库与发布包不含任何真实个人信息、活动链接或日志文件；\n"
            "· 所有档案、报名信息、日志导出均只写入本机用户数据目录；\n"
            "· 可通过「文件 → 导出档案」自行备份，导入导出由用户显式触发；\n"
            "· 可在「帮助 → 设置与关于」勾选「日志脱敏显示」隐藏手机号与长数字；\n"
            "· 详情见 docs/PRIVACY.md。"))

    # -------------------- 应用内检查更新 --------------------
    def _open_available_update(self):
        self._show_update(self._available_update)

    def _show_update(self, result=None):
        """从帮助菜单或顶部更新按钮打开更新面板。"""
        try:
            from .update_dialog import UpdateDialog
            self._manual_update_check = True
            win = getattr(self, "update_window", None)
            if win is not None and win.winfo_exists():
                win.show(result)
            else:
                self.update_window = UpdateDialog(self, result)
        except Exception as e:
            self._toast("无法打开更新窗口：%s" % e, "err")

    def _on_update_check_changed(self):
        s = self.manager.settings.load()
        s["check_update_on_startup"] = self.update_var.get()
        self.manager.settings.save(s)
        self._toast("启动时自动检查更新已" +
                    ("开启" if self.update_var.get() else "关闭"))

    def _auto_check_update(self):
        """后台检查更新，由主线程消费结果。"""
        self._startup_update_after = None
        events = self.event_queue

        def work():
            try:
                from ..update import service
                events.put(("startup_update", None, service.check_for_update()))
            except Exception:
                pass
        threading.Thread(target=work, daemon=True).start()

    def _show_update_banner(self, result):
        self._available_update = result if result and result.can_update else None
        if self._available_update:
            self.update_banner.pack(side=LEFT, padx=(8, 0))
        else:
            self.update_banner.pack_forget()

    def _report_update_result(self):
        log = os.environ.pop("JSJ_UPDATE_RESULT_LOG", "")
        failure = os.environ.pop("JSJ_UPDATE_FAILURE_LOG", "")
        if failure:
            self._update_result_after = self.after_idle(
                messagebox.showerror, "更新失败", "已重新启动原版本。安装日志：\n" + failure)
            return
        if log:
            self._confirm_update_result(Path(log), time.monotonic() + 10)
            return
        try:
            marker = Path(data_paths.data_dir()) / "updates" / "last_updated.json"
            if marker.is_file():
                payload = json.loads(marker.read_text(encoding="utf-8"))
                marker.unlink(missing_ok=True)
                if time.time() - float(payload.get("ts") or 0) < 120:
                    self._update_result_after = self.after(
                        250, self._toast,
                        "更新成功，已原位覆盖并启动 v%s" % __version__, "ok")
        except Exception:
            pass

    def _confirm_update_result(self, log, deadline):
        self._update_result_after = None
        try:
            entries = log.read_text(encoding="utf-8-sig")
        except OSError:
            entries = ""
        if " Installed. Backup:" in entries:
            self._toast("更新成功，已启动 v%s" % __version__, "ok")
        elif time.monotonic() < deadline:
            self._update_result_after = self.after(250, self._confirm_update_result, log, deadline)

    def _about(self):
        messagebox.showinfo("关于", "%s · 桌面版 v%s\n\n%s" %
                            (__app_name__, __version__, self.env_text))

    def _on_autostart_changed(self):
        want = bool(self.autostart_var.get())
        res = data_autostart.set_autostart(want)
        if not res.get("ok"):
            self.autostart_var.set(not want)
            self._toast("开机自启设置失败：%s" % (res.get("error") or "权限不足"), "err")
            return
        self._launch_at_startup = want
        s = self.manager.settings.load()
        s["launch_at_startup"] = want
        self.manager.settings.save(s)
        self._toast(
            "已开启开机自启（%s）" % (res.get("location") or "系统启动项")
            if want else "已取消开机自启",
            "ok" if want else "warn",
        )

    def _on_minimize_close_changed(self):
        want = bool(self.minimize_close_var.get())
        self._minimize_on_close = want
        s = self.manager.settings.load()
        s["minimize_on_close"] = want
        self.manager.settings.save(s)
        self._toast(
            "关闭窗口时将最小化到任务栏 / 程序坞（从「文件 → 退出」可彻底关闭）"
            if want else "已恢复点击窗口关闭按钮时直接退出程序",
            "ok",
        )

    def _on_window_close(self):
        dialog = self.__dict__.get("update_window")
        if dialog is not None and getattr(dialog, "installing", False):
            dialog.lift()
            return
        if self.__dict__.get("_minimize_on_close", False):
            try:
                self._save_ui()
            except Exception:
                pass
            try:
                self.iconify()
            except tk.TclError:
                pass
            return
        self.close()

    def close(self):
        dialog = getattr(self, "update_window", None)
        if dialog is not None and dialog.installing:
            dialog.lift()
            return
        try:
            self.manager.stop_all()
            self._save_ui()
        except Exception:
            pass
        self.destroy()

    def destroy(self):
        self._closed = True
        ob = self.__dict__.get("onebot_plugin")
        if ob is not None:
            try:
                ob.stop()
            except Exception:
                pass
        nc = self.__dict__.get("native_clipboard")
        if nc is not None:
            try:
                nc.stop()
            except Exception:
                pass
        wc = self.__dict__.get("watcher_coordinator")
        if wc is not None:
            try:
                wc.stop_prewarm()
            except Exception:
                pass
        for timer in (self._window_transition_after, self._poll_after,
                      self._toast_after, self._update_result_after,
                      self._startup_update_after):
            if timer is not None:
                self.after_cancel(timer)
        images = self.__dict__.get("_surface_images")
        if isinstance(images, dict):
            images.clear()
        for img_attr in ("_brand_icon", "_window_icon"):
            if img_attr in self.__dict__:
                self.__dict__[img_attr] = None
        for attr in ("field_widgets", "field_rows", "_task_buttons_map",
                     "cards", "header_theme_widgets", "_left_wrap_labels"):
            box = self.__dict__.get(attr)
            if isinstance(box, (dict, list)):
                box.clear()
        super().destroy()
