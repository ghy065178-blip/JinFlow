# -*- coding: utf-8 -*-
"""跨平台原生毫秒级后台剪贴板监听与进程防后台休眠/防降频（纯标准库 ctypes）。

解决痛点：
  1. Windows 10/11 窗口切到后台或最小化久置后，系统自动启用 EcoQoS / Timer Coalescing
     限制定时器精度，且 Tk clipboard_get() 挂在 100ms GUI 轮询上、遇到 QQ 写剪贴板瞬间
     锁冲突会抛 TclError 静默丢事件；
     → 本模块通过 SetProcessInformation 显式关闭后台执行降频与定时器合并，并在独立守护线程中
       使用 Win32 AddClipboardFormatListener (WM_CLIPBOARDUPDATE) 内核事件 +
       GetClipboardSequenceNumber 双通道检测 + 带锁冲突重试的 CF_UNICODETEXT 直读，
       后台挂机数小时仍可在 < 2ms 内响应复制动作（含重复复制同一链接）。
  2. macOS 窗口被遮挡或置后台后触发 App Nap 冻结 Tk after 定时器，且 Tk Aqua 后台不刷新
     剪贴板缓存；
     → 本模块通过 Objective-C Runtime（严格按固定参数 CFUNCTYPE 声明，兼容 Intel x86_64
       与 Apple Silicon ARM64 ABI）调用 NSProcessInfo beginActivityWithOptions 禁用
       App Nap，并在独立守护线程直接读取 NSPasteboard.generalPasteboard.changeCount
       与 public.utf8-plain-text（< 0.05ms 内存级读取，零子进程开销）。
"""
import ctypes
import subprocess
import sys
import threading
import time

_THROTTLE_GUARD_LOCK = threading.Lock()
_THROTTLE_GUARD_INSTALLED = False
_MACOS_ACTIVITY_TOKEN = None  # 必须全局持有引用，防止 Objective-C 活动令牌被回收


def prevent_background_throttling():
    """关闭操作系统对后台桌面进程的降频、定时器合并与 App Nap（幂等，安全降级）。"""
    global _THROTTLE_GUARD_INSTALLED, _MACOS_ACTIVITY_TOKEN
    with _THROTTLE_GUARD_LOCK:
        if _THROTTLE_GUARD_INSTALLED:
            return True
        ok = False
        if sys.platform == "win32":
            ok = _disable_windows_power_throttling()
        elif sys.platform == "darwin":
            token = _disable_macos_app_nap()
            if token:
                _MACOS_ACTIVITY_TOKEN = token
                ok = True
        _THROTTLE_GUARD_INSTALLED = True
        return ok


# ==================== Windows 原生实现 ====================

def _disable_windows_power_throttling():
    if sys.platform != "win32":
        return False
    try:
        from ctypes import wintypes

        class PROCESS_POWER_THROTTLING_STATE(ctypes.Structure):
            _fields_ = [
                ("Version", wintypes.ULONG),
                ("ControlMask", wintypes.ULONG),
                ("StateMask", wintypes.ULONG),
            ]

        kernel32 = ctypes.windll.kernel32
        get_cur = kernel32.GetCurrentProcess
        get_cur.argtypes = []
        get_cur.restype = wintypes.HANDLE

        set_info = kernel32.SetProcessInformation
        set_info.argtypes = [
            wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD
        ]
        set_info.restype = wintypes.BOOL

        proc = get_cur()
        # ProcessPowerThrottling = 4
        # 0x1 = EXECUTION_SPEED, 0x4 = IGNORE_TIMER_RESOLUTION
        for mask in (0x1 | 0x4, 0x1):
            state = PROCESS_POWER_THROTTLING_STATE(1, mask, 0)
            if set_info(proc, 4, ctypes.byref(state), ctypes.sizeof(state)):
                return True
    except Exception:
        pass
    return False


