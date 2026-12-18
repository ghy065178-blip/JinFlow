# -*- coding: utf-8 -*-
"""JinFlow v3.0.0 回归测试：OneBot v11（NapCatQQ / LLOneBot）插件、互斥调度、冲刺速度、开机自启与关闭最小化。"""
import base64
import hashlib
import hmac
import json
import os
import plistlib
import queue
import socket
import struct
import sys
import tempfile
import threading
import time
import tkinter as tk
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from jsj_desktop.data import autostart  # noqa: E402
from jsj_desktop.plugins import (  # noqa: E402
    OneBotConfig,
    OneBotPlugin,
    extract_onebot_event_links,
    parse_id_set,
    verify_http_auth,
)
from jsj_desktop.tasks.manager import TaskManager  # noqa: E402
from jsj_desktop.ui.main_window import MainWindow  # noqa: E402
from jsj_desktop.watcher.service import WatcherCoordinator  # noqa: E402


def _make_masked_ws_frame(opcode, payload_bytes, fin=True):
    mask = b"\x12\x34\x56\x78"
    length = len(payload_bytes)
    header = bytearray([(0x80 if fin else 0x00) | (opcode & 0x0F)])
    if length < 126:
        header.append(0x80 | length)
    elif length < 65536:
        header.append(0x80 | 126)
        header.extend(struct.pack("!H", length))
    else:
        header.append(0x80 | 127)
        header.extend(struct.pack("!Q", length))
    masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload_bytes))
    return bytes(header) + mask + masked


def _read_unmasked_ws_frame(sock):
    b1, b2 = sock.recv(2)
    opcode = b1 & 0x0F
    length = b2 & 0x7F
    if length == 126:
        (length,) = struct.unpack("!H", sock.recv(2))
    elif length == 127:
        (length,) = struct.unpack("!Q", sock.recv(8))
    data = b""
    while len(data) < length:
        chunk = sock.recv(length - len(data))
        if not chunk:
            break
        data += chunk
    return opcode, data


class _FakeRegKey:
    def __init__(self, store):
        self.store = store

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class _FakeWinreg:
    HKEY_CURRENT_USER = object()
    KEY_SET_VALUE = 1
    KEY_READ = 2
    REG_SZ = 1

    def __init__(self):
        self.values = {}

    def CreateKeyEx(self, _hive, subkey, _reserved, _access):
        return _FakeRegKey(self.values.setdefault(subkey, {}))

    def OpenKey(self, _hive, subkey, _reserved, _access):
        if subkey not in self.values:
            raise FileNotFoundError(subkey)
        return _FakeRegKey(self.values[subkey])

    def SetValueEx(self, key, name, _reserved, _typ, value):
        key.store[name] = value

    def DeleteValue(self, key, name):
        if name not in key.store:
            raise FileNotFoundError(name)
        del key.store[name]

    def QueryValueEx(self, key, name):
        if name not in key.store:
            raise FileNotFoundError(name)
        return key.store[name], self.REG_SZ


