# -*- coding: utf-8 -*-
"""表单链接解析、GraphQL 通信与表单结构拉取。

与旧版 auto_submit.py 的第 二/三/四 节逐行等价，仅把模块级全局变量
（BASE_URL / TOKEN / GRAPHQL_URL）改为 Endpoint 实例属性，使多任务可以
各自持有独立端点而逻辑完全一致。
"""
import http.client
import json
import re
import select
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

from .constants import (CHECK_QUERY, CST, DEFAULT_BASE_URL, USER_AGENT)

_URL_RE = re.compile(r"https?://([a-zA-Z0-9.\-]+)/f/([A-Za-z0-9]+)")
_TOKEN_RE = re.compile(r"^[A-Za-z0-9]{4,}$")


def parse_form_url(text):
    """从用户输入解析 (base_url, token, form_url)，无法识别返回 None。

    支持完整链接（任意金数据域名，可带查询参数）或仅输入 token。
    与旧版 parse_form_url 完全一致。
    """
    t = (text or "").strip()
    m = _URL_RE.search(t)
    if m:
        host, token = m.group(1), m.group(2)
        base = f"https://{host}"
        return base, token, f"{base}/f/{token}"
    if _TOKEN_RE.match(t):
        return DEFAULT_BASE_URL, t, f"{DEFAULT_BASE_URL}/f/{t}"
    return None


def _origin_target(url):
    parsed = urllib.parse.urlsplit(str(url or ""))
    scheme = (parsed.scheme or "https").lower()
    host = (parsed.hostname or "").lower()
    port = parsed.port or (443 if scheme == "https" else 80)
    return scheme, host, port


def _parse_http_date(date_str):
    if not date_str:
        return None
    try:
        return datetime.strptime(
            date_str, "%a, %d %b %Y %H:%M:%S %Z"
        ).replace(tzinfo=timezone.utc).timestamp()
    except ValueError:
        return None


