# -*- coding: utf-8 -*-
"""通用界面组件：可滚动容器、Chrono Carbon 时计状态卡、交通灯栏、嵌入式快捷工具栏、彩色日志视图。"""
import re
import time
import tkinter as tk
from tkinter import ttk

from .theme import LEVEL_COLORS, PALETTE, _tint, font_family, mono_font_family


class ScrollableFrame(ttk.Frame):
    """带纵向滚动条的容器；内容放 self.body。

    滚动输入支持三种来源：
      * 鼠标滚轮 / 触控板：<MouseWheel> / <Mod2-MouseWheel>（Windows、macOS），
        <Button-4/5>（Linux）；
      * 触摸屏：在面板空白处按住拖动（Button-1 拖拽平移）；
      * 滚动条滑块拖动与快速跳转（scroll_to_widget / scroll_to_top / scroll_to_bottom）。

    实现要点：
      * 给整棵子树插入唯一的 bindtag，并置于控件类绑定（如 TCombobox）之前，
        确保滚轮滚动容器时优先触发面板滚动并中断传播，彻底避免经过下拉框时
        触发 Tk 内置 `ttk::combobox::Scroll` 导致已选选项被意外篡改；
      * tag 只作用于本容器内的控件，右侧实时终端等区域不受影响；
      * 跟踪滚动条拖动与滚轮活跃态（is_scrolling），供主循环暂缓非必要重绘，
        显著提升长表单拖动滑块与连续滚动时的帧率与跟手度；
      * bind_wheel_tree() 幂等，动态重建字段控件后重新调用即可。
    """

    PANNABLE = (tk.Frame, ttk.Frame, tk.Label, ttk.Label, tk.Canvas)

    def __init__(self, parent, on_width_change=None, **kwargs):
        super().__init__(parent, **kwargs)
        self._on_width_change = on_width_change
        self.canvas = tk.Canvas(self, background=PALETTE["bg"],
                                highlightthickness=0, borderwidth=0,
                                yscrollincrement=1)
        self.vsb = ttk.Scrollbar(self, orient="vertical",
                                 command=self.canvas.yview)
        self.body = ttk.Frame(self.canvas)
        self._win = self.canvas.create_window((0, 0), window=self.body,
                                              anchor="nw")
        self.canvas.configure(yscrollcommand=self.vsb.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        self.vsb.pack(side="right", fill="y", padx=(4, 0))
        self.body.bind("<Configure>", self._on_configure)
        self.canvas.bind("<Configure>", self._on_canvas)

        suffix = str(id(self))
        self._wheel_tag = "JSJWheel_" + suffix
        self._pan_tag = "JSJPan_" + suffix
        for seq in ("<MouseWheel>", "<Mod2-MouseWheel>", "<Shift-MouseWheel>",
                    "<Button-4>", "<Button-5>"):
            self.bind_class(self._wheel_tag, seq, self._on_wheel)
        self.bind_class(self._pan_tag, "<ButtonPress-1>", self._on_pan_start)
        self.bind_class(self._pan_tag, "<B1-Motion>", self._on_pan_move)
        self.bind_class(self._pan_tag, "<ButtonRelease-1>", self._on_pan_end)

        self.vsb.bind("<ButtonPress-1>", self._on_scrollbar_press, add="+")
        self.vsb.bind("<ButtonRelease-1>", self._on_scrollbar_release, add="+")

        self._pan_active = False
        self._pan_y = 0
        self._pan_moved = False
        self._scrollbar_dragging = False
        self._wheel_active_until = 0.0
        self._windowing_system = self.tk.call("tk", "windowingsystem")
        self._wheel_pixels = 0
        self._wheel_after = None
        self._scrollregion_after = None
        self._scrollregion = None
        self._canvas_width = None
        self._canvas_width_after = None
        self._pending_canvas_width = None
        self.bind_wheel_tree()

    @property
    def is_scrolling(self):
        return (self._scrollbar_dragging or self._pan_active or
                self._wheel_after is not None or
                time.monotonic() < self._wheel_active_until)

    @classmethod
    def _is_pannable(cls, widget):
        return isinstance(widget, cls.PANNABLE)

    def bind_wheel_tree(self):
        """给本容器及所有后代挂上滚动支持；可重复调用，不会重复叠加绑定。"""
        self._apply_tags(self)
        self._on_configure(None)

    def _apply_tags(self, widget):
        if widget is self.vsb:
            return
        tags = [t for t in widget.bindtags() if t != self._wheel_tag]
        # 插入到控件实例 tag 之后、控件类 tag（如 TCombobox）之前，
        # 保证鼠标滚轮在经过下拉框时优先滚动面板并拦截，不触发下拉框改值。
        insert_at = 1 if tags else 0
        tags.insert(insert_at, self._wheel_tag)
        if self._is_pannable(widget) and self._pan_tag not in tags:
            tags.append(self._pan_tag)
        widget.bindtags(tuple(tags))
        for child in widget.winfo_children():
            self._apply_tags(child)

    def _on_scrollbar_press(self, _event):
        self._scrollbar_dragging = True

    def _on_scrollbar_release(self, _event):
        self._scrollbar_dragging = False

    def _scroll(self, units):
        if not units:
            return
        top, bottom = self.canvas.yview()
        if (units < 0 and top <= 0) or (units > 0 and bottom >= 1):
            return
        self.canvas.yview_scroll(units, "units")

    def _on_wheel(self, event):
        num = getattr(event, "num", None)
        if num in (4, 5):
            pixels = -60 if num == 4 else 60
        else:
            # Aqua 提供小幅原生增量，Windows 的一格滚轮为 120。
            scale = 8 if self._windowing_system == "aqua" else 0.5
            pixels = -event.delta * scale
        if pixels:
            self._wheel_pixels += pixels
            self._wheel_active_until = time.monotonic() + 0.14
            if self._wheel_after is None:
                self._wheel_after = self.after(8, self._flush_wheel)
        return "break"

    def _flush_wheel(self):
        self._wheel_after = None
        pixels = int(self._wheel_pixels)
        self._wheel_pixels -= pixels
        self._scroll(pixels)

    def _on_pan_start(self, event):
        self._pan_active = True
        self._pan_y = event.y_root
        self._pan_moved = False

    def _on_pan_move(self, event):
        if not self._pan_active:
            return
        dy = event.y_root - self._pan_y
        if not self._pan_moved and abs(dy) < 3:
            return
        self._pan_moved = True
        self._scroll(-dy)
        self._pan_y = event.y_root
        return "break"

    def _on_pan_end(self, _event):
        self._pan_active = False

    def scroll_to_top(self):
        self.canvas.yview_moveto(0.0)

    def scroll_to_bottom(self):
        self._apply_scrollregion()
        self.canvas.yview_moveto(1.0)

    def scroll_to_widget(self, widget, padding=8):
        """将指定子控件平滑定位到可视区顶部附近。"""
        if widget is None:
            return
        try:
            self.body.update_idletasks()
            self._apply_scrollregion()
            region = self._scrollregion or self.canvas.bbox(self._win)
            if not region:
                return
            total_h = max(1, region[3] - region[1])
            view_h = max(1, self.canvas.winfo_height())
            if total_h <= view_h:
                self.canvas.yview_moveto(0.0)
                return
            y_offset = widget.winfo_rooty() - self.body.winfo_rooty() - padding
            max_top = max(1, total_h - view_h)
            target_y = max(0, min(y_offset, max_top))
            self.canvas.yview_moveto(target_y / float(total_h))
        except tk.TclError:
            pass

    def _on_configure(self, _event):
        # Dynamic profile/field rebuilds emit many Configure events. Coalesce
        # them into one idle callback so scrolling never competes with layout
        # recalculation on macOS trackpads.
        if self._scrollregion_after is None:
            self._scrollregion_after = self.after_idle(self._apply_scrollregion)

    def _apply_scrollregion(self):
        self._scrollregion_after = None
        try:
            region = self.canvas.bbox(self._win)
        except tk.TclError:
            return
        if region and region != self._scrollregion:
            self._scrollregion = region
            self.canvas.configure(scrollregion=region)
            total_h = region[3] - region[1]
            view_h = self.canvas.winfo_height()
            if view_h > 1 and total_h <= view_h:
                self.canvas.yview_moveto(0.0)

    def _on_canvas(self, event):
        self._pending_canvas_width = event.width
        if event.width != self._canvas_width and self._canvas_width_after is None:
            if self._windowing_system == "win32":
                self._canvas_width_after = self.after(16, self._apply_canvas_width)
            else:
                self._canvas_width_after = self.after_idle(
                    self._apply_canvas_width)

    def _apply_canvas_width(self):
        self._canvas_width_after = None
        width = self._pending_canvas_width
        self._pending_canvas_width = None
        if width is None or width == self._canvas_width:
            return
        self._canvas_width = width
        self.canvas.itemconfig(self._win, width=width)
        if callable(self._on_width_change):
            try:
                self._on_width_change(width)
            except tk.TclError:
                pass
        self._on_configure(None)

    def destroy(self):
        for timer in (self._wheel_after, self._scrollregion_after,
                      self._canvas_width_after):
            if timer is not None:
                try:
                    self.after_cancel(timer)
                except tk.TclError:
                    pass
        super().destroy()

    def clear(self):
        for child in self.body.winfo_children():
            child.destroy()


class SpecularBar(tk.Canvas):
    """Chrono Carbon 顶部 2px 对称单色钨金琥珀横向衰减微光条。"""

    def __init__(self, parent, height=2, bg_key="bg", **kwargs):
        self._bg_key = bg_key
        super().__init__(parent, height=height, highlightthickness=0,
                         borderwidth=0, background=PALETTE.get(bg_key, PALETTE["bg"]),
                         **kwargs)
        self._retheme_canvas = self._redraw
        self.bind("<Configure>", lambda _e: self._redraw(PALETTE))

    def _redraw(self, palette=None):
        p = palette or PALETTE
        bg = p.get(self._bg_key, p["bg"])
        try:
            self.configure(background=bg)
            self.delete("all")
            w = max(self.winfo_width(), 240)
            h = max(self.winfo_height(), 2)
            soft = _tint(bg, p["specular"], 0.35)
            segments = (
                (0.08, 0.28, soft),
                (0.28, 0.44, p["specular"]),
                (0.44, 0.56, p["glass_highlight"]),
                (0.56, 0.72, p["specular"]),
                (0.72, 0.92, soft),
            )
            for start, end, color in segments:
                self.create_rectangle(int(w * start), 0, int(w * end), h,
                                      fill=color, outline="")
        except tk.TclError:
            pass


class TrafficLights(tk.Canvas):
    """macOS 标准红/黄/绿窗口控制指示按钮（支持 Hover 高亮与窗口操作）。"""

    def __init__(self, parent, on_close=None, on_minimize=None, on_zoom=None,
                 bg_key="ambient", **kwargs):
        self._bg_key = bg_key
        self._callbacks = (on_close, on_minimize, on_zoom)
        self._hovered = False
        super().__init__(parent, width=58, height=20, highlightthickness=0,
                         borderwidth=0, cursor="hand2",
                         background=PALETTE.get(bg_key, PALETTE["ambient"]),
                         **kwargs)
        self._retheme_canvas = self._draw
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<Button-1>", self._on_click)
        self._draw(PALETTE)

    def _draw(self, palette=None):
        p = palette or PALETTE
        try:
            self.configure(background=p.get(self._bg_key, p["ambient"]))
            self.delete("all")
            specs = (
                (9, "#FF5F56", "#E0443E", "×"),
                (28, "#FFBD2E", "#DEA123", "−"),
                (47, "#27C93F", "#1AAB29", "+"),
            )
            for cx, fill, edge, glyph in specs:
                r = 6
                self.create_oval(cx - r, 10 - r, cx + r, 10 + r,
                                 fill=fill, outline=edge, width=1)
                if self._hovered:
                    self.create_text(cx, 10, text=glyph, fill="#220808",
                                     font=(font_family(), 8, "bold"))
        except tk.TclError:
            pass

    def _on_enter(self, _event):
        self._hovered = True
        self._draw(PALETTE)

    def _on_leave(self, _event):
        self._hovered = False
        self._draw(PALETTE)

    def _on_click(self, event):
        if event.x < 19:
            idx = 0
        elif event.x < 38:
            idx = 1
        else:
            idx = 2
        cb = self._callbacks[idx]
        if callable(cb):
            cb()


class StatusCard(ttk.Frame):
    """Chrono Carbon 精密时计遥测卡：支持 Hero 主倒计时卡、右上角微标签与 Hover 抬升态。"""

    def __init__(self, parent, key, note="", accent_key="control_border",
                 tag="", is_hero=False):
        self._is_hero = bool(is_hero)
        self._accent_key = "action" if self._is_hero else accent_key
        self._hovered = False
        base_style = "HeroGlass.TFrame" if self._is_hero else "Glass.TFrame"
        super().__init__(parent, style=base_style, padding=(12, 9))

        self._accent = tk.Frame(
            self, height=2,
            background=PALETTE.get(self._accent_key, PALETTE["control_border"]))
        self._accent.pack(fill="x", pady=(0, 6))

        self._head = ttk.Frame(self, style="Card.TFrame")
        self._head.pack(fill="x")
        self.key_label = ttk.Label(self._head, text=key, style="Key.TLabel")
        self.key_label.pack(side="left", anchor="w")
        self.tag_label = ttk.Label(self._head, text=tag, style="CardTag.TLabel")
        if tag:
            self.tag_label.pack(side="right", anchor="e")

        val_style = "HeroValue.TLabel" if self._is_hero else "Value.TLabel"
        self.value = ttk.Label(self, text="--", style=val_style)
        self.value.pack(anchor="w", pady=(3, 1))
        self.note = ttk.Label(self, text=note, style="CardMuted.TLabel")
        self.note.pack(anchor="w")
        self._color = PALETTE["teal_text"] if self._is_hero else PALETTE["text"]

        for widget in (self, self._accent, self._head, self.key_label,
                       self.tag_label, self.value, self.note):
            widget.bind("<Enter>", self._on_enter, add="+")
            widget.bind("<Leave>", self._on_leave, add="+")

    def _apply_hover(self, hovered):
        if hovered == self._hovered:
            return
        self._hovered = hovered
        try:
            if self._is_hero:
                frame_style = "HeroGlassHover.TFrame" if hovered else "HeroGlass.TFrame"
                val_style = "HeroValueHover.TLabel" if hovered else "HeroValue.TLabel"
            else:
                frame_style = "GlassHover.TFrame" if hovered else "Glass.TFrame"
                val_style = "ValueHover.TLabel" if hovered else "Value.TLabel"
            self.configure(style=frame_style)
            self._head.configure(style="CardHover.TFrame" if hovered else "Card.TFrame")
            self.key_label.configure(style="KeyHover.TLabel" if hovered else "Key.TLabel")
            self.tag_label.configure(style="CardTagHover.TLabel" if hovered else "CardTag.TLabel")
            self.value.configure(style=val_style, foreground=self._color)
            self.note.configure(style="CardHoverMuted.TLabel" if hovered else "CardMuted.TLabel")
        except tk.TclError:
            pass

    def _on_enter(self, _event):
        self._apply_hover(True)

    def _on_leave(self, event):
        try:
            widget = self.winfo_containing(event.x_root, event.y_root)
            while widget is not None:
                if widget is self:
                    return
                widget = widget.master
        except tk.TclError:
            pass
        self._apply_hover(False)

    def set(self, value, note=None, color=None):
        value = str(value)
        if self.value.cget("text") != value:
            self.value.configure(text=value)
        if note is not None and self.note.cget("text") != note:
            self.note.configure(text=str(note))
        color = color or (PALETTE["teal_text"] if self._is_hero else PALETTE["text"])
        if color != self._color:
            self.value.configure(foreground=color)
            self._color = color


class LiquidDock(tk.Frame):
    """Chrono Carbon 底部嵌入式精密快捷工具栏（通栏防遮挡，右侧显示隐私与存储状态）。"""

    def __init__(self, parent, items, status_text="日志脱敏：关闭 · 本地原子存储保护", **kwargs):
        super().__init__(parent, background=PALETTE["dock_bg"], **kwargs)
        self._border_top = tk.Frame(self, height=1, background=PALETTE["border"])
        self._border_top.pack(fill="x", side="top")

        inner = tk.Frame(self, background=PALETTE["dock_bg"], padx=14, pady=5)
        inner.pack(fill="x")
        self._inner = inner

        self._buttons = []
        for idx, (glyph, label, accent_key, cmd) in enumerate(items):
            btn = self._make_item(inner, glyph, label, accent_key, cmd)
            btn.pack(side="left", padx=(0 if idx == 0 else 6, 0))
            self._buttons.append(btn)

        self._status_var = tk.StringVar(value=status_text)
        self._status_label = ttk.Label(inner, textvariable=self._status_var,
                                       style="DockHint.TLabel")
        self._status_label.pack(side="right", padx=(8, 2))

    def set_status(self, text):
        self._status_var.set(str(text))

    def _make_item(self, parent, glyph, label, accent_key, cmd):
        tile = tk.Frame(parent, background=PALETTE["surface"],
                        highlightbackground=PALETTE["border"],
                        highlightthickness=1, cursor="hand2", padx=9, pady=3)
        icon = tk.Label(tile, text=glyph, background=PALETTE["surface"],
                        foreground=PALETTE.get(accent_key, PALETTE["teal_text"]),
                        font=(font_family(), 9, "bold"), cursor="hand2")
        icon.pack(side="left", padx=(0, 4))
        txt = tk.Label(tile, text=label, background=PALETTE["surface"],
                       foreground=PALETTE["text"], font=(font_family(), 9),
                       cursor="hand2")
        txt.pack(side="left")

        def on_enter(_e):
            try:
                tile.configure(background=PALETTE["highlight"],
                               highlightbackground=PALETTE["action"])
                icon.configure(background=PALETTE["highlight"])
                txt.configure(background=PALETTE["highlight"],
                              foreground=PALETTE["teal_text"])
            except tk.TclError:
                pass

        def on_leave(_e):
            try:
                tile.configure(background=PALETTE["surface"],
                               highlightbackground=PALETTE["border"])
                icon.configure(background=PALETTE["surface"])
                txt.configure(background=PALETTE["surface"],
                              foreground=PALETTE["text"])
            except tk.TclError:
                pass

        def on_click(_e):
            if callable(cmd):
                cmd()

        for w in (tile, icon, txt):
            w.bind("<Enter>", on_enter)
            w.bind("<Leave>", on_leave)
            w.bind("<Button-1>", on_click)
        return tile


class LogView(tk.Text):
    LEVELS = list(LEVEL_COLORS.keys())

    def __init__(self, parent, **kwargs):
        self.frame = ttk.Frame(parent)
        mono = mono_font_family(parent)
        super().__init__(self.frame, wrap="word", state="disabled", borderwidth=0,
                         highlightthickness=0, font=(mono, 10), height=18,
                         padx=14, pady=10, spacing1=3, spacing3=3, **kwargs)
        scrollbar = ttk.Scrollbar(self.frame, command=self.yview,
                                  style="Log.Vertical.TScrollbar")
        self.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        self.pack(side="left", fill="both", expand=True)
        self.retheme()
        self._lines = []

    def retheme(self):
        self.configure(background=PALETTE["log_bg"],
                       foreground=PALETTE["log_text"],
                       insertbackground=PALETTE["log_text"])
        for level, color in LEVEL_COLORS.items():
            self.tag_configure("lv-" + level, foreground=color)
        self.tag_configure("ts", foreground=PALETTE["log_ts"])

    def append(self, ts, level, text, mask=False, scroll=True):
        shown = mask_text(text) if mask else text
        self._lines.append("%s  %s" % (ts, shown))
        if len(self._lines) > 3000:
            self._lines.pop(0)
        self.configure(state="normal")
        while int(self.index("end-1c").split(".")[0]) > 1200:
            self.delete("1.0", "2.0")
        self.insert("end", ts + "  ", "ts")
        self.insert("end", shown + "\n", "lv-" + (level if level in self.LEVELS else "info"))
        self.configure(state="disabled")
        if scroll:
            self.see("end")

    def clear(self):
        self._lines.clear()
        self.configure(state="normal")
        self.delete("1.0", "end")
        self.configure(state="disabled")

    def text(self):
        return "\n".join(self._lines)


_MASK_PATTERNS = [
    re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"),          # 手机号
    re.compile(r"(?<!\d)\d{15,18}(?!\d)"),             # 学号 / 证件号
]


def mask_text(text):
    """日志显示脱敏：只影响显示，不影响提交数据。"""
    out = str(text)
    for pattern in _MASK_PATTERNS:
        out = pattern.sub(lambda m: m.group(0)[:2] + "*" * (len(m.group(0)) - 4)
                          + m.group(0)[-2:], out)
    return out