class OneBotExtractionAndFilterTest(unittest.TestCase):
    def test_extracts_plain_cq_json_card_share_and_forward(self):
        # 1) CQ JSON 卡片
        card_json = json.dumps({
            "app": "com.tencent.structmsg",
            "meta": {"news": {"jumpUrl": "https://jsj.top/f/EXAMPLE", "title": "活动报名"}},
        }, ensure_ascii=False)
        cq_escaped = card_json.replace("&", "&amp;").replace(",", "&#44;").replace("[", "&#91;").replace("]", "&#93;")
        ev1 = {"raw_message": f"[CQ:json,data={cq_escaped}]"}
        links1, _ = extract_onebot_event_links(ev1)
        self.assertEqual([x[2] for x in links1], ["https://jsj.top/f/EXAMPLE"])

        # 2) OneBot Array 消息段（json + forward）
        ev2 = {
            "message": [
                {"type": "text", "data": {"text": "快抢："}},
                {"type": "json", "data": {"data": {"meta": {"detail": {"qqdocurl": "https://jsj.top/f/TESTTOKEN"}}}}},
                {
                    "type": "forward",
                    "data": {
                        "content": [
                            {"message": [{"type": "share", "data": {"url": "https://jsj.top/f/demo123", "title": "补充"}}]}
                        ]
                    },
                },
            ]
        }
        links2, _ = extract_onebot_event_links(ev2)
        self.assertEqual(
            [x[2] for x in links2],
            ["https://jsj.top/f/TESTTOKEN", "https://jsj.top/f/demo123"],
        )

    def test_short_url_expansion_when_enabled(self):
        ev = {"raw_message": "点这个短链报名 https://t.cn/A6Demo1"}
        links_off, _ = extract_onebot_event_links(ev, expand_short_url=False)
        self.assertEqual(links_off, [])

        links_on, _ = extract_onebot_event_links(
            ev,
            expand_short_url=True,
            url_expander=lambda u: "https://jsj.top/f/EXAMPLE",
        )
        self.assertEqual([x[2] for x in links_on], ["https://jsj.top/f/EXAMPLE"])

    def test_group_sender_role_keyword_and_dedup_filters(self):
        captured = []
        ignored = []
        plugin = OneBotPlugin(
            on_link_captured=captured.append,
            on_event_ignored=ignored.append,
        )
        cfg = OneBotConfig(
            groups="10001, 10002",
            senders="20001",
            admin_only=True,
            allow_private=False,
            include_keywords="讲座,报名",
            exclude_keywords="测试取消",
            debounce_seconds=5.0,
        )
        plugin.reconfigure(cfg)

        # 不在群白名单 -> 忽略
        plugin.handle_raw_event({
            "post_type": "message",
            "message_type": "group",
            "group_id": 99999,
            "user_id": 20001,
            "sender": {"role": "admin"},
            "raw_message": "讲座 https://jsj.top/f/EXAMPLE",
        })
        self.assertEqual(len(captured), 0)
        self.assertIn("群号", ignored[-1]["reason"])

        # 普通成员且不在发送者白名单 -> 忽略
        plugin.handle_raw_event({
            "post_type": "message",
            "message_type": "group",
            "group_id": 10001,
            "user_id": 30001,
            "sender": {"role": "member"},
            "raw_message": "讲座 https://jsj.top/f/EXAMPLE",
        })
        self.assertEqual(len(captured), 0)
        self.assertIn("群主/管理员", ignored[-1]["reason"])

        # 命中排除关键词 -> 忽略
        plugin.handle_raw_event({
            "post_type": "message",
            "message_type": "group",
            "group_id": 10001,
            "user_id": 20001,
            "sender": {"role": "member"},
            "raw_message": "测试取消 https://jsj.top/f/EXAMPLE",
        })
        self.assertEqual(len(captured), 0)
        self.assertIn("排除关键词", ignored[-1]["reason"])

        # 白名单成员且包含关键词 -> 通过
        plugin.handle_raw_event({
            "post_type": "message",
            "message_type": "group",
            "group_id": 10001,
            "user_id": 20001,
            "sender": {"role": "member"},
            "raw_message": "讲座抢名额 https://jsj.top/f/EXAMPLE",
        })
        self.assertEqual(len(captured), 1)

        # 同一表单冷却期内再次推送 -> 防重忽略
        plugin.handle_raw_event({
            "post_type": "message",
            "message_type": "group",
            "group_id": 10002,
            "user_id": 20002,
            "sender": {"role": "owner"},
            "raw_message": "报名链接 https://jsj.top/f/EXAMPLE",
        })
        self.assertEqual(len(captured), 1)
        self.assertIn("防重", ignored[-1]["reason"])

        # 清空防重缓存后，群管理员推送新消息 -> 可立即再次触发
        plugin.clear_dedup()
        plugin.handle_raw_event({
            "post_type": "message",
            "message_type": "group",
            "group_id": 10002,
            "user_id": 20002,
            "sender": {"role": "owner"},
            "raw_message": "报名链接 https://jsj.top/f/EXAMPLE",
        })
        self.assertEqual(len(captured), 2)
        self.assertEqual(parse_id_set("10001, 10002；10003\n10004"), {"10001", "10002", "10003", "10004"})

    def test_verify_http_auth_variants(self):
        raw = b'{"hello":1}'
        sec = "sec-ok"
        sig = hmac.new(sec.encode("utf-8"), raw, hashlib.sha1).hexdigest()
        self.assertTrue(verify_http_auth(sec, {"X-Signature": f"sha1={sig}"}, "", raw)[0])
        self.assertTrue(verify_http_auth(sec, {"Authorization": f"Bearer {sec}"}, "", raw)[0])
        self.assertTrue(verify_http_auth(sec, {}, f"access_token={sec}", raw)[0])
        self.assertFalse(verify_http_auth(sec, {"Authorization": "Bearer wrong"}, "", raw)[0])


