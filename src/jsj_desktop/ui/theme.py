# -*- coding: utf-8 -*-
"""跨平台 macOS Liquid Glass 主题令牌与 tkinter/ttk 样式。

严格对齐 macOS Liquid Glass 设计规范：
  * 深空极光基底（#050814）与青（#00F2FE）/ 紫（#A855F7）/ 翠绿（#34D399）极光点缀；
  * 半透明白边框与顶部 1px Specular 光泽高光；
  * 玻璃卡片 Hover 悬浮态（GlassHover.TFrame）、胶囊指示器、浮动 Dock 表面；
  * 黑 / 白 / 跟随系统三态均可切换，所有文本与控件均满足 WCAG AA (>= 4.5:1) 对比度；
  * 放大 `ttk` 圆角九宫格中心区并优化滚动条滑块手感，显著提升长内容滚动与拖动流畅度。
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
    "bg": "#050814",
    "ambient": "#0b1428",
    "surface": "#0c1326",
    "surface2": "#16203b",
    "border": "#2e3d5e",
    "border_hover": "#526c9c",
    "control_border": "#46587e",
    "text": "#f3f4f6",
    "muted": "#b8c5dc",
    "dim": "#9eb0cc",
    "teal": "#2dd4bf",
    "teal_text": "#00f2fe",
    "action": "#00e5f2",
    "on_action": "#041a24",
    "selected": "#183754",
    "blue": "#60a5fa",
    "green": "#34d399",
    "amber": "#fbbf24",
    "red": "#ff6b72",
    "purple": "#c084fc",
    "pink": "#f472b6",
    "log_bg": "#040812",
    "log_text": "#d6e2f2",
    "log_ts": "#8fa5c4",
    "glass": "#10192f",
    "glass_hover": "#192646",
    "glass_highlight": "#a8c4e8",
    "specular": "#7dd3fc",
    "highlight": "#1f3052",
    "shadow": "#02040a",
    "input": "#080e1d",
    "notice": "#12293d",
    "warnbox": "#2b2112",
    "dock_bg": "#15213d",
    "dock_border": "#485d87",
    "scrollbar": "#3d5075",
    "scrollbar_active": "#00c8d8",
}

_LIGHT_PALETTE = {
    "bg": "#e8eef8",
    "ambient": "#dde7f6",
    "surface": "#f2f6fc",
    "surface2": "#e4ecf9",
    "border": "#b7c7e0",
    "border_hover": "#7aa7d9",
    "control_border": "#98adc8",
    "text": "#0f1c2e",
    "muted": "#3e526b",
    "dim": "#4e627c",
    "teal": "#2dd4bf",
    "teal_text": "#006d77",
    "action": "#0fb8c4",
    "on_action": "#042228",
    "selected": "#cdeae8",
    "blue": "#2563eb",
    "green": "#059669",
    "amber": "#8a5200",
    "red": "#dc2626",
    "purple": "#7c3aed",
    "pink": "#db2777",
    "log_bg": "#0b1322",
    "log_text": "#e4edf8",
    "log_ts": "#94a9c6",
    "glass": "#f7faff",
    "glass_hover": "#ffffff",
    "glass_highlight": "#ffffff",
    "specular": "#ffffff",
    "highlight": "#d5e3f7",
    "shadow": "#bdcbdf",
    "input": "#ffffff",
    "notice": "#e2f1f6",
    "warnbox": "#fff4dc",
    "dock_bg": "#edf3fc",
    "dock_border": "#9db4d4",
    "scrollbar": "#9bb0cc",
    "scrollbar_active": "#0ea5b7",
}

_PALETTES = {"dark": _DARK_PALETTE, "light": _LIGHT_PALETTE}
for _palette in _PALETTES.values():
    _palette.update(aurora_cyan="#00f2fe", aurora_purple="#a855f7",
                    aurora_emerald="#34d399")
PALETTE = dict(_DARK_PALETTE)

LEVEL_COLORS = {
    "ok": "#34d399", "error": "#ff7a7a", "warn": "#fbbf24",
    "rush": "#00f2fe", "wait": "#9db0c9", "reply": "#c084fc",
    "prompt": "#bae6fd", "info": PALETTE["log_text"],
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
    """禁用 TCombobox 默认滚轮改值绑定，防止页面滚动经过下拉框时误切选项。

    下拉列表展开后的 Popdown Listbox 属于独立 Toplevel，不受 TCombobox 类绑定影响，
    因此用户在展开列表内部仍可正常滚动浏览选项。
    """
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
    """生成带顶部 Specular 极光高光与平滑抗锯齿圆角的 RGBA 九宫格底图。

    中心拉伸区加大至 64px，减少大尺寸玻璃面板与 Retina 屏幕滚动时的平铺重绘次数。
    """
    center = 64
    size = radius * 2 + center
    face, border, shine = (tuple(bytes.fromhex(color[1:])) for color in
                           (fill, edge, glint))
    spec = tuple(bytes.fromhex((specular or glint)[1:]))
    rows = bytearray()
    for y in range(size):
        rows.append(0)  # PNG 行过滤器
        sheen = max(0.0, 1.0 - y / max(radius + 2, 1))
        rim = _color_mix(border, shine, 0.92 if y <= 1 else sheen * 0.42)
        body = _color_mix(face, shine, sheen * 0.22)
        dy = max(radius - y, 0, y - (radius + center - 1))
        for x in range(size):
            dx = max(radius - x, 0, x - (radius + center - 1))
            distance = math.hypot(dx, dy)
            alpha = round(255 * max(0.0, min(1.0, radius + 0.5 - distance)))
            fill_amount = max(0.0, min(1.0, radius - 0.5 - distance))
            # 顶部 1px Specular 极光微边（沿顶边横向衰减）
            if y == 1 and radius <= x < size - radius:
                norm_x = abs((x - size / 2.0) / max(center / 2.0, 1.0))
                spec_strength = max(0.0, 1.0 - norm_x * 0.85) * 0.62
                pixel = _color_mix(_color_mix(rim, body, fill_amount), spec,
                                   spec_strength)
            else:
                pixel = _color_mix(rim, body, fill_amount)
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
                                 width=2 * radius, height=2 * radius, border=radius, padding=1,
                                 sticky="nsew")
        root._surface_images[name].configure(
            data=_glass_tile(radius, *normal, specular=specular), format="png")

    for role, radius, fill, border_key, accent in (
            ("Header", 16, p["ambient"], "border", p["aurora_cyan"]),
            ("Glass", 14, p["glass"], "border", p["aurora_purple"]),
            ("GlassHover", 14, p["glass_hover"], "border_hover", p["aurora_cyan"]),
            ("Pill", 10, p["glass"], "border", p["aurora_emerald"]),
            ("Dock", 16, p["dock_bg"], "dock_border", p["aurora_cyan"]),
            ("Inset", 10, p["surface"], "border", p["aurora_cyan"])):
        name = role + ".surface"
        edge = _tint(p[border_key], accent, 0.22 if role == "GlassHover" else 0.16)
        glint = _tint(p["glass_highlight"], accent, 0.28)
        element(name, radius, (fill, edge, glint), specular=p["specular"])
        style.layout(role + ".TFrame", [(name, {"sticky": "nsew"})])

    element("Brand.face", 10, (p["action"], p["aurora_purple"], "#b4f8ff"),
            specular="#ffffff")
    style.layout("Brand.TLabel", [
        ("Brand.face", {"sticky": "nsew", "children": [
            ("Label.padding", {"sticky": "nsew", "children": [
                ("Label.label", {"sticky": "nsew"})]})]})])

    for name in ("TButton", "Primary.TButton", "SmPrimary.TButton",
                 "TabActive.TButton", "Update.Primary.TButton",
                 "Segment.TButton", "SegmentActive.TButton",
                 "NavPill.TButton", "NavPillActive.TButton"):
        style.layout(name, root._base_button_layout)


def apply(root, mode="system", system_mode=None):
    """应用 macOS Liquid Glass 主题并返回实际使用的浅色或深色模式。"""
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

    # 下拉弹窗 Listbox 全局配色，匹配 Liquid Glass 主题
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
    style.configure("Card.TFrame", background=p["glass"])
    style.configure("CardHover.TFrame", background=p["glass_hover"])
    style.configure("CardHead.TFrame", background=p["surface2"])
    style.configure("DockFill.TFrame", background=p["dock_bg"])
    style.configure("Inset.TLabel", background=p["surface"], foreground=p["text"],
                    font=(family, 9))
    style.configure("InsetKey.TLabel", background=p["surface"], foreground=p["dim"],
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
                    font=(family, 13, "bold"), anchor="center", padding=(9, 3))
    style.configure("Connected.TLabel", background=p["glass"],
                    foreground=p["green"], font=(mono, 9, "bold"))
    style.configure("Clock.TLabel", background=p["glass"], foreground=p["teal_text"],
                    font=(mono, 10, "bold"), anchor="center")
    style.configure("CardMuted.TLabel", background=p["glass"],
                    foreground=p["muted"], font=(family, 9))
    style.configure("CardHoverMuted.TLabel", background=p["glass_hover"],
                    foreground=p["muted"], font=(family, 9))
    style.configure("Key.TLabel", background=p["glass"], foreground=p["dim"],
                    font=(family, 9, "bold"))
    style.configure("KeyHover.TLabel", background=p["glass_hover"], foreground=p["dim"],
                    font=(family, 9, "bold"))
    style.configure("CardKey.TLabel", background=p["glass"], foreground=p["dim"],
                    font=(family, 9))
    style.configure("Value.TLabel", background=p["glass"],
                    foreground=p["text"], font=(mono, 15, "bold"))
    style.configure("ValueHover.TLabel", background=p["glass_hover"],
                    foreground=p["text"], font=(mono, 15, "bold"))
    style.configure("Title.TLabel", background=p["bg"], foreground=p["text"],
                    font=(family, 14, "bold"))
    style.configure("Header.TLabel", background=p["ambient"], foreground=p["text"])
    style.configure("HeaderTitle.TLabel", background=p["ambient"], foreground=p["text"],
                    font=(family, 15, "bold"))
    style.configure("HeaderBadge.TLabel", background=p["ambient"], foreground=p["teal_text"],
                    font=(mono, 8, "bold"))
    style.configure("HeaderMuted.TLabel", background=p["ambient"], foreground=p["muted"],
                    font=(family, 9))
    style.configure("PanelTitle.TLabel", background=p["surface2"],
                    foreground=p["text"], font=(family, 11, "bold"))
    style.configure("PanelTag.TLabel", background=p["surface2"],
                    foreground=p["teal_text"], font=(mono, 9))
    style.configure("PanelWarn.TLabel", background=p["surface2"],
                    foreground=p["amber"], font=(family, 9, "bold"))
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
    style.configure("Teal.TLabel", background=p["glass"], foreground=p["teal_text"],
                    font=(family, 10, "bold"))
    style.configure("Head.TLabel", background=p["surface2"],
                    foreground=p["muted"], font=(family, 10, "bold"))
    style.configure("DockHint.TLabel", background=p["dock_bg"],
                    foreground=p["muted"], font=(family, 9))

    style.configure("TLabelframe", background=p["glass"],
                    bordercolor=p["border"], relief="solid", borderwidth=1)
    style.configure("TLabelframe.Label", background=p["glass"],
                    foreground=p["teal_text"], font=(family, 10, "bold"))

    style.configure("TButton", background=p["surface2"], foreground=p["text"],
                    bordercolor=p["border"], font=(family, 10), padding=(10, 5), width=0)
    style.map("TButton",
              background=[("disabled", p["glass"]), ("active", p["highlight"])],
              bordercolor=[("active", p["border_hover"])],
              foreground=[("disabled", p["dim"])])
    style.configure("Primary.TButton", background=p["action"],
                    foreground=p["on_action"], bordercolor=p["action"],
                    focuscolor=p["on_action"], font=(family, 10, "bold"))
    active_action = _tint(p["action"], "#ffffff", 0.22)
    style.map("Primary.TButton",
              background=[("disabled", p["glass"]), ("active", active_action)],
              foreground=[("disabled", p["dim"])])
    style.configure("Update.Primary.TButton", background=p["action"],
                    foreground=p["on_action"], bordercolor=p["action"],
                    focuscolor=p["on_action"], font=(family, 10, "bold"))
    style.map("Update.Primary.TButton",
              background=[("disabled", p["glass"]), ("active", active_action)],
              foreground=[("disabled", p["dim"])])
    style.configure("Danger.TButton", background=p["surface2"],
                    foreground=p["red"], bordercolor="#7f2b36")
    style.map("Danger.TButton",
              background=[("disabled", p["glass"]), ("active", "#3b1721" if resolved == "dark" else "#fde2e4")],
              foreground=[("disabled", p["dim"])])
    style.configure("Sm.TButton", background=p["surface2"],
                    foreground=p["text"], bordercolor=p["border"],
                    font=(family, 9), padding=(7, 3))
    style.configure("SmPrimary.TButton", background=p["action"],
                    foreground=p["on_action"], bordercolor=p["action"],
                    focuscolor=p["on_action"], font=(family, 9, "bold"), padding=(7, 3))
    style.map("SmPrimary.TButton",
              background=[("disabled", p["glass"]), ("active", active_action)],
              foreground=[("disabled", p["dim"])])
    style.configure("SmDanger.TButton", background=p["surface2"],
                    foreground=p["red"], bordercolor="#7f2b36",
                    font=(family, 9), padding=(7, 3))
    style.map("SmDanger.TButton",
              background=[("disabled", p["glass"]), ("active", "#3b1721" if resolved == "dark" else "#fde2e4")],
              foreground=[("disabled", p["dim"])])
    style.configure("Tab.TButton", background=p["surface"], foreground=p["muted"],
                    bordercolor=p["border"], font=(family, 10), padding=(9, 4))
    style.map("Tab.TButton",
              background=[("active", p["highlight"])],
              foreground=[("active", p["text"])])
    style.configure("TabActive.TButton", background=p["selected"],
                    foreground=p["teal_text"], bordercolor=p["teal_text"],
                    font=(family, 10, "bold"), padding=(9, 4))
    style.configure("Refresh.TButton", background=p["glass"],
                    foreground=p["dim"], bordercolor=p["glass"],
                    font=(family, 9), padding=(3, 2), width=2)
    style.map("Refresh.TButton",
              background=[("active", p["highlight"])],
              foreground=[("active", p["teal_text"])])
    style.configure("NavPill.TButton", background=p["surface"],
                    foreground=p["muted"], bordercolor=p["border"],
                    font=(family, 9), padding=(8, 3))
    style.map("NavPill.TButton",
              background=[("active", p["highlight"])],
              bordercolor=[("active", p["teal_text"])],
              foreground=[("active", p["text"])])
    style.configure("NavPillActive.TButton", background=p["selected"],
                    foreground=p["teal_text"], bordercolor=p["teal_text"],
                    font=(family, 9, "bold"), padding=(8, 3))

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
    style.configure("Segment.TButton", background=p["glass"],
                    foreground=p["muted"], bordercolor=p["border"],
                    font=(family, 9, "bold"), padding=(9, 4))
    style.map("Segment.TButton", background=[("active", p["highlight"])],
              foreground=[("active", p["text"])])
    style.configure("SegmentActive.TButton", background=p["action"],
                    foreground=p["on_action"], bordercolor=p["action"],
                    font=(family, 9, "bold"), padding=(9, 4))
    style.map("SegmentActive.TButton", background=[("active", active_action)])

    style.configure("TEntry", fieldbackground=p["input"], foreground=p["text"],
                    bordercolor=p["control_border"], padding=(7, 5),
                    insertcolor=p["text"])
    style.configure("TCombobox", fieldbackground=p["input"],
                    foreground=p["text"], bordercolor=p["control_border"],
                    background=p["surface2"],
                    arrowcolor=p["teal_text"], padding=(7, 5))
    style.map("TEntry", bordercolor=[("focus", p["teal_text"])],
              lightcolor=[("focus", p["teal_text"])])
    # clam 的只读和选中状态配色会覆盖 configure 中的颜色。
    style.map("TCombobox",
              fieldbackground=[("readonly", "focus", p["highlight"]),
                               ("readonly", p["input"])],
              foreground=[("disabled", p["muted"]),
                          ("readonly", p["text"])],
              background=[("active", p["highlight"])],
              bordercolor=[("focus", p["teal_text"])],
              selectbackground=[("readonly", p["surface2"]),
                                *style.map(".", "selectbackground")],
              selectforeground=[("readonly", p["text"]),
                                *style.map(".", "selectforeground")])
    style.configure("Treeview", background=p["input"], fieldbackground=p["input"],
                    foreground=p["text"], bordercolor=p["border"],
                    rowheight=26, font=(family, 10))
    style.map("Treeview", background=[("selected", p["selected"])],
              foreground=[("selected", p["teal_text"])])
    style.configure("Treeview.Heading", background=p["surface2"],
                    foreground=p["muted"], font=(family, 9, "bold"))
    style.configure("TProgressbar", background=p["action"],
                    troughcolor=p["surface"], bordercolor=p["border"],
                    lightcolor=p["aurora_cyan"], darkcolor=p["aurora_purple"])
    style.configure("TScrollbar", background=p["scrollbar"],
                    troughcolor=p["surface"], bordercolor=p["surface"],
                    lightcolor=p["scrollbar"], darkcolor=p["scrollbar"],
                    arrowcolor=p["muted"], arrowsize=12, width=12, gripcount=0)
    style.map("TScrollbar",
              background=[("pressed", p["aurora_cyan"]),
                          ("active", p["scrollbar_active"])],
              lightcolor=[("pressed", p["aurora_cyan"]),
                          ("active", p["scrollbar_active"])],
              darkcolor=[("pressed", p["aurora_cyan"]),
                         ("active", p["scrollbar_active"])],
              arrowcolor=[("active", p["teal_text"])])
    style.configure("Log.Vertical.TScrollbar", troughcolor=p["log_bg"],
                    bordercolor=p["log_bg"])
    return resolved