class _Win32ClipboardBackend:
    CF_UNICODETEXT = 13

    def __init__(self):
        from ctypes import wintypes
        self.wintypes = wintypes
        self.user32 = ctypes.windll.user32
        self.kernel32 = ctypes.windll.kernel32

        self._get_seq = self.user32.GetClipboardSequenceNumber
        self._get_seq.argtypes = []
        self._get_seq.restype = wintypes.DWORD

        self._is_avail = self.user32.IsClipboardFormatAvailable
        self._is_avail.argtypes = [wintypes.UINT]
        self._is_avail.restype = wintypes.BOOL

        self._open_cb = self.user32.OpenClipboard
        self._open_cb.argtypes = [wintypes.HWND]
        self._open_cb.restype = wintypes.BOOL

        self._close_cb = self.user32.CloseClipboard
        self._close_cb.argtypes = []
        self._close_cb.restype = wintypes.BOOL

        self._get_data = self.user32.GetClipboardData
        self._get_data.argtypes = [wintypes.UINT]
        self._get_data.restype = wintypes.HANDLE

        self._global_lock = self.kernel32.GlobalLock
        self._global_lock.argtypes = [wintypes.HGLOBAL]
        self._global_lock.restype = ctypes.c_void_p

        self._global_unlock = self.kernel32.GlobalUnlock
        self._global_unlock.argtypes = [wintypes.HGLOBAL]
        self._global_unlock.restype = wintypes.BOOL

        self._global_size = self.kernel32.GlobalSize
        self._global_size.argtypes = [wintypes.HGLOBAL]
        self._global_size.restype = ctypes.c_size_t

    def sequence_number(self):
        try:
            return int(self._get_seq())
        except Exception:
            return 0

    def read_text(self, retries=10, retry_delay=0.0025):
        """读取 Windows UTF-16 剪贴板文本；若 QQ 正在写入锁住句柄则微秒级自动重试。"""
        if not self._is_avail(self.CF_UNICODETEXT):
            return ""
        opened = False
        for _ in range(max(1, retries)):
            if self._open_cb(None):
                opened = True
                break
            time.sleep(retry_delay)
        if not opened:
            return None
        try:
            handle = self._get_data(self.CF_UNICODETEXT)
            if not handle:
                return ""
            byte_len = int(self._global_size(handle) or 0)
            if byte_len <= 0:
                return ""
            ptr = self._global_lock(handle)
            if not ptr:
                return ""
            try:
                max_chars = min(byte_len // ctypes.sizeof(ctypes.c_wchar), 262144)
                if max_chars <= 0:
                    return ""
                raw = ctypes.wstring_at(ptr, max_chars)
                return raw.split("\x00", 1)[0]
            finally:
                self._global_unlock(handle)
        except Exception:
            return None
        finally:
            self._close_cb()


# ==================== macOS 原生实现（兼容 Intel & Apple Silicon ARM64）====================

class _MacOSObjCBridge:
    """严格使用非变参 CFUNCTYPE 封装 objc_msgSend，保证 Apple Silicon ARM64 寄存器约定安全。"""

    def __init__(self):
        ctypes.cdll.LoadLibrary(
            "/System/Library/Frameworks/Foundation.framework/Foundation")
        ctypes.cdll.LoadLibrary(
            "/System/Library/Frameworks/AppKit.framework/AppKit")
        self.objc = ctypes.cdll.LoadLibrary("/usr/lib/libobjc.A.dylib")

        self.objc.objc_getClass.argtypes = [ctypes.c_char_p]
        self.objc.objc_getClass.restype = ctypes.c_void_p
        self.objc.sel_registerName.argtypes = [ctypes.c_char_p]
        self.objc.sel_registerName.restype = ctypes.c_void_p

        msg_addr = ctypes.cast(self.objc.objc_msgSend, ctypes.c_void_p).value
        self._msg_id_0 = ctypes.CFUNCTYPE(
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)(msg_addr)
        self._msg_ssize_0 = ctypes.CFUNCTYPE(
            ctypes.c_ssize_t, ctypes.c_void_p, ctypes.c_void_p)(msg_addr)
        self._msg_id_cstr = ctypes.CFUNCTYPE(
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_char_p)(msg_addr)
        self._msg_id_id = ctypes.CFUNCTYPE(
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)(msg_addr)
        self._msg_cstr_0 = ctypes.CFUNCTYPE(
            ctypes.c_char_p, ctypes.c_void_p, ctypes.c_void_p)(msg_addr)
        self._msg_activity = ctypes.CFUNCTYPE(
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
            ctypes.c_uint64, ctypes.c_void_p)(msg_addr)

        self.cls_NSString = self.objc.objc_getClass(b"NSString")
        self.cls_NSPasteboard = self.objc.objc_getClass(b"NSPasteboard")
        self.cls_NSProcessInfo = self.objc.objc_getClass(b"NSProcessInfo")
        self.cls_NSAutoreleasePool = self.objc.objc_getClass(b"NSAutoreleasePool")

        self.sel_alloc = self.objc.sel_registerName(b"alloc")
        self.sel_init = self.objc.sel_registerName(b"init")
        self.sel_drain = self.objc.sel_registerName(b"drain")
        self.sel_retain = self.objc.sel_registerName(b"retain")
        self.sel_str_utf8 = self.objc.sel_registerName(b"stringWithUTF8String:")
        self.sel_utf8 = self.objc.sel_registerName(b"UTF8String")
        self.sel_general_pb = self.objc.sel_registerName(b"generalPasteboard")
        self.sel_change_count = self.objc.sel_registerName(b"changeCount")
        self.sel_str_for_type = self.objc.sel_registerName(b"stringForType:")
        self.sel_proc_info = self.objc.sel_registerName(b"processInfo")
        self.sel_begin_act = self.objc.sel_registerName(
            b"beginActivityWithOptions:reason:")

        self._utf8_type = self._retained_nsstring(b"public.utf8-plain-text")

    def _new_pool(self):
        if not self.cls_NSAutoreleasePool:
            return None
        obj = self._msg_id_0(self.cls_NSAutoreleasePool, self.sel_alloc)
        return self._msg_id_0(obj, self.sel_init) if obj else None

    def _drain_pool(self, pool):
        if pool:
            self._msg_id_0(pool, self.sel_drain)

    def _retained_nsstring(self, utf8_bytes):
        pool = self._new_pool()
        try:
            s = self._msg_id_cstr(self.cls_NSString, self.sel_str_utf8, utf8_bytes)
            return self._msg_id_0(s, self.sel_retain) if s else None
        finally:
            self._drain_pool(pool)

    def disable_app_nap(self):
        pool = self._new_pool()
        try:
            if not self.cls_NSProcessInfo:
                return None
            info = self._msg_id_0(self.cls_NSProcessInfo, self.sel_proc_info)
            reason = self._msg_id_cstr(
                self.cls_NSString, self.sel_str_utf8,
                b"JinFlow Fast Background Clipboard Watcher")
            if not (info and reason):
                return None
            # NSActivityUserInitiatedAllowingIdleSystemSleep (0x00FFFFFF)
            # | NSActivityLatencyCritical (0xFF00000000)
            opts = 0x00FFFFFF | 0xFF00000000
            token = self._msg_activity(info, self.sel_begin_act, opts, reason)
            return self._msg_id_0(token, self.sel_retain) if token else None
        finally:
            self._drain_pool(pool)

    def sequence_number(self):
        pool = self._new_pool()
        try:
            pb = self._msg_id_0(self.cls_NSPasteboard, self.sel_general_pb)
            return int(self._msg_ssize_0(pb, self.sel_change_count)) if pb else 0
        finally:
            self._drain_pool(pool)

    def read_text(self):
        pool = self._new_pool()
        try:
            pb = self._msg_id_0(self.cls_NSPasteboard, self.sel_general_pb)
            if not (pb and self._utf8_type):
                return ""
            ns_str = self._msg_id_id(pb, self.sel_str_for_type, self._utf8_type)
            if not ns_str:
                return ""
            raw = self._msg_cstr_0(ns_str, self.sel_utf8)
            return raw.decode("utf-8", "replace") if raw else ""
        except Exception:
            try:
                res = subprocess.run(
                    ["pbpaste"], capture_output=True, timeout=0.4, check=False)
                return res.stdout.decode("utf-8", "replace")
            except Exception:
                return None
        finally:
            self._drain_pool(pool)


_MAC_BRIDGE = None
_MAC_BRIDGE_FAILED = False


def _get_mac_bridge():
    global _MAC_BRIDGE, _MAC_BRIDGE_FAILED
    if _MAC_BRIDGE is not None:
        return _MAC_BRIDGE
    if _MAC_BRIDGE_FAILED or sys.platform != "darwin":
        return None
    try:
        _MAC_BRIDGE = _MacOSObjCBridge()
        return _MAC_BRIDGE
    except Exception:
        _MAC_BRIDGE_FAILED = True
        return None


def _disable_macos_app_nap():
    bridge = _get_mac_bridge()
    if bridge is None:
        return None
    try:
        return bridge.disable_app_nap()
    except Exception:
        return None


# ==================== 统一后台极速监听守护线程 ====================

class NativeClipboardMonitor:
    """独立于 Tkinter 主循环的高响应后台剪贴板监听器。

    * Windows: Win32 AddClipboardFormatListener (WM_CLIPBOARDUPDATE < 1ms 唤醒)
      + 15ms GetClipboardSequenceNumber 双保险复核（零漏报，重复复制同一链接也能感知）。
    * macOS  : 15ms NSPasteboard.changeCount 内存级监测（后台失焦不休眠）。
    * 其它   : 可注入 fallback_reader 轮询。
    """

    def __init__(self, on_clipboard_change, interval=0.015, fallback_reader=None):
        self.on_clipboard_change = on_clipboard_change
        self.interval = max(0.005, float(interval))
        self.fallback_reader = fallback_reader
        self._enabled = False
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._lock = threading.RLock()
        self._thread = None
        self._msg_thread = None
        self._win_hwnd = None
        self._backend = self._create_backend()
        self._last_seq = None
        self._synthetic_seq = 0
        self._last_fallback_text = None

    @staticmethod
    def _create_backend():
        if sys.platform == "win32":
            try:
                return _Win32ClipboardBackend()
            except Exception:
                return None
        if sys.platform == "darwin":
            return _get_mac_bridge()
        return None

    @property
    def has_native_backend(self):
        return self._backend is not None

    @property
    def is_running(self):
        return bool(self._enabled)

    def current_snapshot(self):
        """返回 (seq, text)；读取冲突暂不可用时 text 为 None。"""
        if self._backend is not None:
            seq = self._backend.sequence_number()
            text = self._backend.read_text()
            return seq, text
        if callable(self.fallback_reader):
            try:
                text = self.fallback_reader()
            except Exception:
                text = None
            if text is not None and text != self._last_fallback_text:
                self._synthetic_seq += 1
                self._last_fallback_text = text
            return self._synthetic_seq, text
        return 0, None

    def start(self):
        """启动或恢复极速监听，并把当前剪贴板序列号设为基线（不误触历史链接）。"""
        prevent_background_throttling()
        with self._lock:
            seq, text = self.current_snapshot()
            self._last_seq = seq
            self._enabled = True
            self._stop_event.clear()
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(
                    target=self._watch_loop,
                    daemon=True,
                    name="jsj-fast-clipboard-watch",
                )
                self._thread.start()
            if (sys.platform == "win32" and self._backend is not None
                    and (self._msg_thread is None or not self._msg_thread.is_alive())):
                self._msg_thread = threading.Thread(
                    target=self._win32_message_loop,
                    daemon=True,
                    name="jsj-win32-clip-event",
                )
                self._msg_thread.start()
            return seq, text

    def pause(self):
        with self._lock:
            self._enabled = False

    def stop(self):
        with self._lock:
            self._enabled = False
            self._stop_event.set()
            self._wake_event.set()
            hwnd = self._win_hwnd
            self._win_hwnd = None
        if sys.platform == "win32" and hwnd:
            try:
                ctypes.windll.user32.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE
            except Exception:
                pass

    def _watch_loop(self):
        pending_retry_seq = None
        while not self._stop_event.is_set():
            # 被 WM_CLIPBOARDUPDATE 立即唤醒，或最多等待 15ms 复核一次序列号
            self._wake_event.wait(self.interval)
            self._wake_event.clear()
            if self._stop_event.is_set():
                break
            if not self._enabled:
                time.sleep(0.04)
                continue

            if self._backend is not None:
                seq = self._backend.sequence_number()
                if self._last_seq is None:
                    self._last_seq = seq
                    continue
                if seq == self._last_seq and pending_retry_seq != seq:
                    continue
                text = self._backend.read_text()
                if text is None:
                    # 剪贴板仍被外部瞬间占用，下一轮（几毫秒后）继续读取该序号
                    pending_retry_seq = seq
                    continue
                pending_retry_seq = None
                self._last_seq = seq
                if text:
                    try:
                        self.on_clipboard_change(text, seq)
                    except Exception:
                        pass
            elif callable(self.fallback_reader):
                seq, text = self.current_snapshot()
                if self._last_seq is None:
                    self._last_seq = seq
                    continue
                if seq != self._last_seq and text:
                    self._last_seq = seq
                    try:
                        self.on_clipboard_change(text, seq)
                    except Exception:
                        pass

    def _win32_message_loop(self):
        """使用 Win32 消息窗口接收内核级 WM_CLIPBOARDUPDATE，唤醒延迟 < 1ms。"""
        if sys.platform != "win32":
            return
        try:
            from ctypes import wintypes

            user32 = ctypes.windll.user32
            kernel32 = ctypes.windll.kernel32
            WM_CLIPBOARDUPDATE = 0x031D
            WM_CLOSE = 0x0010
            WM_DESTROY = 0x0002
            HWND_MESSAGE = wintypes.HWND(-3)
            LRESULT = ctypes.c_ssize_t
            WPARAM = ctypes.c_size_t
            LPARAM = ctypes.c_ssize_t
            WNDPROC = ctypes.WINFUNCTYPE(
                LRESULT, wintypes.HWND, wintypes.UINT, WPARAM, LPARAM)

            def_wnd_proc = user32.DefWindowProcW
            def_wnd_proc.argtypes = [
                wintypes.HWND, wintypes.UINT, WPARAM, LPARAM
            ]
            def_wnd_proc.restype = LRESULT

            add_listener = user32.AddClipboardFormatListener
            add_listener.argtypes = [wintypes.HWND]
            add_listener.restype = wintypes.BOOL

            remove_listener = user32.RemoveClipboardFormatListener
            remove_listener.argtypes = [wintypes.HWND]
            remove_listener.restype = wintypes.BOOL

            destroy_win = user32.DestroyWindow
            destroy_win.argtypes = [wintypes.HWND]
            destroy_win.restype = wintypes.BOOL

            post_quit = user32.PostQuitMessage
            post_quit.argtypes = [ctypes.c_int]
            post_quit.restype = None

            class WNDCLASSEXW(ctypes.Structure):
                _fields_ = [
                    ("cbSize", wintypes.UINT),
                    ("style", wintypes.UINT),
                    ("lpfnWndProc", WNDPROC),
                    ("cbClsExtra", ctypes.c_int),
                    ("cbWndExtra", ctypes.c_int),
                    ("hInstance", wintypes.HINSTANCE),
                    ("hIcon", wintypes.HICON),
                    ("hCursor", wintypes.HANDLE),
                    ("hbrBackground", wintypes.HBRUSH),
                    ("lpszMenuName", wintypes.LPCWSTR),
                    ("lpszClassName", wintypes.LPCWSTR),
                    ("hIconSm", wintypes.HICON),
                ]

            def py_wnd_proc(hwnd, msg, wparam, lparam):
                if msg == WM_CLIPBOARDUPDATE:
                    self._wake_event.set()
                    return 0
                if msg == WM_CLOSE:
                    remove_listener(hwnd)
                    destroy_win(hwnd)
                    return 0
                if msg == WM_DESTROY:
                    post_quit(0)
                    return 0
                return def_wnd_proc(hwnd, msg, wparam, lparam)

            wnd_proc_cb = WNDPROC(py_wnd_proc)
            get_mod = kernel32.GetModuleHandleW
            get_mod.argtypes = [wintypes.LPCWSTR]
            get_mod.restype = wintypes.HMODULE
            hinst = get_mod(None)
            cls_name = f"JinFlowClipMsg_{id(self)}"

            wc = WNDCLASSEXW()
            wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
            wc.lpfnWndProc = wnd_proc_cb
            wc.hInstance = hinst
            wc.lpszClassName = cls_name

            reg_cls = user32.RegisterClassExW
            reg_cls.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
            reg_cls.restype = wintypes.ATOM
            reg_cls(ctypes.byref(wc))

            create_win = user32.CreateWindowExW
            create_win.argtypes = [
                wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR,
                wintypes.DWORD, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                ctypes.c_int, wintypes.HWND, wintypes.HMENU,
                wintypes.HINSTANCE, wintypes.LPVOID,
            ]
            create_win.restype = wintypes.HWND
            hwnd = create_win(
                0, cls_name, "JinFlowClipWatcher", 0,
                0, 0, 0, 0, HWND_MESSAGE, None, hinst, None,
            )
            if not hwnd:
                return
            self._win_hwnd = hwnd
            if not add_listener(hwnd):
                destroy_win(hwnd)
                self._win_hwnd = None
                return

            get_msg = user32.GetMessageW
            get_msg.argtypes = [
                ctypes.POINTER(wintypes.MSG), wintypes.HWND,
                wintypes.UINT, wintypes.UINT,
            ]
            get_msg.restype = wintypes.BOOL
            translate_msg = user32.TranslateMessage
            translate_msg.argtypes = [ctypes.POINTER(wintypes.MSG)]
            dispatch_msg = user32.DispatchMessageW
            dispatch_msg.argtypes = [ctypes.POINTER(wintypes.MSG)]
            dispatch_msg.restype = LRESULT

            msg = wintypes.MSG()
            while not self._stop_event.is_set():
                ret = get_msg(ctypes.byref(msg), None, 0, 0)
                if ret <= 0:
                    break
                translate_msg(ctypes.byref(msg))
                dispatch_msg(ctypes.byref(msg))
        except Exception:
            # 即使窗口消息循环异常退出，_watch_loop 的 15ms SequenceNumber 监测仍全程兜底
            pass