class OneBotNetworkAndDispatchTest(unittest.TestCase):
    def test_http_post_signature_and_health_without_leaking_secret(self):
        captured = []
        plugin = OneBotPlugin(on_link_captured=captured.append)
        res = plugin.start(OneBotConfig(host="127.0.0.1", port=0, secret="sec-demo"))
        self.assertTrue(res["ok"], res)
        self.addCleanup(plugin.stop)
        port = res["port"]

        # 1) Health endpoint must not expose secret
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=2.0) as resp:
            self.assertEqual(resp.status, 200)
            snap = json.loads(resp.read().decode("utf-8"))
        self.assertTrue(snap["running"])
        self.assertNotIn("secret", snap)

        # 2) Unauthorized POST returns 401
        bad_req = urllib.request.Request(
            f"http://127.0.0.1:{port}/onebot/v11/http",
            data=b"{}",
            headers={"Content-Type": "application/json", "Authorization": "Bearer wrong"},
            method="POST",
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(bad_req, timeout=2.0)
        self.assertEqual(ctx.exception.code, 401)
        ctx.exception.close()

        # 3) Signed POST delivers event and triggers callback
        payload = json.dumps({
            "post_type": "message",
            "message_type": "group",
            "self_id": 88888888,
            "group_id": 10001,
            "user_id": 10002,
            "sender": {"nickname": "管理员", "role": "admin"},
            "message": [{"type": "text", "data": {"text": "抢名额 https://jsj.top/f/EXAMPLE"}}],
        }, ensure_ascii=False).encode("utf-8")
        sig = hmac.new(b"sec-demo", payload, hashlib.sha1).hexdigest()
        good_req = urllib.request.Request(
            f"http://127.0.0.1:{port}/onebot/v11/http",
            data=payload,
            headers={
                "Content-Type": "application/json",
                "X-Signature": f"sha1={sig}",
                "User-Agent": "NapCatQQ/4.0",
            },
            method="POST",
        )
        with urllib.request.urlopen(good_req, timeout=2.0) as resp:
            self.assertEqual(resp.status, 200)
        self.assertEqual(len(captured), 1)
        self.assertEqual(captured[0]["form_url"], "https://jsj.top/f/EXAMPLE")
        self.assertEqual(plugin.status_snapshot()["bot_client"], "NapCatQQ")

    def test_reverse_websocket_handshake_ping_pong_and_event_delivery(self):
        captured = []
        plugin = OneBotPlugin(on_link_captured=captured.append)
        res = plugin.start(OneBotConfig(host="127.0.0.1", port=0, secret="ws-sec"))
        self.assertTrue(res["ok"])
        self.addCleanup(plugin.stop)
        port = res["port"]

        key = base64.b64encode(os.urandom(16)).decode("ascii")
        expected_accept = base64.b64encode(
            hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")).digest()
        ).decode("ascii")

        sock = socket.create_connection(("127.0.0.1", port), timeout=3.0)
        try:
            handshake = (
                f"GET /onebot/v11/ws HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{port}\r\n"
                f"Upgrade: websocket\r\n"
                f"Connection: Upgrade\r\n"
                f"Sec-WebSocket-Key: {key}\r\n"
                f"Sec-WebSocket-Version: 13\r\n"
                f"Authorization: Bearer ws-sec\r\n"
                f"X-Self-ID: 88888888\r\n"
                f"\r\n"
            ).encode("ascii")
            sock.sendall(handshake)
            resp = b""
            while b"\r\n\r\n" not in resp:
                resp += sock.recv(4096)
            resp_text = resp.decode("latin1")
            self.assertIn("101 Switching Protocols", resp_text)
            self.assertIn(f"Sec-WebSocket-Accept: {expected_accept}", resp_text)

            # Ping -> Pong
            sock.sendall(_make_masked_ws_frame(0x9, b"hb"))
            op, data = _read_unmasked_ws_frame(sock)
            self.assertEqual(op, 0xA)
            self.assertEqual(data, b"hb")

            # Push group event over WS
            ws_event = json.dumps({
                "post_type": "message",
                "message_type": "group",
                "group_id": 10001,
                "user_id": 10002,
                "raw_message": "https://jsj.top/f/TESTTOKEN",
            }).encode("utf-8")
            sock.sendall(_make_masked_ws_frame(0x1, ws_event))

            deadline = time.monotonic() + 2.0
            while not captured and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertEqual(len(captured), 1)
            self.assertEqual(captured[0]["transport"], "ws")
            self.assertEqual(captured[0]["form_url"], "https://jsj.top/f/TESTTOKEN")

            sock.sendall(_make_masked_ws_frame(0x8, b"\x03\xe8"))
        finally:
            sock.close()

    def test_onebot_http_push_executes_with_rush_speed_params(self):
        with tempfile.TemporaryDirectory() as tmp:
            q = queue.Queue()
            manager = TaskManager(q, data_dir=Path(tmp))
            manager.write_config("t1", "", {"姓名": "<占位>"})
            sample = json.loads((ROOT / "tests" / "fixtures" / "sample_form.json").read_text(encoding="utf-8"))
            published = sample["data"]["publishedForm"]["form"]
            fields = [{
                "api": n["apiCode"],
                "label": n["label"],
                "typename": n["__typename"],
                "required": "presence" in (n.get("validations") or []),
                "multi": n["__typename"] == "Checkboxes",
                "choices": [(c["value"], c["name"]) for c in (n.get("choices") or [])],
            } for n in published["fields"]["nodes"]]
            info = {
                "ok": True,
                "name": "OneBot测试表单",
                "status": "open",
                "captcha": False,
                "open_dt": None,
                "fields": fields,
                "rules": {},
            }

            class FakeEndpoint:
                def __init__(self, base_url="", token=""):
                    self.base_url = base_url
                    self.token = token
                    self.form_url = f"{base_url}/f/{token}"

                def fetch_form(self):
                    return dict(info)

                def close(self):
                    pass

            started_calls = []

            def fake_start(tid, payload, prefetched_form=None, endpoint=None):
                started_calls.append((tid, dict(payload)))
                return {"ok": True}

            coord = WatcherCoordinator(manager, endpoint_factory=FakeEndpoint)
            # Only require 姓名 already satisfied -> mock inspect_form_readiness as ready
            with patch.object(manager, "start", side_effect=fake_start), \
                    patch("jsj_desktop.watcher.service.inspect_form_readiness",
                          return_value={"ready": True, "chosen": {}, "alias_hits": [],
                                        "missing_fields": [], "unsupported_fields": []}):
                done = threading.Event()

                def on_cap(rec):
                    coord.execute_capture(
                        rec["base_url"],
                        rec["token"],
                        rec["form_url"],
                        options={
                            "action": "auto_start",
                            "target": "all_idle",
                            "active_task": "t1",
                            "lead": "-1",
                            "interval": "0.02",
                            "timeout": "18",
                            "source_label": "OneBot v11",
                        },
                    )
                    done.set()

                plugin = OneBotPlugin(on_link_captured=on_cap)
                res = plugin.start(OneBotConfig(host="127.0.0.1", port=0))
                self.assertTrue(res["ok"])
                self.addCleanup(plugin.stop)
                plugin.inject_test_event("https://jsj.top/f/EXAMPLE", via_http=True)
                self.assertTrue(done.wait(3.0))

            self.assertEqual(len(started_calls), 1)
            _tid, payload = started_calls[0]
            self.assertEqual(payload["lead"], "-1")
            self.assertEqual(payload["interval"], "0.02")
            self.assertEqual(payload["timeout"], "18")


class MutualExclusionSystemSettingsGuiTest(unittest.TestCase):
    def test_mutual_exclusion_rush_persistence_and_minimize_on_close(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"JSJ_DATA_DIR": tmp}):
            Path(tmp, "settings.json").write_text(
                json.dumps({
                    "check_update_on_startup": False,
                    "watcher_enabled": True,
                    "onebot_enabled": False,
                    "onebot_port": 0,
                    "watcher_lead": "-2",
                    "watcher_interval": "0.02",
                    "watcher_timeout": "22",
                    "minimize_on_close": True,
                }),
                encoding="utf-8",
            )
            try:
                win = MainWindow(data_dir=Path(tmp))
            except tk.TclError as exc:
                self.skipTest(str(exc))
            destroyed = False
            try:
                win.withdraw()
                # 验证启动时保存的冲刺参数完整保留（不被默认值覆写）
                self.assertEqual(win.lead_var.get(), "-2")
                self.assertEqual(win.interval_var.get(), "0.02")
                self.assertEqual(win.timeout_var.get(), "22")

                # 初始状态：剪贴板监听开启，OneBot 关闭
                self.assertTrue(win._watcher_enabled)
                self.assertFalse(win._onebot_enabled)
                self.assertEqual(str(win.watcher_toggle_btn.cget("state")), "normal")

                # 打开剪贴板监听设置弹窗与 OneBot 插件弹窗
                win._show_watcher()
                win._show_onebot()
                self.assertIsNotNone(win.watcher_window)
                self.assertIsNotNone(win.onebot_window)

                # 开启 OneBot v11 -> 必须自动关闭并禁用剪贴板极速监听
                data = win.manager.settings.load()
                data["onebot_enabled"] = True
                data["onebot_port"] = 0
                win._on_onebot_settings_changed(data, announce=False)

                self.assertTrue(win._onebot_enabled)
                self.assertTrue(win.onebot_plugin.is_running)
                self.assertFalse(win._watcher_enabled)
                self.assertFalse(win.native_clipboard.is_running)
                self.assertEqual(str(win.watcher_toggle_btn.cget("state")), "disabled")
                self.assertEqual(str(win.watcher_window.enabled_cb.cget("state")), "disabled")
                self.assertFalse(win.watcher_window.enabled_var.get())

                # 尝试在 OneBot 开启期间强行点击剪贴板开关 -> 必须被拒绝
                win._toggle_watcher()
                self.assertFalse(win._watcher_enabled)
                self.assertEqual(str(win.watcher_toggle_btn.cget("state")), "disabled")

                # 测试关闭窗口最小化：minimize_on_close=True 时 _on_window_close 调用 iconify，不停止 OneBot
                with patch.object(win, "iconify") as mock_iconify, \
                        patch.object(win, "close") as mock_close:
                    win._on_window_close()
                mock_iconify.assert_called_once()
                mock_close.assert_not_called()
                self.assertTrue(win.onebot_plugin.is_running)

                # 测试关闭 OneBot 后，剪贴板按钮恢复可用（但仍保持关闭态直到用户主动开启）
                data2 = win.manager.settings.load()
                data2["onebot_enabled"] = False
                win.manager.settings.save(data2)
                win._on_onebot_settings_changed(data2, announce=False)
                self.assertFalse(win._onebot_enabled)
                self.assertFalse(win.onebot_plugin.is_running)
                self.assertEqual(str(win.watcher_toggle_btn.cget("state")), "normal")
                self.assertEqual(str(win.watcher_window.enabled_cb.cget("state")), "normal")

                # 主题切换覆盖 onebot_window 不报错
                win._set_header_theme("light")
                win._set_header_theme("dark")
            finally:
                if not destroyed:
                    win.destroy()

    def test_startup_conflict_resolves_to_onebot_only_and_close_when_flag_false(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"JSJ_DATA_DIR": tmp}):
            # 模拟配置文件同时存在两个 True：启动必须强制互斥为仅开 OneBot、禁用剪贴板
            Path(tmp, "settings.json").write_text(
                json.dumps({
                    "check_update_on_startup": False,
                    "watcher_enabled": True,
                    "onebot_enabled": True,
                    "onebot_port": 0,
                    "minimize_on_close": False,
                }),
                encoding="utf-8",
            )
            try:
                win = MainWindow(data_dir=Path(tmp))
            except tk.TclError as exc:
                self.skipTest(str(exc))
            try:
                win.withdraw()
                self.assertTrue(win._onebot_enabled)
                self.assertFalse(win._watcher_enabled)
                self.assertEqual(str(win.watcher_toggle_btn.cget("state")), "disabled")
                self.assertFalse(win.manager.settings.load()["watcher_enabled"])

                # minimize_on_close=False 时 _on_window_close 直接调用 close() 并停止 OneBot
                win._on_window_close()
                self.assertTrue(win._closed)
                self.assertFalse(win.onebot_plugin.is_running)
            except Exception:
                if not getattr(win, "_closed", False):
                    win.destroy()
                raise


