# -*- coding: utf-8 -*-
"""OneBot v11 协议本地控制插件（适配 NapCatQQ / LLOneBot / go-cqhttp 等客户端）。

核心能力（100% Python 标准库实现，零第三方依赖）：
  1. 双模本地实时接收：同时在同一端口提供 HTTP POST 上报（`/onebot/v11/http` 与 `/`）
     以及 RFC 6455 反向 WebSocket（`/onebot/v11/ws`）；
  2. 鉴权校验：支持 OneBot v11 HMAC-SHA1 `X-Signature`（sha1=...）、
     `Authorization: Bearer <token>` 与 URL 查询参数 `?access_token=<token>`；
  3. 富媒体与卡片消息解析：支持纯文本、`raw_message`、OneBot 数组消息段
     （text / json QQ 卡片与小程序 / share 分享 / xml / markdown / forward 合并转发）
     以及 CQ 码转义还原，并支持可选常见短链接 302 重定向展开；
  4. 精准防误触过滤：群号白名单、发送者 QQ 白名单、仅群主/管理员开关、
     私聊开关、包含/排除关键词过滤、运行中表单去重与冷却防重。
"""
import base64
from collections import OrderedDict
from dataclasses import dataclass
import hashlib
import hmac
import html
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import re
import socket
import socketserver
import ssl
import struct
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from ..watcher.extractor import extract_form_links, matches_keyword_filter

ONEBOT_DEFAULT_HOST = "127.0.0.1"
ONEBOT_DEFAULT_PORT = 5710
_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
_MAX_PAYLOAD_BYTES = 2 * 1024 * 1024

_ID_SPLIT_RE = re.compile(r"[,，;；\s]+")
_CQ_CODE_RE = re.compile(r"\[CQ:([a-zA-Z0-9_\-]+)(?:,([^\]]*))?\]")
_SHORT_URL_RE = re.compile(
    r"https?://(?:t\.cn|url\.cn|dwz\.cn|b23\.tv|c\.tb\.cn|sourl\.cn|suo\.im|"
    r"tinyurl\.com|jinshuju\.net|jsj\.top)/[A-Za-z0-9_\-/?=&.%]+",
    re.IGNORECASE,
)


def parse_id_set(raw):
    """将逗号/换行/空格分隔的群号或 QQ 号字符串解析为集合。"""
    if not raw:
        return set()
    return {
        part.strip()
        for part in _ID_SPLIT_RE.split(str(raw))
        if part.strip()
    }


def _unescape_cq_text(text):
    if not text:
        return ""
    s = str(text)
    s = (s.replace("&#44;", ",")
          .replace("&#91;", "[")
          .replace("&#93;", "]")
          .replace("&amp;", "&"))
    return html.unescape(s)


def _clamp_port(raw, fallback=ONEBOT_DEFAULT_PORT):
    try:
        port = int(str(raw).strip())
    except (TypeError, ValueError):
        return int(fallback)
    if port == 0:
        return 0
    if 1 <= port <= 65535:
        return port
    return int(fallback)


@dataclass
class OneBotConfig:
    host: str = ONEBOT_DEFAULT_HOST
    port: int = ONEBOT_DEFAULT_PORT
    secret: str = ""
    groups: str = ""
    senders: str = ""
    admin_only: bool = False
    allow_private: bool = False
    expand_short_url: bool = False
    include_keywords: str = ""
    exclude_keywords: str = ""
    debounce_seconds: float = 3.0

    @classmethod
    def from_settings(cls, data):
        d = dict(data or {})
        host = str(d.get("onebot_host") or ONEBOT_DEFAULT_HOST).strip() or ONEBOT_DEFAULT_HOST
        return cls(
            host=host,
            port=_clamp_port(d.get("onebot_port", ONEBOT_DEFAULT_PORT)),
            secret=str(d.get("onebot_secret") or "").strip(),
            groups=str(d.get("onebot_groups") or "").strip(),
            senders=str(d.get("onebot_senders") or "").strip(),
            admin_only=bool(d.get("onebot_admin_only", False)),
            allow_private=bool(d.get("onebot_allow_private", False)),
            expand_short_url=bool(d.get("onebot_expand_short_url", False)),
            include_keywords=str(d.get("onebot_include_keywords") or "").strip(),
            exclude_keywords=str(d.get("onebot_exclude_keywords") or "").strip(),
        )

    @property
    def http_endpoint(self):
        return f"http://{self.host}:{self.port}/onebot/v11/http"

    @property
    def ws_endpoint(self):
        return f"ws://{self.host}:{self.port}/onebot/v11/ws"


