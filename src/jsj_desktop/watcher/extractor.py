# -*- coding: utf-8 -*-
"""从 QQ 群复制文本中提取金数据表单链接、关键词过滤与基于系统剪贴板序列号的防抖去重。

注意：与手动输入框的 parse_form_url 不同，剪贴板监听绝不把裸字母数字（如学号、
验证码、普通英文单词）当作表单 token，仅匹配明确包含 `<域名>/f/<token>` 的链接，
彻底杜绝日常复制粘贴误触发。
"""
from collections import OrderedDict
import re
import time

# 清理 QQ / 微信富文本复制可能夹带的零宽不可见字符，避免截断域名或 token
_ZERO_WIDTH_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060\ufeff]")

# 1) 标准带协议链接：支持 jsj.top、*.jinshuju.net/com/cn 及企业自定义域名
_FULL_FORM_URL_RE = re.compile(
    r"https?://([a-zA-Z0-9.\-]+)/f/([A-Za-z0-9]{4,})"
)

# 2) 无协议前缀的金数据官方域名短写（如群消息直接发 jsj.top/f/xxxxx）
_BARE_JSJ_URL_RE = re.compile(
    r"(?<![A-Za-z0-9.\-:/])"
    r"((?:[a-zA-Z0-9\-]+\.)*(?:jsj\.top|jinshuju\.(?:net|com|cn)))"
    r"/f/([A-Za-z0-9]{4,})",
    re.IGNORECASE,
)

_KEYWORD_SPLIT_RE = re.compile(r"[,，;；\r\n]+")


def extract_form_links(text):
    """从任意群聊天文本中按出现顺序提取全部 [(base_url, token, form_url), ...]。

    同一段文本中重复出现的相同 token 自动合并。
    """
    raw = _ZERO_WIDTH_RE.sub("", str(text or ""))
    if "/f/" not in raw:
        return []

    matches = []
    for m in _FULL_FORM_URL_RE.finditer(raw):
        matches.append((m.start(), m.group(1), m.group(2)))
    for m in _BARE_JSJ_URL_RE.finditer(raw):
        matches.append((m.start(), m.group(1), m.group(2)))

    matches.sort(key=lambda item: item[0])
    seen = set()
    results = []
    for _pos, host, token in matches:
        if token in seen:
            continue
        seen.add(token)
        clean_host = host.strip().lower()
        base = f"https://{clean_host}"
        results.append((base, token, f"{base}/f/{token}"))
    return results


def _split_keywords(raw):
    if not raw:
        return []
    return [part.strip() for part in _KEYWORD_SPLIT_RE.split(str(raw))
            if part.strip()]


def matches_keyword_filter(text, include_keywords="", exclude_keywords=""):
    """检查剪贴板原文是否通过关键词包含/排除过滤。返回 (ok, reason)。"""
    haystack = _ZERO_WIDTH_RE.sub("", str(text or "")).lower()
    for kw in _split_keywords(exclude_keywords):
        if kw.lower() in haystack:
            return False, f"命中排除关键词「{kw}」"
    includes = _split_keywords(include_keywords)
    if includes and not any(kw.lower() in haystack for kw in includes):
        return False, "未包含指定触发关键词"
    return True, ""


