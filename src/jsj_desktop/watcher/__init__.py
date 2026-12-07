# -*- coding: utf-8 -*-
"""剪贴板极速监听与多任务自动抢报编排（纯标准库，跨平台支持 Windows 与 macOS）。"""

from .extractor import (
    ClipboardTracker,
    extract_form_links,
    matches_keyword_filter,
)
from .native_clipboard import (
    NativeClipboardMonitor,
    prevent_background_throttling,
)
from .service import WatcherCoordinator

__all__ = [
    "ClipboardTracker",
    "NativeClipboardMonitor",
    "WatcherCoordinator",
    "extract_form_links",
    "matches_keyword_filter",
    "prevent_background_throttling",
]