def verify_http_auth(secret, headers, query_string="", raw_body=b""):
    """验证 OneBot v11 HTTP POST / WebSocket 握手鉴权。"""
    sec = str(secret or "").strip()
    if not sec:
        return True, ""

    norm_headers = {str(k).lower(): str(v) for k, v in (headers or {}).items()}
    sig = norm_headers.get("x-signature", "").strip()
    if sig.lower().startswith("sha1="):
        expected = hmac.new(
            sec.encode("utf-8"),
            raw_body if isinstance(raw_body, (bytes, bytearray)) else b"",
            hashlib.sha1,
        ).hexdigest()
        if hmac.compare_digest(sig[5:].strip().lower(), expected.lower()):
            return True, ""

    auth = norm_headers.get("authorization", "").strip()
    if auth:
        token = auth
        low = auth.lower()
        if low.startswith("bearer "):
            token = auth[7:].strip()
        elif low.startswith("token "):
            token = auth[6:].strip()
        if hmac.compare_digest(token, sec):
            return True, ""

    if query_string:
        qs = urllib.parse.parse_qs(query_string, keep_blank_values=False)
        for cand in qs.get("access_token", ()):
            if hmac.compare_digest(str(cand).strip(), sec):
                return True, ""

    return False, "鉴权失败（X-Signature 或 Access Token 不匹配）"


def _collect_strings_from_json_value(obj, out):
    if isinstance(obj, str):
        if obj.strip():
            out.append(obj)
    elif isinstance(obj, dict):
        # 优先提取常见跳转链接字段，保证顺序靠前
        for pri in ("jumpUrl", "qqdocurl", "url", "pcJumpUrl", "androidJumpUrl", "link"):
            if pri in obj and isinstance(obj[pri], str) and obj[pri].strip():
                out.append(obj[pri])
        for k, v in obj.items():
            if k not in ("jumpUrl", "qqdocurl", "url", "pcJumpUrl", "androidJumpUrl", "link"):
                _collect_strings_from_json_value(v, out)
    elif isinstance(obj, list):
        for item in obj:
            _collect_strings_from_json_value(item, out)


def _extract_json_card_texts(raw_json_str, out):
    cleaned = _unescape_cq_text(raw_json_str).strip()
    if not cleaned:
        return
    out.append(cleaned)
    try:
        parsed = json.loads(cleaned)
        _collect_strings_from_json_value(parsed, out)
    except Exception:
        pass


def _collect_from_cq_string(text, out):
    unescaped = _unescape_cq_text(text)
    out.append(unescaped)
    for m in _CQ_CODE_RE.finditer(str(text or "")):
        cq_type = (m.group(1) or "").lower()
        params = m.group(2) or ""
        if not params:
            continue
        kv = {}
        for part in params.split(","):
            if "=" in part:
                k, v = part.split("=", 1)
                kv[k.strip()] = _unescape_cq_text(v)
        if cq_type == "json" and kv.get("data"):
            _extract_json_card_texts(kv["data"], out)
        elif cq_type in ("share", "url", "xml", "rich"):
            for key in ("url", "jumpUrl", "data", "title", "content"):
                if kv.get(key):
                    out.append(kv[key])


