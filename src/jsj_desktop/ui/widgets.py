# -*- coding: utf-8 -*-
"""通用界面组件：可滚动容器、液态玻璃状态卡、交通灯栏、悬浮 Dock、彩色日志视图。"""
import re
import time
import tkinter as tk
from tkinter import ttk

from .theme import LEVEL_COLORS, PALETTE, font_family, mono_font_family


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

    # 这些是非交互容器/标签，才接管拖拽平移；输入、下拉、复选、按钮等不接管，
    # 避免破坏选择文本、下拉选择、点击等原有交互。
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
    """macOS Liquid Glass 顶部 1px-2px 极光高光光泽条（.specular-line）。"""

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
            # 横向 5 段极光渐变：透明 -> 青 -> 亮白高光 -> 紫 -> 透明
            segments = (
                (0.08, 0.28, p["aurora_cyan"]),
                (0.28, 0.44, p["specular"]),
                (0.44, 0.56, p["glass_highlight"]),
                (0.56, 0.72, p["aurora_purple"]),
                (0.72, 0.92, p["aurora_emerald"]),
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
        super().__init__(parent, width=62, height=20, highlightthickness=0,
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
                (10, "#FF5F56", "#E0443E", "×"),
                (30, "#FFBD2E", "#DEA123", "−"),
                (50, "#27C93F", "#1AAB29", "+"),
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
        if event.x < 20:
            idx = 0
        elif event.x < 40:
            idx = 1
        else:
            idx = 2
        cb = self._callbacks[idx]
        if callable(cb):
            cb()


class StatusCard(ttk.Frame):
    """液态玻璃指标卡片：带顶部极光装饰线与 Hover 悬浮高亮反馈。"""

    def __init__(self, parent, key, note="", accent_key="aurora_cyan"):
        super().__init__(parent, style="Glass.TFrame", padding=(13, 10))
        self._accent_key = accent_key
        self._hovered = False
        self._accent = tk.Frame(self, height=2,
                                background=PALETTE.get(accent_key, PALETTE["aurora_cyan"]))
        self._accent.pack(fill="x", pady=(0, 6))
        self.key_label = ttk.Label(self, text=key, style="Key.TLabel")
        self.key_label.pack(anchor="w")
        self.value = ttk.Label(self, text="--", style="Value.TLabel")
        self.value.pack(anchor="w", pady=(3, 1))
        self.note = ttk.Label(self, text=note, style="CardMuted.TLabel")
        self.note.pack(anchor="w")
        self._color = PALETTE["text"]
        for widget in (self, self._accent, self.key_label, self.value, self.note):
            widget.bind("<Enter>", self._on_enter, add="+")
            widget.bind("<Leave>", self._on_leave, add="+")

    def _apply_hover(self, hovered):
        if hovered == self._hovered:
            return
        self._hovered = hovered
        try:
            self.configure(style="GlassHover.TFrame" if hovered else "Glass.TFrame")
            self.key_label.configure(style="KeyHover.TLabel" if hovered else "Key.TLabel")
            self.value.configure(style="ValueHover.TLabel" if hovered else "Value.TLabel",
                                 foreground=self._color)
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
        color = color or PALETTE["text"]
        if color != self._color:
            self.value.configure(foreground=color)
            self._color = color


class LiquidDock(ttk.Frame):
    """macOS 悬浮液态玻璃快捷 Dock 栏（居中悬浮胶囊 + Hover 高亮反馈）。"""

    def __init__(self, parent, items, **kwargs):
        super().__init__(parent, style="TFrame", **kwargs)
        self._items = list(items)
        self._pill = ttk.Frame(self, style="Dock.TFrame", padding=(14, 5))
        self._pill.pack(anchor="center")
        self._row = ttk.Frame(self._pill, style="DockFill.TFrame")
        self._row.pack(side="left")
        self._tip_var = tk.StringVar(value="快捷操作")
        self._buttons = []
        for idx, (glyph, label, accent, cmd) in enumerate(self._items):
            btn = self._make_item(self._row, glyph, label, accent, cmd)
            btn.pack(side="left", padx=(0 if idx == 0 else 6, 0))
            self._buttons.append(btn)
        sep = tk.Frame(self._pill, width=1, height=22, background=PALETTE["border"])
        sep.pack(side="left", padx=(10, 10), fill="y")
        self._tip = ttk.Label(self._pill, textvariable=self._tip_var,
                              style="DockHint.TLabel", width=16, anchor="w")
        self._tip.pack(side="left")

    def _make_item(self, parent, glyph, label, accent, cmd):
        tile = tk.Frame(parent, background=PALETTE["surface2"],
                        highlightbackground=PALETTE["border"],
                        highlightthickness=1, cursor="hand2", padx=9, pady=4)
        icon = tk.Label(tile, text=glyph, background=PALETTE["surface2"],
                        foreground=accent, font=(font_family(), 10, "bold"),
                        cursor="hand2")
        icon.pack(side="left", padx=(0, 5))
        txt = tk.Label(tile, text=label, background=PALETTE["surface2"],
                       foreground=PALETTE["text"], font=(font_family(), 9, "bold"),
                       cursor="hand2")
        txt.pack(side="left")

        def on_enter(_e):
            try:
                tile.configure(background=PALETTE["highlight"],
                               highlightbackground=accent)
                icon.configure(background=PALETTE["highlight"])
                txt.configure(background=PALETTE["highlight"])
                self._tip_var.set(label)
            except tk.TclError:
                pass

        def on_leave(_e):
            try:
                tile.configure(background=PALETTE["surface2"],
                               highlightbackground=PALETTE["border"])
                icon.configure(background=PALETTE["surface2"])
                txt.configure(background=PALETTE["surface2"])
                self._tip_var.set("快捷操作")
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
                         padx=14, pady=10, spacing1=2, spacing3=2, **kwargs)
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
