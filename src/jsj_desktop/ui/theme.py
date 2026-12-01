# -*- coding: utf-8 -*-
"""跨平台 Chrono Carbon（黑曜时计）主题令牌与 tkinter/ttk 样式。

严格对齐 Chrono Carbon 设计规范（Porsche Design 精密时计 × Linear Pro 工程台）：
  * 深色 Chrono Dark（#090B0E 碳黑曜石 + #F59E0B/#FBBF24 单一钨金琥珀主信号色）；
  * 浅色 Titanium Light（#EAEDF2 钛银灰 + #9A5800/#F59E0B 琥珀主信号色 + 深墨日志视窗）；
  * 黑 / 白 / 跟随系统三态实时切换，全量对比度满足 WCAG AA (>= 4.5:1)；
  * 全局禁用关闭状态 TCombobox 的滚轮改值行为，防止页面滚动经过下拉框时误切选项。
"""
import base64
import math
import struct
import subprocess
import sys
import tkinter as tk
import zlib
from tkinter import font as tkfont
from tkinter import ttk


THEME_MODES = ("dark", "light", "system")

_DARK_PALETTE = {
    "bg": "#090b0e",
    "ambient": "#0e1116",
    "surface": "#12161d",
    "surface2": "#181d26",
    "border": "#232a38",
    "border_hover": "#4a5873",
    "control_border": "#343f54",
    "text": "#f3f5f8",
    "muted": "#a6b0c2",
    "dim": "#94a0b4",
    "teal": "#2dd4bf",
    "teal_text": "#fbbf24",
    "action": "#f59e0b",
    "on_action": "#0b0d11",
    "selected": "#2b2110",
    "blue": "#60a5fa",
    "green": "#34d399",
    "amber": "#fbbf24",
    "red": "#ff6b72",
    "purple": "#e879f9",
    "pink": "#f472b6",
    "log_bg": "#07090c",
    "log_text": "#dce3ee",
    "log_ts": "#8f9bb0",
    "glass": "#12161d",
    "glass_hover": "#1a202b",
    "glass_highlight": "#fcd34d",
    "specular": "#f59e0b",
    "highlight": "#222938",
    "shadow": "#040507",
    "input": "#0b0d12",
    "notice": "#141c27",
    "warnbox": "#261c0c",
    "dock_bg": "#0e1116",
    "dock_border": "#2c3547",
    "scrollbar": "#2d374a",
    "scrollbar_active": "#f59e0b",
}

_LIGHT_PALETTE = {
    "bg": "#eaedf2",
    "ambient": "#e2e6ed",
    "surface": "#f4f6f9",
    "surface2": "#e6eaf0",
    "border": "#cfd6e2",
    "border_hover": "#8e9cb2",
    "control_border": "#adb8ca",
    "text": "#11151c",
    "muted": "#434d5e",
    "dim": "#525e71",
    "teal": "#2dd4bf",
    "teal_text": "#9a5800",
    "action": "#f59e0b",
    "on_action": "#0b0d11",
    "selected": "#fef3c7",
    "blue": "#1d4ed8",
    "green": "#059669",
    "amber": "#92400e",
    "red": "#dc2626",
    "purple": "#7e22ce",
    "pink": "#be185d",
    "log_bg": "#0b0e14",
    "log_text": "#e2e8f0",
    "log_ts": "#94a3b8",
    "glass": "#f8f9fb",
    "glass_hover": "#ffffff",
    "glass_highlight": "#ffffff",
    "specular": "#d97706",
    "highlight": "#dde3ec",
    "shadow": "#c3ccd9",
    "input": "#ffffff",
    "notice": "#e8eef7",
    "warnbox": "#fef3c7",
    "dock_bg": "#e2e6ed",
    "dock_border": "#bcc6d6",
    "scrollbar": "#9aa7bc",
    "scrollbar_active": "#d97706",
}

_PALETTES = {"dark": _DARK_PALETTE, "light": _LIGHT_PALETTE}
for _palette in _PALETTES.values():
    _palette.update(aurora_cyan="#f59e0b", aurora_purple="#fbbf24",
                    aurora_emerald="#34d399")
PALETTE = dict(_DARK_PALETTE)

LEVEL_COLORS = {
    "ok": "#34d399",
    "error": "#ff7a7a",
    "warn": "#fbbf24",
    "rush": "#fbbf24",
    "wait": "#9db0c9",
    "reply": "#e879f9",
    "prompt": "#fde68a",
    "info": PALETTE["log_text"],
}