def _collect_from_segments(segments, out, depth=0):
    if depth > 3 or not isinstance(segments, list):
        return
    for seg in segments:
        if isinstance(seg, str):
            _collect_from_cq_string(seg, out)
            continue
        if not isinstance(seg, dict):
            continue
        seg_type = str(seg.get("type") or "").lower()
        data = seg.get("data")
        if not isinstance(data, dict):
            continue
        if seg_type == "text":
            if data.get("text"):
                out.append(str(data["text"]))
        elif seg_type == "json":
            raw_data = data.get("data")
            if isinstance(raw_data, (dict, list)):
                _collect_strings_from_json_value(raw_data, out)
            elif raw_data:
                _extract_json_card_texts(str(raw_data), out)
        elif seg_type == "share":
            for key in ("url", "title", "content"):
                if data.get(key):
                    out.append(str(data[key]))
        elif seg_type in ("xml", "rich"):
            for key in ("data", "content", "url"):
                if data.get(key):
                    out.append(_unescape_cq_text(str(data[key])))
        elif seg_type == "markdown":
            if data.get("content"):
                out.append(str(data["content"]))
        elif seg_type == "forward":
            nested = data.get("content")
            if isinstance(nested, list):
                for node in nested[:20]:
                    if isinstance(node, dict):
                        _collect_from_segments(
                            node.get("message") or node.get("content"),
                            out,
                            depth=depth + 1,
                        )
        else:
            for key in ("text", "url", "content", "title"):
                val = data.get(key)
                if isinstance(val, str) and val.strip():
                    out.append(val)


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _default_url_expander(url, max_hops=3, timeout=1.8):
    cur = str(url or "").strip()
    if not cur.startswith(("http://", "https://")):
        return cur
    opener = urllib.request.build_opener(_NoRedirectHandler)
    for _ in range(max_hops):
        req = urllib.request.Request(
            cur,
            method="HEAD",
            headers={"User-Agent": "JinFlow/3.0"},
        )
        try:
            with opener.open(req, timeout=timeout) as resp:
                loc = resp.headers.get("Location")
                if not loc:
                    return resp.geturl() or cur
                cur = urllib.parse.urljoin(cur, loc)
        except urllib.error.HTTPError as exc:
            if exc.code in (301, 302, 303, 307, 308):
                loc = exc.headers.get("Location") if exc.headers else ""
                if loc:
                    cur = urllib.parse.urljoin(cur, loc)
                    continue
            return cur
        except Exception:
            return cur
    return cur


def extract_onebot_event_links(event, expand_short_url=False, url_expander=None):
    """从 OneBot v11 消息事件提取所有金数据链接及拼接后的待过滤文本。"""
    if not isinstance(event, dict):
        return [], ""

    chunks = []
    raw_msg = event.get("raw_message")
    if isinstance(raw_msg, str) and raw_msg.strip():
        _collect_from_cq_string(raw_msg, chunks)

    msg = event.get("message")
    if isinstance(msg, str) and msg.strip():
        _collect_from_cq_string(msg, chunks)
    elif isinstance(msg, list):
        _collect_from_segments(msg, chunks)

    alt = event.get("message_alt") or event.get("content")
    if isinstance(alt, str) and alt.strip():
        _collect_from_cq_string(alt, chunks)

    combined = "\n".join(c for c in chunks if c)
    links = extract_form_links(combined)

    if not links and expand_short_url and combined:
        expander = url_expander or _default_url_expander
        short_cands = []
        seen_urls = set()
        for m in _SHORT_URL_RE.finditer(combined):
            u = m.group(0).rstrip(".,;!?)]}\"'")
            if u not in seen_urls:
                seen_urls.add(u)
                short_cands.append(u)
                if len(short_cands) >= 3:
                    break
        expanded_parts = []
        for u in short_cands:
            try:
                resolved = expander(u)
                if resolved and resolved != u:
                    expanded_parts.append(str(resolved))
            except Exception:
                pass
        if expanded_parts:
            combined = combined + "\n" + "\n".join(expanded_parts)
            links = extract_form_links(combined)

    return links, combined


class _OneBotHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, server_address, handler_cls, plugin):
        self.plugin = plugin
        super().__init__(server_address, handler_cls)

    def handle_error(self, request, client_address):
        exc = sys.exc_info()[1] if "sys" in globals() else None
        if isinstance(exc, (ConnectionAbortedError, ConnectionResetError, BrokenPipeError, EOFError)):
            return
        super().handle_error(request, client_address)


def _recv_exact(sock, n):
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise EOFError("WebSocket connection closed")
        buf.extend(chunk)
    return bytes(buf)


def _send_ws_frame(sock, opcode, payload=b""):
    data = payload if isinstance(payload, (bytes, bytearray)) else bytes(payload)
    length = len(data)
    header = bytearray([0x80 | (opcode & 0x0F)])
    if length < 126:
        header.append(length)
    elif length < 65536:
        header.append(126)
        header.extend(struct.pack("!H", length))
    else:
        header.append(127)
        header.extend(struct.pack("!Q", length))
    sock.sendall(bytes(header) + data)