class AutostartTest(unittest.TestCase):
    def test_windows_registry_enable_and_disable(self):
        reg = _FakeWinreg()
        res_on = autostart.set_autostart(
            True,
            platform_name="win32",
            frozen=True,
            executable=r"C:\Program Files\JinFlow\JinshujuDesktop.exe",
            reg_module=reg,
        )
        self.assertTrue(res_on["ok"])
        self.assertTrue(autostart.is_autostart_enabled(platform_name="win32", reg_module=reg))
        self.assertIn("JinshujuDesktop.exe", reg.values[autostart.WINDOWS_RUN_KEY][autostart.APP_NAME])

        res_off = autostart.set_autostart(False, platform_name="win32", reg_module=reg)
        self.assertTrue(res_off["ok"])
        self.assertFalse(autostart.is_autostart_enabled(platform_name="win32", reg_module=reg))

    def test_macos_launch_agent_plist_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            app_exe = "/Applications/JinFlow.app/Contents/MacOS/JinshujuDesktop"
            res_on = autostart.set_autostart(
                True,
                platform_name="darwin",
                frozen=True,
                executable=app_exe,
                home=home,
            )
            self.assertTrue(res_on["ok"])
            self.assertTrue(autostart.is_autostart_enabled(platform_name="darwin", home=home))
            plist_file = autostart.macos_plist_path(home=home)
            with open(plist_file, "rb") as fp:
                loaded = plistlib.load(fp)
            self.assertEqual(loaded["Label"], autostart.MACOS_LABEL)
            self.assertEqual(loaded["ProgramArguments"], ["/usr/bin/open", "-a", "/Applications/JinFlow.app"])
            self.assertTrue(loaded["RunAtLoad"])

            res_off = autostart.set_autostart(False, platform_name="darwin", home=home)
            self.assertTrue(res_off["ok"])
            self.assertFalse(plist_file.exists())

    def test_linux_xdg_desktop_entry(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            res_on = autostart.set_autostart(
                True,
                platform_name="linux",
                frozen=False,
                executable="/usr/bin/python3",
                home=home,
            )
            self.assertTrue(res_on["ok"])
            self.assertTrue(autostart.is_autostart_enabled(platform_name="linux", home=home))
            res_off = autostart.set_autostart(False, platform_name="linux", home=home)
            self.assertTrue(res_off["ok"])
            self.assertFalse(autostart.is_autostart_enabled(platform_name="linux", home=home))


if __name__ == "__main__":
    unittest.main()