def normalize_mode(value):
    value = str(value or "").strip().lower()
    return value if value in THEME_MODES else "system"


def resolve_mode(mode, system_mode="light"):
    mode = normalize_mode(mode)
    return normalize_mode(system_mode) if mode == "system" else mode


def palette_for(mode):
    return dict(_PALETTES[resolve_mode(mode, system_mode="light")])


def detect_system_mode():
    """读取系统外观，失败时返回浅色，确保启动过程不被主题探测阻断。"""
    try:
        if sys.platform == "darwin":
            result = subprocess.run(
                ["defaults", "read", "-g", "AppleInterfaceStyle"],
                capture_output=True, text=True, timeout=0.5, check=False)
            return "dark" if result.stdout.strip().lower() == "dark" else "light"
        if sys.platform == "win32":
            import winreg
            key_path = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path) as key:
                value, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
            return "dark" if int(value) == 0 else "light"
    except Exception:
        pass
    return "light"


def _set_active_palette(resolved):
    PALETTE.clear()
    PALETTE.update(_PALETTES[resolved])
    LEVEL_COLORS["info"] = PALETTE["log_text"]


def refresh_tree(root, old_palette, new_palette):
    """按旧令牌值刷新已创建的直接 tkinter 控件，不重建布局。"""
    replacements = {
        old_palette[key]: new_palette[key]
        for key in old_palette.keys() & new_palette.keys()
        if old_palette[key] != new_palette[key]
    }
    options = ("background", "foreground", "insertbackground",
               "highlightbackground", "highlightcolor", "selectbackground",
               "selectforeground", "troughcolor", "arrowcolor")

    def visit(widget):
        for option in options:
            try:
                value = widget.cget(option)
                if value in replacements:
                    widget.configure(**{option: replacements[value]})
            except (tk.TclError, TypeError):
                pass
        retheme_hook = getattr(widget, "_retheme_canvas", None)
        if callable(retheme_hook):
            try:
                retheme_hook(new_palette)
            except (tk.TclError, TypeError):
                pass
        for child in widget.winfo_children():
            visit(child)

    visit(root)


def font_family():
    """优先使用各平台清晰现代的无衬线字体。"""
    if sys.platform == "win32":
        return "Microsoft YaHei"
    if sys.platform == "darwin":
        return "PingFang SC"
    return "Segoe UI"


def mono_font_family(root=None):
    """优先使用 JetBrains Mono / SF Mono / Menlo / Consolas 等宽字体。"""
    candidates = ("JetBrains Mono", "SF Mono", "Menlo", "Consolas",
                  "Cascadia Mono", "DejaVu Sans Mono")
    try:
        available = set(tkfont.families(root))
        for name in candidates:
            if name in available:
                return name
    except Exception:
        pass
    return "TkFixedFont"


def disable_combobox_wheel(root):
    """禁用 TCombobox 默认滚轮改值绑定，防止页面滚动经过下拉框时误切选项。"""
    for seq in ("<MouseWheel>", "<Mod2-MouseWheel>", "<Shift-MouseWheel>",
                "<Button-4>", "<Button-5>"):
        try:
            root.bind_class("TCombobox", seq, lambda _e: "break")
        except tk.TclError:
            pass


def _color_mix(start, end, amount):
    return tuple(round(a + (b - a) * amount) for a, b in zip(start, end))


def _tint(start, end, amount):
    color = _color_mix(bytes.fromhex(start[1:]), bytes.fromhex(end[1:]), amount)
    return "#%02x%02x%02x" % color