def _read_ws_frame(sock, max_len=_MAX_PAYLOAD_BYTES):
    b1, b2 = _recv_exact(sock, 2)
    fin = bool(b1 & 0x80)
    opcode = b1 & 0x0F
    masked = bool(b2 & 0x80)
    length = b2 & 0x7F
    if length == 126:
        (length,) = struct.unpack("!H", _recv_exact(sock, 2))
    elif length == 127:
        (length,) = struct.unpack("!Q", _recv_exact(sock, 8))
    if length > max_len:
        raise ValueError("WebSocket frame too large")
    mask_key = _recv_exact(sock, 4) if masked else None
    payload = _recv_exact(sock, length) if length else b""
    if masked and mask_key and payload:
        payload = bytes(b ^ mask_key[i % 4] for i, b in enumerate(payload))
    return fin, opcode, payload


def _make_request_handler():
    class _OneBotHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            return

        def _send_json(self, code, obj):
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            plugin = self.server.plugin
            parsed = urllib.parse.urlsplit(self.path)
            upgrade = (self.headers.get("Upgrade") or "").strip().lower()
            ws_key = (self.headers.get("Sec-WebSocket-Key") or "").strip()

            if upgrade == "websocket" and ws_key:
                ok, err = verify_http_auth(
                    plugin.config.secret, self.headers, parsed.query, b"")
                if not ok:
                    self._send_json(401, {"status": "failed", "retcode": 1403, "message": err})
                    return
                accept_raw = hashlib.sha1((ws_key + _WS_GUID).encode("ascii")).digest()
                accept_b64 = base64.b64encode(accept_raw).decode("ascii")
                self.send_response(101, "Switching Protocols")
                self.send_header("Upgrade", "websocket")
                self.send_header("Connection", "Upgrade")
                self.send_header("Sec-WebSocket-Accept", accept_b64)
                self.end_headers()
                self._serve_websocket(plugin)
                return

            if parsed.path in ("/", "/health", "/status", "/onebot/v11/health"):
                self._send_json(200, plugin.status_snapshot())
                return

            self._send_json(404, {"status": "failed", "message": "Not Found"})

        def _serve_websocket(self, plugin):
            conn = self.connection
            headers_dict = {k.lower(): v for k, v in self.headers.items()}
            plugin._register_ws_client(conn, headers_dict)
            conn.settimeout(1.0)
            fragments = []
            frag_opcode = None
            try:
                while not plugin._stop_event.is_set():
                    try:
                        fin, opcode, payload = _read_ws_frame(conn)
                    except socket.timeout:
                        continue
                    except (EOFError, OSError, ValueError):
                        break

                    if opcode == 0x8:  # close
                        try:
                            _send_ws_frame(conn, 0x8, payload[:2])
                        except OSError:
                            pass
                        break
                    if opcode == 0x9:  # ping -> pong
                        try:
                            _send_ws_frame(conn, 0xA, payload)
                        except OSError:
                            break
                        continue
                    if opcode == 0xA:  # pong
                        continue

                    if opcode in (0x1, 0x2):
                        if fin:
                            data = payload
                        else:
                            frag_opcode = opcode
                            fragments = [payload]
                            continue
                    elif opcode == 0x0:
                        if frag_opcode is None:
                            continue
                        fragments.append(payload)
                        if not fin:
                            continue
                        data = b"".join(fragments)
                        fragments = []
                        frag_opcode = None
                    else:
                        continue

                    try:
                        event = json.loads(data.decode("utf-8"))
                    except Exception:
                        continue
                    if isinstance(event, dict):
                        plugin.handle_raw_event(
                            event, transport="ws", headers=headers_dict)
            finally:
                plugin._unregister_ws_client(conn)

        def do_POST(self):
            plugin = self.server.plugin
            parsed = urllib.parse.urlsplit(self.path)
            if parsed.path not in ("/", "/onebot/v11/http", "/onebot", "/event"):
                self._send_json(404, {"status": "failed", "message": "Unknown endpoint"})
                return

            try:
                length = int(self.headers.get("Content-Length") or "0")
            except ValueError:
                self._send_json(400, {"status": "failed", "message": "Invalid Content-Length"})
                return
            if length < 0 or length > _MAX_PAYLOAD_BYTES:
                self._send_json(413, {"status": "failed", "message": "Payload too large"})
                return

            raw_body = self.rfile.read(length) if length > 0 else b""
            ok, err = verify_http_auth(
                plugin.config.secret, self.headers, parsed.query, raw_body)
            if not ok:
                self._send_json(401, {"status": "failed", "retcode": 1403, "message": err})
                return

            try:
                payload = json.loads(raw_body.decode("utf-8")) if raw_body else {}
            except Exception:
                self._send_json(400, {"status": "failed", "message": "Invalid JSON body"})
                return

            if isinstance(payload, dict):
                plugin.handle_raw_event(
                    payload,
                    transport="http",
                    headers={k.lower(): v for k, v in self.headers.items()},
                )
            self._send_json(200, {"status": "ok", "retcode": 0})

    return _OneBotHandler