class Endpoint:
    """一次任务的表单端点。所有网络请求都经过 post_json，便于测试注入。

    直连无系统代理时自动启用 HTTP/1.1 Keep-Alive TLS 长连接复用，让
    fetch_form 与后续高频 submit_once 共享同一条已握手的连接；检测到系统
    HTTP/HTTPS 代理时自动回退 urllib 以保持代理兼容。
    """

    def __init__(self, base_url=DEFAULT_BASE_URL, token="", keep_alive=True):
        self._conn = None
        self._conn_target = None
        self._active_sock = None
        self._aborted = False
        self._last_used = 0.0
        self._ssl_ctx = None
        self._conn_lock = threading.RLock()
        self.keep_alive = bool(keep_alive)
        self.reused_requests = 0
        self.setup(base_url, token)

    def setup(self, base_url, token):
        new_target = _origin_target(base_url)
        with self._conn_lock:
            if self._conn is not None and self._conn_target != new_target:
                self.close()
        self.base_url = base_url
        self.token = token
        self.form_url = f"{base_url}/f/{token}"
        self.graphql_url = f"{base_url}/graphql/f/{token}"

    def close(self):
        """主动关闭缓存的 Keep-Alive 连接。"""
        self._active_sock = None
        with self._conn_lock:
            conn = self._conn
            self._conn = None
            self._conn_target = None
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass

    def abort(self):
        """无锁标记中断并通知底层 Socket，配合 select 轮询在全平台 40ms 内安全终止阻塞请求。"""
        self._aborted = True
        sock = self._active_sock
        if sock is not None:
            try:
                sock.shutdown(2)
            except Exception:
                pass

    def _wait_readable_or_aborted(self, sock, timeout):
        """等待 Socket 可读或收到停止信号；兼顾正常响应零延迟与 macOS XNU / Windows 毫秒级中断。"""
        if sock is None:
            return
        deadline = time.monotonic() + max(0.05, float(timeout))
        while not self._aborted:
            if hasattr(sock, "pending"):
                try:
                    if sock.pending() > 0:
                        return
                except Exception:
                    return
            rem = deadline - time.monotonic()
            if rem <= 0:
                raise TimeoutError("timed out waiting for response")
            try:
                rlist, _, xlist = select.select(
                    [sock], [], [sock], min(0.04, rem))
                if rlist or xlist:
                    return
            except (OSError, ValueError):
                return
        raise OSError("AbortedByUser")

    def warm_up(self, timeout=4):
        """后台预握手并保活 TLS 连接，使捕获新链接瞬间无需等待 DNS + TCP + TLS 握手。"""
        if self._aborted or not self.keep_alive:
            return False
        parsed = urllib.parse.urlsplit(self.base_url)
        scheme = (parsed.scheme or "https").lower()
        host = parsed.hostname or ""
        if not host or self._has_proxy(scheme):
            return False
        port = parsed.port or (443 if scheme == "https" else 80)
        target = (scheme, host.lower(), port)
        with self._conn_lock:
            if (self._conn is not None and self._conn_target == target
                    and getattr(self._conn, "sock", None) is not None
                    and (time.monotonic() - self._last_used) < 18.0):
                return True
            self.close()
            try:
                conn = self._open_connection(scheme, host, port, timeout)
                conn.connect()
                self._conn = conn
                self._conn_target = target
                self._active_sock = getattr(conn, "sock", None)
                self._last_used = time.monotonic()
                return True
            except Exception:
                self.close()
                return False

    def set_from_link(self, text):
        parsed = parse_form_url(text)
        if parsed is None:
            return False
        self.setup(parsed[0], parsed[1])
        return True

    def _has_proxy(self, scheme):
        try:
            proxies = urllib.request.getproxies() or {}
        except Exception:
            return False
        return bool(proxies.get(scheme) or proxies.get("all"))

    def _open_connection(self, scheme, host, port, timeout):
        if scheme == "https":
            if self._ssl_ctx is None:
                self._ssl_ctx = ssl.create_default_context()
            return http.client.HTTPSConnection(
                host, port, timeout=timeout, context=self._ssl_ctx)
        return http.client.HTTPConnection(host, port, timeout=timeout)

    def _post_keepalive(self, parsed, body, headers, timeout):
        scheme = (parsed.scheme or "https").lower()
        host = parsed.hostname or ""
        port = parsed.port or (443 if scheme == "https" else 80)
        target = (scheme, host.lower(), port)
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"

        with self._conn_lock:
            for attempt in range(2):
                if self._aborted:
                    return -1, {"_network_error": "AbortedByUser()"}, None
                reused = (self._conn is not None and self._conn_target == target)
                conn = self._conn if reused else None
                try:
                    if conn is None:
                        conn = self._open_connection(scheme, host, port, timeout)
                        conn.connect()
                        self._conn = conn
                        self._conn_target = target
                    else:
                        conn.timeout = timeout
                        if getattr(conn, "sock", None) is not None:
                            conn.sock.settimeout(timeout)
                    self._active_sock = getattr(conn, "sock", None)
                    conn.request("POST", path, body=body, headers=headers)
                    self._active_sock = getattr(conn, "sock", None)
                    self._wait_readable_or_aborted(self._active_sock, timeout)
                    resp = conn.getresponse()
                    raw_bytes = resp.read()
                    self._last_used = time.monotonic()
                    status = resp.status
                    date_hdr = resp.getheader("Date")
                    if reused:
                        self.reused_requests += 1
                    if resp.will_close:
                        self.close()
                    raw = raw_bytes.decode("utf-8", "replace")
                    try:
                        return status, json.loads(raw), date_hdr
                    except Exception as parse_err:
                        if status >= 400:
                            return status, {"_raw": raw}, date_hdr
                        self.close()
                        return -1, {"_network_error": repr(parse_err)}, None
                except (http.client.HTTPException, OSError, ssl.SSLError) as err:
                    self.close()
                    if not self._aborted and reused and attempt == 0:
                        continue
                    return -1, {"_network_error": repr(err)}, None
                except Exception as err:
                    self.close()
                    return -1, {"_network_error": repr(err)}, None
        return -1, {"_network_error": "Keep-Alive retry exhausted"}, None

    def _post_urllib(self, body, headers, timeout):
        req = urllib.request.Request(
            self.graphql_url, data=body, method="POST", headers=headers,
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8", "replace")
                return resp.status, json.loads(raw), resp.headers.get("Date")
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", "replace")
            try:
                return e.code, json.loads(raw), e.headers.get("Date")
            except Exception:
                return e.code, {"_raw": raw}, e.headers.get("Date")
        except Exception as e:
            return -1, {"_network_error": repr(e)}, None

    def post_json(self, payload, timeout=15):
        """POST GraphQL，返回 (http_status, data_dict, server_date_str)。"""
        body = json.dumps(payload).encode("utf-8")
        parsed = urllib.parse.urlsplit(self.graphql_url)
        scheme = (parsed.scheme or "https").lower()
        use_keepalive = (
            self.keep_alive
            and scheme in ("http", "https")
            and bool(parsed.hostname)
            and not self._has_proxy(scheme)
        )
        headers = {
            "User-Agent": USER_AGENT,
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Origin": self.base_url,
            "Referer": self.form_url,
            "Connection": "keep-alive" if use_keepalive else "close",
        }
        if use_keepalive:
            return self._post_keepalive(parsed, body, headers, timeout)
        return self._post_urllib(body, headers, timeout)

    def gql(self, query, variables=None, timeout=15):
        return self.post_json({"query": query, "variables": variables or {}}, timeout)

    def fetch_form(self):
        """拉取本次表单结构。

        成功返回 dict(ok=True, fields, rules, name, status, captcha, open_dt,
        server_offset)；失败返回 dict(ok=False, error=说明)。字段/规则结构与旧版完全相同。
        """
        result = {"ok": False, "error": "", "fields": [], "rules": {},
                  "name": "", "status": "", "captcha": False, "open_dt": None,
                  "server_offset": None}

        t0 = time.time()
        status, data, date_str = self.gql(CHECK_QUERY, {"id": self.token})
        t1 = time.time()
        srv_ts = _parse_http_date(date_str)
        if srv_ts is not None:
            result["server_offset"] = srv_ts - (t0 + (t1 - t0) / 2.0)
        if status == -1:
            result["error"] = f"网络请求失败：{data.get('_network_error', '')}"
            return result
        if status != 200 or "data" not in data or not data.get("data"):
            result["error"] = f"表单接口返回异常（HTTP {status}）：" \
                              f"{json.dumps(data, ensure_ascii=False)[:300]}"
            return result

        pf = data["data"]["publishedForm"]
        if not pf:
            result["error"] = "找不到该表单（链接或 token 可能有误，或表单已删除）。"
            return result

        form = pf["form"]
        result["ok"] = True
        result["name"] = form.get("name", "")
        result["status"] = (pf.get("status") or {}).get("key", "")
        result["captcha"] = bool((form.get("setting") or {}).get("enableCaptcha"))

        fields = []
        for n in form["fields"]["nodes"]:
            api = n.get("apiCode")
            typename = n.get("__typename") or n.get("type") or ""
            choices = [(c.get("value"), c.get("name"))
                       for c in (n.get("choices") or [])]
            fields.append({
                "api": api,
                "label": n.get("label") or api,
                "typename": typename,
                "required": "presence" in (n.get("validations") or []),
                "multi": typename == "Checkboxes",
                "choices": choices,
            })
        result["fields"] = fields

        rules = {}
        for r in (form.get("fieldRulesGroupByTarget") or []):
            rules[r["target"]] = r
        result["rules"] = rules

        rule = (pf.get("interceptionSetting") or {}
                ).get("byTimeRangeCloseRule") or {}
        start = rule.get("startTime")
        if start:
            result["open_dt"] = datetime.fromisoformat(start).astimezone(CST)
        return result