def _glass_tile(radius, fill, edge, glint, specular=None):
    """生成哑光阳极氧化碳黑 / 钛银圆角九宫格底图，带克制 1px 描边与微光顶边。"""
    center = 64
    size = radius * 2 + center
    face, border, shine = (tuple(bytes.fromhex(color[1:])) for color in
                           (fill, edge, glint))
    spec = tuple(bytes.fromhex((specular or glint)[1:])) if specular else None
    rows = bytearray()
    for y in range(size):
        rows.append(0)
        sheen = max(0.0, 1.0 - y / max(radius + 2, 1))
        rim = _color_mix(border, shine, 0.35 if y <= 1 else sheen * 0.14)
        body = _color_mix(face, shine, sheen * 0.04)
        dy = max(radius - y, 0, y - (radius + center - 1))
        for x in range(size):
            dx = max(radius - x, 0, x - (radius + center - 1))
            distance = math.hypot(dx, dy)
            alpha = round(255 * max(0.0, min(1.0, radius + 0.5 - distance)))
            fill_amount = max(0.0, min(1.0, radius - 0.5 - distance))
            base_px = _color_mix(rim, body, fill_amount)
            if spec is not None and y == 1 and radius <= x < size - radius:
                norm_x = abs((x - size / 2.0) / max(center / 2.0, 1.0))
                spec_strength = max(0.0, 1.0 - norm_x * 0.9) * 0.52
                pixel = _color_mix(base_px, spec, spec_strength)
            else:
                pixel = base_px
            rows.extend((*pixel, alpha))

    def chunk(name, data):
        return (struct.pack(">I", len(data)) + name + data +
                struct.pack(">I", zlib.crc32(name + data)))

    return base64.b64encode(b"\x89PNG\r\n\x1a\n" +
                            chunk(b"IHDR", struct.pack(">IIBBBBB", size, size,
                                                       8, 6, 0, 0, 0)) +
                            chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


def _apply_surfaces(root, style):
    p = PALETTE
    if not hasattr(root, "_base_button_layout"):
        root._base_button_layout = style.layout("TButton")
    if not hasattr(root, "_surface_images"):
        root._surface_images = {}

    def element(name, radius, normal, specular=None):
        if name not in root._surface_images:
            image = tk.PhotoImage(master=root)
            root._surface_images[name] = image
            style.element_create(name, "image", image,
                                 width=2 * radius, height=2 * radius,
                                 border=radius, padding=1, sticky="nsew")
        root._surface_images[name].configure(
            data=_glass_tile(radius, *normal, specular=specular), format="png")

    amber_edge = _tint(p["border"], p["action"], 0.42)
    amber_hover = _tint(p["border_hover"], p["action"], 0.58)
    for role, radius, fill, edge, glint, spec in (
            ("Header", 10, p["ambient"], p["border"], p["border_hover"], None),
            ("Glass", 10, p["glass"], p["border"], p["border_hover"], None),
            ("GlassHover", 10, p["glass_hover"], p["border_hover"], p["action"], None),
            ("HeroGlass", 10, p["glass"], amber_edge, p["action"], p["specular"]),
            ("HeroGlassHover", 10, p["glass_hover"], amber_hover, p["glass_highlight"], p["specular"]),
            ("Pill", 8, p["surface"], p["border"], p["border_hover"], None),
            ("Dock", 8, p["dock_bg"], p["dock_border"], p["border_hover"], None),
            ("Inset", 8, p["input"], p["border"], p["control_border"], None),
            ("Rail", 10, p["ambient"], p["border"], p["border_hover"], None)):
        name = role + ".surface"
        element(name, radius, (fill, edge, glint), specular=spec)
        style.layout(role + ".TFrame", [(name, {"sticky": "nsew"})])

    element("Brand.face", 8, (p["action"], "#d97706", "#fde68a"), specular="#fde68a")
    style.layout("Brand.TLabel", [
        ("Brand.face", {"sticky": "nsew", "children": [
            ("Label.padding", {"sticky": "nsew", "children": [
                ("Label.label", {"sticky": "nsew"})]})]})])

    for name in ("TButton", "Primary.TButton", "SmPrimary.TButton",
                 "TabActive.TButton", "Update.Primary.TButton",
                 "Segment.TButton", "SegmentActive.TButton",
                 "NavPill.TButton", "NavPillActive.TButton",
                 "Keycap.TButton", "RailAdd.TButton"):
        style.layout(name, root._base_button_layout)


def apply(root, mode="system", system_mode=None):
    """应用 Chrono Carbon 黑曜时计主题并返回实际使用的浅色或深色模式。"""
    resolved = resolve_mode(mode, system_mode or detect_system_mode())
    _set_active_palette(resolved)
    style = ttk.Style(root)
    try:
        style.theme_use("clam")
    except tk.TclError:
        pass
    p = PALETTE
    family = font_family()
    mono = mono_font_family(root)
    root.configure(background=p["bg"])
    disable_combobox_wheel(root)
    _apply_surfaces(root, style)

    # 下拉弹窗 Listbox 全局配色，匹配 Chrono Carbon 主题
    try:
        root.option_add("*TCombobox*Listbox.background", p["surface2"])
        root.option_add("*TCombobox*Listbox.foreground", p["text"])
        root.option_add("*TCombobox*Listbox.selectBackground", p["selected"])
        root.option_add("*TCombobox*Listbox.selectForeground", p["teal_text"])
        root.option_add("*TCombobox*Listbox.font", (family, 10))
    except tk.TclError:
        pass

    style.configure(".", background=p["bg"], foreground=p["text"],
                    font=(family, 10), fieldbackground=p["input"],
                    bordercolor=p["border"], insertcolor=p["text"],
                    troughcolor=p["surface2"], focuscolor=p["teal_text"],
                    selectbackground=p["selected"], selectforeground=p["text"],
                    lightcolor=p["control_border"], darkcolor=p["control_border"])
    style.configure("TFrame", background=p["bg"])
    style.configure("HeaderFill.TFrame", background=p["ambient"])
    style.configure("RailFill.TFrame", background=p["ambient"])
    style.configure("Card.TFrame", background=p["glass"])
    style.configure("CardHover.TFrame", background=p["glass_hover"])
    style.configure("CardHead.TFrame", background=p["surface2"])
    style.configure("DockFill.TFrame", background=p["dock_bg"])
    style.configure("InsetFill.TFrame", background=p["input"])

    style.configure("Inset.TLabel", background=p["input"], foreground=p["text"],
                    font=(family, 9))
    style.configure("InsetKey.TLabel", background=p["input"], foreground=p["dim"],
                    font=(family, 9))
    style.configure("InsetOk.TLabel", background=p["input"], foreground=p["green"],
                    font=(family, 9, "bold"))
    style.configure("SurfaceKey.TLabel", background=p["surface"], foreground=p["dim"],
                    font=(family, 9))

    style.configure("TLabel", background=p["bg"], foreground=p["text"],
                    font=(family, 10))
    style.configure("Card.TLabel", background=p["glass"],
                    foreground=p["text"])
    style.configure("CardHover.TLabel", background=p["glass_hover"],
                    foreground=p["text"])
    style.configure("Muted.TLabel", background=p["bg"], foreground=p["muted"],
                    font=(family, 9))
    style.configure("Brand.TLabel", foreground=p["on_action"],
                    font=(family, 12, "bold"), anchor="center", padding=(8, 3))
    style.configure("Connected.TLabel", background=p["surface"],
                    foreground=p["green"], font=(mono, 9, "bold"))
    style.configure("ClockKey.TLabel", background=p["input"],
                    foreground=p["muted"], font=(family, 9))
    style.configure("Clock.TLabel", background=p["input"], foreground=p["teal_text"],
                    font=(mono, 10, "bold"), anchor="center")
    style.configure("CardMuted.TLabel", background=p["glass"],
                    foreground=p["muted"], font=(family, 9))
    style.configure("CardHoverMuted.TLabel", background=p["glass_hover"],
                    foreground=p["muted"], font=(family, 9))
    style.configure("Key.TLabel", background=p["glass"], foreground=p["dim"],
                    font=(family, 9, "bold"))
    style.configure("KeyHover.TLabel", background=p["glass_hover"], foreground=p["dim"],
                    font=(family, 9, "bold"))
    style.configure("CardTag.TLabel", background=p["glass"], foreground=p["dim"],
                    font=(mono, 8, "bold"))
    style.configure("CardTagHover.TLabel", background=p["glass_hover"],
                    foreground=p["teal_text"], font=(mono, 8, "bold"))
    style.configure("CardKey.TLabel", background=p["glass"], foreground=p["dim"],
                    font=(family, 9))
    style.configure("Value.TLabel", background=p["glass"],
                    foreground=p["text"], font=(mono, 15, "bold"))
    style.configure("ValueHover.TLabel", background=p["glass_hover"],
                    foreground=p["text"], font=(mono, 15, "bold"))
    style.configure("HeroValue.TLabel", background=p["glass"],
                    foreground=p["teal_text"], font=(mono, 17, "bold"))
    style.configure("HeroValueHover.TLabel", background=p["glass_hover"],
                    foreground=p["teal_text"], font=(mono, 17, "bold"))
    style.configure("Title.TLabel", background=p["bg"], foreground=p["text"],
                    font=(family, 14, "bold"))
    style.configure("Header.TLabel", background=p["ambient"], foreground=p["text"])
    style.configure("HeaderTitle.TLabel", background=p["ambient"], foreground=p["text"],
                    font=(family, 15, "bold"))
    style.configure("HeaderBadge.TLabel", background=p["selected"],
                    foreground=p["teal_text"], font=(mono, 8, "bold"),
                    padding=(6, 2))
    style.configure("HeaderMuted.TLabel", background=p["ambient"], foreground=p["muted"],
                    font=(family, 9))
    style.configure("RailTitle.TLabel", background=p["ambient"],
                    foreground=p["muted"], font=(family, 9, "bold"))
    style.configure("RailHint.TLabel", background=p["ambient"],
                    foreground=p["dim"], font=(family, 8))
    style.configure("PanelTitle.TLabel", background=p["surface2"],
                    foreground=p["text"], font=(family, 11, "bold"))
    style.configure("PanelTag.TLabel", background=p["surface2"],
                    foreground=p["teal_text"], font=(mono, 9, "bold"))
    style.configure("PanelWarn.TLabel", background=p["selected"],
                    foreground=p["teal_text"], font=(family, 9, "bold"),
                    padding=(6, 1))
    style.configure("Hint.TLabel", background=p["bg"], foreground=p["dim"],
                    font=(family, 9))
    style.configure("CardHint.TLabel", background=p["glass"],
                    foreground=p["dim"], font=(family, 9))
    style.configure("Warn.TLabel", background=p["glass"],
                    foreground=p["amber"], font=(family, 9))
    style.configure("Notice.TLabel", background=p["notice"],
                    foreground=p["muted"], font=(family, 9))
    style.configure("Warnbox.TLabel", background=p["warnbox"],
                    foreground=p["amber"], font=(family, 9))
    style.configure("Teal.TLabel", background=p["ambient"], foreground=p["teal_text"],
                    font=(family, 10, "bold"))
    style.configure("Head.TLabel", background=p["surface2"],
                    foreground=p["muted"], font=(family, 10, "bold"))
    style.configure("DockHint.TLabel", background=p["dock_bg"],
                    foreground=p["dim"], font=(family, 9))

    style.configure("TLabelframe", background=p["glass"],
                    bordercolor=p["border"], relief="solid", borderwidth=1)
    style.configure("TLabelframe.Label", background=p["glass"],
                    foreground=p["teal_text"], font=(family, 10, "bold"))

    # 按钮体系：琥珀主信号按钮 + 哑光碳灰次级按钮 + 珊瑚红危险按钮 + 机械键帽按钮
    hover_action = "#fbbf24"
    pressed_action = "#d97706"
    style.configure("TButton", background=p["surface2"], foreground=p["text"],
                    bordercolor=p["control_border"], font=(family, 10),
                    padding=(10, 5), width=0)
    style.map("TButton",
              background=[("disabled", p["glass"]), ("pressed", p["highlight"]),
                          ("active", p["highlight"])],
              bordercolor=[("active", p["border_hover"])],
              foreground=[("disabled", p["dim"])])
    style.configure("Primary.TButton", background=p["action"],
                    foreground=p["on_action"], bordercolor=p["action"],
                    focuscolor=p["on_action"], font=(family, 10, "bold"),
                    padding=(12, 6))
    style.map("Primary.TButton",
              background=[("disabled", p["surface2"]), ("pressed", pressed_action),
                          ("active", hover_action)],
              foreground=[("disabled", p["dim"])])
    style.configure("Update.Primary.TButton", background=p["selected"],
                    foreground=p["teal_text"], bordercolor=p["action"],
                    focuscolor=p["teal_text"], font=(family, 9, "bold"),
                    padding=(10, 4))
    style.map("Update.Primary.TButton",
              background=[("disabled", p["glass"]), ("active", p["action"])],
              foreground=[("disabled", p["dim"]), ("active", p["on_action"])])
    style.configure("Danger.TButton",
                    background="#251317" if resolved == "dark" else "#fef2f2",
                    foreground=p["red"],
                    bordercolor="#6b252c" if resolved == "dark" else "#fca5a5",
                    font=(family, 10, "bold"), padding=(10, 6))
    style.map("Danger.TButton",
              background=[("disabled", p["glass"]),
                          ("active", "#3b1820" if resolved == "dark" else "#fee2e2")],
              foreground=[("disabled", p["dim"])])
    style.configure("Sm.TButton", background=p["surface2"],
                    foreground=p["text"], bordercolor=p["control_border"],
                    font=(family, 9), padding=(7, 3))
    style.map("Sm.TButton",
              background=[("disabled", p["glass"]), ("active", p["highlight"])],
              bordercolor=[("active", p["border_hover"])],
              foreground=[("disabled", p["dim"])])
    style.configure("SmPrimary.TButton", background=p["action"],
                    foreground=p["on_action"], bordercolor=p["action"],
                    focuscolor=p["on_action"], font=(family, 9, "bold"),
                    padding=(7, 3))
    style.map("SmPrimary.TButton",
              background=[("disabled", p["surface2"]), ("pressed", pressed_action),
                          ("active", hover_action)],
              foreground=[("disabled", p["dim"])])
    style.configure("SmDanger.TButton",
                    background="#251317" if resolved == "dark" else "#fef2f2",
                    foreground=p["red"],
                    bordercolor="#6b252c" if resolved == "dark" else "#fca5a5",
                    font=(family, 9, "bold"), padding=(7, 3))
    style.map("SmDanger.TButton",
              background=[("disabled", p["glass"]),
                          ("active", "#3b1820" if resolved == "dark" else "#fee2e2")],
              foreground=[("disabled", p["dim"])])
    style.configure("RailAdd.TButton", background=p["surface"],
                    foreground=p["text"], bordercolor=p["control_border"],
                    font=(family, 9, "bold"), padding=(8, 6))
    style.map("RailAdd.TButton",
              background=[("disabled", p["ambient"]), ("active", p["highlight"])],
              bordercolor=[("active", p["action"])],
              foreground=[("disabled", p["dim"]), ("active", p["teal_text"])])
    style.configure("Tab.TButton", background=p["surface"], foreground=p["muted"],
                    bordercolor=p["border"], font=(family, 10), padding=(8, 4),
                    anchor="w")
    style.map("Tab.TButton",
              background=[("active", p["highlight"])],
              foreground=[("active", p["text"])])
    style.configure("TabActive.TButton", background=p["selected"],
                    foreground=p["teal_text"], bordercolor=p["action"],
                    font=(family, 10, "bold"), padding=(8, 4), anchor="w")
    style.configure("Refresh.TButton", background=p["surface"],
                    foreground=p["dim"], bordercolor=p["surface"],
                    font=(family, 9), padding=(3, 1), width=2)
    style.map("Refresh.TButton",
              background=[("active", p["highlight"])],
              foreground=[("active", p["teal_text"])])
    style.configure("NavPill.TButton", background=p["surface"],
                    foreground=p["muted"], bordercolor=p["border"],
                    font=(family, 9), padding=(8, 4))
    style.map("NavPill.TButton",
              background=[("active", p["highlight"])],
              bordercolor=[("active", p["action"])],
              foreground=[("active", p["text"])])
    style.configure("NavPillActive.TButton", background=p["selected"],
                    foreground=p["teal_text"], bordercolor=p["action"],
                    font=(family, 9, "bold"), padding=(8, 4))
    style.configure("Keycap.TButton",
                    background="#171c26" if resolved == "dark" else p["surface2"],
                    foreground=p["text"],
                    bordercolor="#364156" if resolved == "dark" else p["control_border"],
                    font=(mono, 9, "bold"), padding=(8, 3))
    style.map("Keycap.TButton",
              background=[("pressed", p["selected"]), ("active", p["highlight"])],
              bordercolor=[("active", p["action"])],
              foreground=[("active", p["teal_text"])])

    style.configure("TCheckbutton", background=p["bg"], foreground=p["text"],
                    font=(family, 10), indicatorforeground=p["text"],
                    indicatorbackground=p["input"])
    check_map = {
        "indicatorbackground": [("selected", p["action"]),
                                ("pressed", p["highlight"]),
                                ("active", p["highlight"])],
        "indicatorforeground": [("selected", p["on_action"]),
                                ("pressed", p["text"])],
        "foreground": [("disabled", p["dim"]), ("active", p["text"])],
    }
    style.map("TCheckbutton", **check_map)
    style.configure("Card.TCheckbutton", background=p["glass"],
                    foreground=p["text"], font=(family, 10),
                    indicatorforeground=p["text"],
                    indicatorbackground=p["input"])
    style.map("Card.TCheckbutton", **check_map)
    style.configure("Head.TCheckbutton", background=p["surface2"],
                    foreground=p["text"], font=(family, 10),
                    indicatorforeground=p["text"],
                    indicatorbackground=p["input"])
    style.map("Head.TCheckbutton", **check_map)
    style.configure("Theme.TRadiobutton", background=p["glass"],
                    foreground=p["text"], font=(family, 10),
                    indicatorforeground=p["text"],
                    indicatorbackground=p["surface2"])
    style.map("Theme.TRadiobutton", indicatorbackground=[("pressed", p["highlight"])])
    style.configure("Segment.TButton", background=p["surface"],
                    foreground=p["muted"], bordercolor=p["surface"],
                    font=(family, 9, "bold"), padding=(8, 4))
    style.map("Segment.TButton", background=[("active", p["highlight"])],
              foreground=[("active", p["text"])])
    style.configure("SegmentActive.TButton", background=p["action"],
                    foreground=p["on_action"], bordercolor=p["action"],
                    font=(family, 9, "bold"), padding=(8, 4))
    style.map("SegmentActive.TButton", background=[("active", hover_action)])

    style.configure("TEntry", fieldbackground=p["input"], foreground=p["text"],
                    bordercolor=p["control_border"], padding=(7, 5),
                    insertcolor=p["text"])
    style.configure("Mono.TEntry", fieldbackground=p["input"], foreground=p["text"],
                    bordercolor=p["control_border"], padding=(7, 5),
                    insertcolor=p["text"], font=(mono, 10))
    style.configure("Param.TEntry", fieldbackground=p["input"],
                    foreground=p["teal_text"], bordercolor=p["control_border"],
                    padding=(7, 5), insertcolor=p["text"],
                    font=(mono, 11, "bold"))
    style.configure("TCombobox", fieldbackground=p["input"],
                    foreground=p["text"], bordercolor=p["control_border"],
                    background=p["surface2"],
                    arrowcolor=p["teal_text"], padding=(7, 5))
    for entry_style in ("TEntry", "Mono.TEntry", "Param.TEntry"):
        style.map(entry_style, bordercolor=[("focus", p["action"])],
                  lightcolor=[("focus", p["action"])])
    # clam 的只读和选中状态配色会覆盖 configure 中的颜色。
    style.map("TCombobox",
              fieldbackground=[("readonly", "focus", p["highlight"]),
                               ("readonly", p["input"])],
              foreground=[("disabled", p["muted"]),
                          ("readonly", p["text"])],
              background=[("active", p["highlight"])],
              bordercolor=[("focus", p["action"])],
              selectbackground=[("readonly", p["surface2"]),
                                *style.map(".", "selectbackground")],
              selectforeground=[("readonly", p["text"]),
                                *style.map(".", "selectforeground")])
    style.configure("Treeview", background=p["input"], fieldbackground=p["input"],
                    foreground=p["text"], bordercolor=p["border"],
                    rowheight=28, font=(family, 10))
    style.map("Treeview", background=[("selected", p["selected"])],
              foreground=[("selected", p["teal_text"])])
    style.configure("Treeview.Heading", background=p["surface2"],
                    foreground=p["muted"], font=(family, 9, "bold"))
    style.configure("TProgressbar", background=p["action"],
                    troughcolor=p["input"], bordercolor=p["border"],
                    lightcolor=p["action"], darkcolor=pressed_action)
    style.configure("TScrollbar", background=p["scrollbar"],
                    troughcolor=p["surface"], bordercolor=p["surface"],
                    lightcolor=p["scrollbar"], darkcolor=p["scrollbar"],
                    arrowcolor=p["muted"], arrowsize=12, width=12, gripcount=0)
    style.map("TScrollbar",
              background=[("pressed", p["action"]),
                          ("active", p["scrollbar_active"])],
              lightcolor=[("pressed", p["action"]),
                          ("active", p["scrollbar_active"])],
              darkcolor=[("pressed", p["action"]),
                         ("active", p["scrollbar_active"])],
              arrowcolor=[("active", p["teal_text"])])
    style.configure("Log.Vertical.TScrollbar", troughcolor=p["log_bg"],
                    bordercolor=p["log_bg"])
    return resolved