class ClipboardTracker:
    """剪贴板变更与防抖去重状态机。

    支持两种驱动方式：
      * poll_event(raw_text, seq=...)：由原生剪贴板序列号驱动。开启前基线不触发；
        开启后只要用户新执行了复制操作（seq 递增），哪怕复制的是相同链接，只要该表单
        当前未在运行中且超过 1.2s 连按防抖，就会立即再次响应，彻底解决「二次复制无反应」。
      * poll_text(raw_text)：纯文本轮询兼容接口（会话级严格去重）。
    """

    def __init__(self, max_seen=256):
        self.max_seen = max(16, int(max_seen))
        self._last_text = None
        self._last_seq = None
        self._seen_tokens = OrderedDict()

    @property
    def seen_count(self):
        return len(self._seen_tokens)

    def seen_tokens(self):
        return list(self._seen_tokens.keys())

    def seed(self, initial_text, seq=None):
        """将开启监听瞬间剪贴板里已有的旧内容标记为基线，防止开启瞬间误触历史链接。"""
        text = str(initial_text or "")
        self._last_text = text
        if seq is not None:
            self._last_seq = seq
        for _base, token, _url in extract_form_links(text):
            # 基线写入 0 时间戳，使后续若通过 seq 感知到用户主动重新复制时不会被 1.2s 防抖拦住
            self._seen_tokens[token] = 0.0

    def mark_seen(self, token, ts=None):
        tok = str(token or "").strip()
        if not tok:
            return
        self._seen_tokens[tok] = time.monotonic() if ts is None else float(ts)
        self._seen_tokens.move_to_end(tok)
        while len(self._seen_tokens) > self.max_seen:
            self._seen_tokens.popitem(last=False)

    def unmark_seen(self, token):
        self._seen_tokens.pop(str(token or "").strip(), None)

    def clear_seen(self, current_text=None):
        """清空已捕获去重缓存；保留当前剪贴板快照，直到下次新复制才触发。"""
        self._seen_tokens.clear()
        if current_text is not None:
            self._last_text = str(current_text)

    def poll_event(self, raw_text, seq=None, include_keywords="",
                   exclude_keywords="", active_tokens=None,
                   debounce_seconds=1.2):
        """处理一次原生剪贴板变更事件（支持重复复制同一链接时智能重触发）。"""
        text = str(raw_text or "")
        if seq is not None:
            if self._last_seq == seq:
                return []
            self._last_seq = seq
        else:
            if self._last_text is None:
                self.seed(text)
                return []
            if text == self._last_text:
                return []
        self._last_text = text
        if "/f/" not in text:
            return []

        links = extract_form_links(text)
        if not links:
            return []

        ok, reason = matches_keyword_filter(
            text,
            include_keywords=include_keywords,
            exclude_keywords=exclude_keywords,
        )
        running_set = set(active_tokens or ())
        now = time.monotonic()
        events = []
        for base_url, token, form_url in links:
            if not ok:
                events.append({
                    "accepted": False,
                    "reason": reason,
                    "base_url": base_url,
                    "token": token,
                    "form_url": form_url,
                })
                continue
            if token in running_set:
                events.append({
                    "accepted": False,
                    "reason": "该表单当前正在抢报运行中，无需重复启动",
                    "base_url": base_url,
                    "token": token,
                    "form_url": form_url,
                })
                continue
            last_ts = self._seen_tokens.get(token)
            if last_ts and (now - last_ts) < debounce_seconds:
                events.append({
                    "accepted": False,
                    "reason": "刚刚已触发该链接（1秒防连按保护）",
                    "base_url": base_url,
                    "token": token,
                    "form_url": form_url,
                })
                continue
            self.mark_seen(token, ts=now)
            events.append({
                "accepted": True,
                "reason": "",
                "base_url": base_url,
                "token": token,
                "form_url": form_url,
            })
        return events

    def poll_text(self, raw_text, include_keywords="", exclude_keywords=""):
        """纯文本轮询模式（无系统序列号时的会话级严格防重接口）。"""
        text = str(raw_text or "")
        if self._last_text is None:
            self.seed(text)
            return []
        if text == self._last_text:
            return []
        self._last_text = text
        if "/f/" not in text:
            return []

        links = extract_form_links(text)
        if not links:
            return []

        ok, reason = matches_keyword_filter(
            text,
            include_keywords=include_keywords,
            exclude_keywords=exclude_keywords,
        )
        events = []
        for base_url, token, form_url in links:
            if not ok:
                events.append({
                    "accepted": False,
                    "reason": reason,
                    "base_url": base_url,
                    "token": token,
                    "form_url": form_url,
                })
                continue
            if token in self._seen_tokens:
                events.append({
                    "accepted": False,
                    "reason": "该表单已在本次会话触发过（防重复开抢）",
                    "base_url": base_url,
                    "token": token,
                    "form_url": form_url,
                })
                continue
            self.mark_seen(token)
            events.append({
                "accepted": True,
                "reason": "",
                "base_url": base_url,
                "token": token,
                "form_url": form_url,
            })
        return events