class OneBotPlugin:
    """OneBot v11 协议监听与独立控制插件。"""

    def __init__(self, on_link_captured=None, on_event_ignored=None,
                 on_status_change=None, active_tokens_provider=None,
                 url_expander=None):
        self.on_link_captured = on_link_captured
        self.on_event_ignored = on_event_ignored
        self.on_status_change = on_status_change
        self.active_tokens_provider = active_tokens_provider
        self.url_expander = url_expander

        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._config = OneBotConfig()
        self._server = None
        self._thread = None
        self._bound_port = 0
        self._started_at = 0.0
        self._last_error = ""
        self._ws_clients = set()
        self._self_id = ""
        self._bot_client = ""
        self._last_heartbeat_ts = 0.0
        self._seen_tokens = OrderedDict()
        self._events = []

    @property
    def config(self):
        with self._lock:
            return self._config

    @property
    def is_running(self):
        with self._lock:
            return self._server is not None

    @property
    def bound_port(self):
        with self._lock:
            return self._bound_port or self._config.port

    def start(self, config=None):
        """启动本地 OneBot v11 HTTP POST + 反向 WebSocket 服务。"""
        with self._lock:
            cfg = config if isinstance(config, OneBotConfig) else OneBotConfig.from_settings(config)
            if self._server is not None:
                self.stop()
            self._config = cfg
            self._stop_event.clear()
            self._last_error = ""
            handler_cls = _make_request_handler()
            try:
                srv = _OneBotHTTPServer((cfg.host, cfg.port), handler_cls, self)
            except OSError as exc:
                self._last_error = f"端口 {cfg.port} 启动失败：{exc}"
                return {"ok": False, "error": self._last_error}

            self._server = srv
            self._bound_port = int(srv.server_address[1])
            self._config.port = self._bound_port
            self._started_at = time.time()
            t = threading.Thread(
                target=srv.serve_forever,
                kwargs={"poll_interval": 0.25},
                daemon=True,
                name="jsj-onebot-v11",
            )
            self._thread = t
            t.start()
        self._notify_status()
        return {
            "ok": True,
            "host": cfg.host,
            "port": self._bound_port,
            "http_endpoint": self._config.http_endpoint,
            "ws_endpoint": self._config.ws_endpoint,
        }

    def stop(self):
        """停止 OneBot v11 本地服务并断开所有反向 WebSocket 客户端。"""
        with self._lock:
            self._stop_event.set()
            srv = self._server
            thread = self._thread
            ws_clients = list(self._ws_clients)
            self._ws_clients.clear()
            self._server = None
            self._thread = None
            self._bound_port = 0

        for sock in ws_clients:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass

        if srv is not None:
            try:
                srv.shutdown()
            except Exception:
                pass
            try:
                srv.server_close()
            except Exception:
                pass
        if thread is not None and thread.is_alive():
            thread.join(timeout=1.5)
        self._notify_status()

    def reconfigure(self, config):
        """更新配置：若监听地址/端口改变则重启服务，否则热更新过滤与鉴权规则。"""
        cfg = config if isinstance(config, OneBotConfig) else OneBotConfig.from_settings(config)
        with self._lock:
            running = self._server is not None
            same_addr = (cfg.host == self._config.host and cfg.port == self._bound_port)
            if not running:
                self._config = cfg
                return {"ok": True, "restarted": False}
            if same_addr:
                self._config = cfg
                self._notify_status()
                return {"ok": True, "restarted": False}
        res = self.start(cfg)
        if res.get("ok"):
            res["restarted"] = True
        return res

    def _register_ws_client(self, conn, headers):
        with self._lock:
            self._ws_clients.add(conn)
            self._capture_client_meta(None, headers)
        self._notify_status()

    def _unregister_ws_client(self, conn):
        with self._lock:
            self._ws_clients.discard(conn)
        self._notify_status()

    def _capture_client_meta(self, event, headers):
        if isinstance(headers, dict):
            ua = str(headers.get("user-agent") or "").strip()
            self_hdr = str(headers.get("x-self-id") or "").strip()
            if self_hdr:
                self._self_id = self_hdr
            if ua and not self._bot_client:
                low = ua.lower()
                if "napcat" in low:
                    self._bot_client = "NapCatQQ"
                elif "llonebot" in low or "lucky" in low:
                    self._bot_client = "LLOneBot"
                elif "lagrange" in low:
                    self._bot_client = "Lagrange"
                else:
                    self._bot_client = ua[:36]
        if isinstance(event, dict) and event.get("self_id"):
            self._self_id = str(event.get("self_id"))

    def _notify_status(self):
        if callable(self.on_status_change):
            try:
                self.on_status_change(self.status_snapshot())
            except Exception:
                pass

    def status_snapshot(self):
        with self._lock:
            return {
                "running": self._server is not None,
                "host": self._config.host,
                "port": self._bound_port or self._config.port,
                "http_endpoint": self._config.http_endpoint,
                "ws_endpoint": self._config.ws_endpoint,
                "ws_clients": len(self._ws_clients),
                "self_id": self._self_id,
                "bot_client": self._bot_client,
                "last_heartbeat_ts": self._last_heartbeat_ts,
                "event_count": len(self._events),
                "seen_count": len(self._seen_tokens),
                "last_error": self._last_error,
            }

    def recent_events(self):
        with self._lock:
            return list(self._events)

    def clear_events(self):
        with self._lock:
            self._events.clear()
        self._notify_status()

    def clear_dedup(self):
        with self._lock:
            self._seen_tokens.clear()
        self._notify_status()

    def _record_event(self, entry):
        with self._lock:
            self._events.insert(0, dict(entry))
            if len(self._events) > 100:
                del self._events[100:]

    def _mark_seen(self, token, ts=None):
        tok = str(token or "").strip()
        if not tok:
            return
        with self._lock:
            self._seen_tokens[tok] = time.monotonic() if ts is None else float(ts)
            self._seen_tokens.move_to_end(tok)
            while len(self._seen_tokens) > 256:
                self._seen_tokens.popitem(last=False)

    def _check_sender_and_scope(self, cfg, event):
        msg_type = str(event.get("message_type") or "group").lower()
        group_id = str(event.get("group_id") or "").strip()
        user_id = str(event.get("user_id") or "").strip()
        sender = event.get("sender") if isinstance(event.get("sender"), dict) else {}
        role = str(sender.get("role") or "").lower()

        if msg_type == "private":
            if not cfg.allow_private:
                return False, "未开启私聊消息触发"
        elif msg_type == "group":
            allowed_groups = parse_id_set(cfg.groups)
            if allowed_groups and group_id not in allowed_groups:
                return False, f"群号 {group_id or '-'} 不在白名单"
        else:
            return False, f"暂不处理消息类型 {msg_type}"

        allowed_senders = parse_id_set(cfg.senders)
        if msg_type == "group":
            if cfg.admin_only and allowed_senders:
                if user_id not in allowed_senders and role not in ("owner", "admin"):
                    return False, f"发送者 {user_id or '-'} 非群主/管理员且不在白名单"
            elif cfg.admin_only:
                if role not in ("owner", "admin"):
                    return False, f"发送者 {user_id or '-'} 非群主/管理员"
            elif allowed_senders and user_id not in allowed_senders:
                return False, f"发送者 {user_id or '-'} 不在白名单"
        elif allowed_senders and user_id not in allowed_senders:
            return False, f"私聊发送者 {user_id or '-'} 不在白名单"

        return True, ""

    def handle_raw_event(self, event, transport="http", headers=None):
        """解析并过滤一条 OneBot v11 事件，返回处理结果列表。"""
        if not isinstance(event, dict):
            return []

        with self._lock:
            self._capture_client_meta(event, headers)
            cfg = self._config

        post_type = str(event.get("post_type") or "message").lower()
        if post_type == "meta_event":
            with self._lock:
                self._last_heartbeat_ts = time.time()
            self._notify_status()
            return []

        if post_type != "message":
            return []

        links, combined_text = extract_onebot_event_links(
            event,
            expand_short_url=cfg.expand_short_url,
            url_expander=self.url_expander,
        )
        if not links:
            return []

        ts = time.strftime("%H:%M:%S")
        msg_type = str(event.get("message_type") or "group").lower()
        group_id = str(event.get("group_id") or "").strip()
        user_id = str(event.get("user_id") or "").strip()
        sender = event.get("sender") if isinstance(event.get("sender"), dict) else {}
        sender_name = str(sender.get("card") or sender.get("nickname") or user_id or "QQ").strip()
        role = str(sender.get("role") or "").lower()
        source_desc = (
            f"群 {group_id or '-'} · {sender_name}"
            if msg_type == "group"
            else f"私聊 · {sender_name}"
        )

        scope_ok, scope_reason = self._check_sender_and_scope(cfg, event)
        kw_ok, kw_reason = matches_keyword_filter(
            combined_text,
            include_keywords=cfg.include_keywords,
            exclude_keywords=cfg.exclude_keywords,
        )
        active_tokens = set()
        if callable(self.active_tokens_provider):
            try:
                active_tokens = set(self.active_tokens_provider() or ())
            except Exception:
                active_tokens = set()

        now = time.monotonic()
        records = []
        for base_url, token, form_url in links:
            rec = {
                "ts": ts,
                "transport": transport,
                "message_type": msg_type,
                "group_id": group_id,
                "user_id": user_id,
                "sender_name": sender_name,
                "role": role,
                "source_desc": source_desc,
                "base_url": base_url,
                "token": token,
                "form_url": form_url,
                "accepted": False,
                "reason": "",
            }
            if not scope_ok:
                rec["reason"] = scope_reason
            elif not kw_ok:
                rec["reason"] = kw_reason
            elif token in active_tokens:
                rec["reason"] = "该表单正在运行中，已自动跳过"
            else:
                with self._lock:
                    last_ts = self._seen_tokens.get(token)
                if last_ts and (now - last_ts) < cfg.debounce_seconds:
                    rec["reason"] = "短时间内已触发过该表单（防重冷却中）"
                else:
                    self._mark_seen(token, ts=now)
                    rec["accepted"] = True

            self._record_event(rec)
            records.append(rec)
            if rec["accepted"]:
                if callable(self.on_link_captured):
                    try:
                        self.on_link_captured(rec)
                    except Exception:
                        pass
            else:
                if callable(self.on_event_ignored):
                    try:
                        self.on_event_ignored(rec)
                    except Exception:
                        pass

        self._notify_status()
        return records

    def inject_test_event(self, form_url="https://jsj.top/f/EXAMPLE",
                          group_id="10001", user_id="10002",
                          role="admin", text=None, via_http=True):
        """发送一条本地模拟 OneBot v11 群消息测试（端到端验证解析/过滤/开抢链路）。"""
        body_text = text or f"【模拟测试通知】请大家及时填写报名表 {form_url}"
        payload = {
            "post_type": "message",
            "message_type": "group",
            "self_id": 88888888,
            "user_id": int(user_id) if str(user_id).isdigit() else 10002,
            "group_id": int(group_id) if str(group_id).isdigit() else 10001,
            "sender": {
                "user_id": int(user_id) if str(user_id).isdigit() else 10002,
                "nickname": "模拟管理员",
                "role": role,
            },
            "raw_message": body_text,
            "message": [{"type": "text", "data": {"text": body_text}}],
        }
        with self._lock:
            running = self._server is not None
            host = self._config.host
            port = self._bound_port or self._config.port
            secret = self._config.secret

        if via_http and running:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers = {
                "Content-Type": "application/json; charset=utf-8",
                "User-Agent": "NapCatQQ-LocalTest/1.0",
                "X-Self-ID": "88888888",
            }
            if secret:
                sig = hmac.new(secret.encode("utf-8"), raw, hashlib.sha1).hexdigest()
                headers["X-Signature"] = f"sha1={sig}"
            req = urllib.request.Request(
                f"http://{host}:{port}/onebot/v11/http",
                data=raw,
                headers=headers,
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=3.0) as resp:
                return {"ok": resp.status == 200, "via": "http", "status": resp.status}

        records = self.handle_raw_event(
            payload, transport="mock", headers={"user-agent": "NapCatQQ-LocalTest/1.0"})
        return {"ok": True, "via": "direct", "records": records}
