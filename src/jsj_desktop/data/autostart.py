# -*- coding: utf-8 -*-
"""跨平台开机自启管理（纯标准库：Windows 注册表 / macOS LaunchAgents / Linux XDG）。"""
from pathlib import Path, PurePosixPath, PureWindowsPath
import plistlib
import sys

APP_NAME = "JinFlow"
MACOS_LABEL = "cn.jinflow.desktop"
WINDOWS_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def _quote_cmd(part):
    s = str(part)
    if " " in s or "\t" in s or not s.startswith('"'):
        return f'"{s}"'
    return s


def build_launch_spec(platform_name=None, frozen=None, executable=None):
    """生成当前平台开机自启命令（Windows/Linux 返回字符串，macOS 返回参数列表）。"""
    plat = platform_name or sys.platform
    is_frozen = bool(getattr(sys, "frozen", False)) if frozen is None else bool(frozen)
    raw_exe = executable or sys.executable

    if plat == "win32":
        exe = PureWindowsPath(raw_exe)
        if is_frozen:
            return f'"{exe}"'
        pyw = exe.with_name("pythonw.exe")
        py = pyw if Path(str(pyw)).is_file() else exe
        return f'"{py}" -m jsj_desktop'

    if plat == "darwin":
        exe = PurePosixPath(str(raw_exe).replace("\\", "/"))
        if is_frozen and len(exe.parents) > 2:
            app_bundle = exe.parents[2]
            if app_bundle.suffix.lower() == ".app" and exe.parent.name == "MacOS":
                return ["/usr/bin/open", "-a", str(app_bundle)]
        if is_frozen:
            return [str(exe)]
        return [str(exe), "-m", "jsj_desktop"]

    exe = PurePosixPath(str(raw_exe).replace("\\", "/"))
    if is_frozen:
        return f'"{exe}"'
    return f'"{exe}" -m jsj_desktop'


def macos_plist_path(home=None):
    base = Path(home) if home is not None else Path.home()
    return base / "Library" / "LaunchAgents" / f"{MACOS_LABEL}.plist"


def linux_desktop_path(home=None):
    base = Path(home) if home is not None else Path.home()
    return base / ".config" / "autostart" / "jinflow.desktop"


def set_autostart(enabled, platform_name=None, frozen=None, executable=None,
                  home=None, reg_module=None):
    """启用或取消系统开机自启，返回状态字典 {ok, enabled, location, command, error}。"""
    plat = platform_name or sys.platform
    enabled = bool(enabled)
    spec = build_launch_spec(plat, frozen=frozen, executable=executable)
    cmd_text = " ".join(spec) if isinstance(spec, list) else str(spec)

    try:
        if plat == "win32":
            if reg_module is None:
                import winreg as reg_module
            location = rf"HKCU\{WINDOWS_RUN_KEY}\{APP_NAME}"
            if enabled:
                with reg_module.CreateKeyEx(
                    reg_module.HKEY_CURRENT_USER, WINDOWS_RUN_KEY, 0,
                    reg_module.KEY_SET_VALUE,
                ) as key:
                    reg_module.SetValueEx(key, APP_NAME, 0, reg_module.REG_SZ, cmd_text)
            else:
                try:
                    with reg_module.OpenKey(
                        reg_module.HKEY_CURRENT_USER, WINDOWS_RUN_KEY, 0,
                        reg_module.KEY_SET_VALUE,
                    ) as key:
                        reg_module.DeleteValue(key, APP_NAME)
                except FileNotFoundError:
                    pass
            return {
                "ok": True,
                "enabled": enabled,
                "location": location,
                "command": cmd_text,
                "error": "",
            }

        if plat == "darwin":
            plist_path = macos_plist_path(home=home)
            if enabled:
                plist_path.parent.mkdir(parents=True, exist_ok=True)
                payload = {
                    "Label": MACOS_LABEL,
                    "ProgramArguments": list(spec) if isinstance(spec, list) else [str(spec)],
                    "RunAtLoad": True,
                    "KeepAlive": False,
                    "ProcessType": "Interactive",
                }
                with open(plist_path, "wb") as fp:
                    plistlib.dump(payload, fp, fmt=plistlib.FMT_XML, sort_keys=False)
            else:
                try:
                    plist_path.unlink(missing_ok=True)
                except FileNotFoundError:
                    pass
            return {
                "ok": True,
                "enabled": enabled,
                "location": str(plist_path),
                "command": cmd_text,
                "error": "",
            }

        desktop_path = linux_desktop_path(home=home)
        if enabled:
            desktop_path.parent.mkdir(parents=True, exist_ok=True)
            content = (
                "[Desktop Entry]\n"
                "Type=Application\n"
                f"Name={APP_NAME}\n"
                f"Exec={cmd_text}\n"
                "Terminal=false\n"
                "X-GNOME-Autostart-enabled=true\n"
            )
            desktop_path.write_text(content, encoding="utf-8")
        else:
            desktop_path.unlink(missing_ok=True)
        return {
            "ok": True,
            "enabled": enabled,
            "location": str(desktop_path),
            "command": cmd_text,
            "error": "",
        }
    except Exception as exc:
        return {
            "ok": False,
            "enabled": False,
            "location": "",
            "command": cmd_text,
            "error": str(exc),
        }


def is_autostart_enabled(platform_name=None, home=None, reg_module=None):
    """查询系统当前是否已配置开机自启。"""
    plat = platform_name or sys.platform
    try:
        if plat == "win32":
            if reg_module is None:
                import winreg as reg_module
            with reg_module.OpenKey(
                reg_module.HKEY_CURRENT_USER, WINDOWS_RUN_KEY, 0,
                reg_module.KEY_READ,
            ) as key:
                val, _typ = reg_module.QueryValueEx(key, APP_NAME)
                return bool(str(val or "").strip())
        if plat == "darwin":
            return macos_plist_path(home=home).is_file()
        return linux_desktop_path(home=home).is_file()
    except Exception:
        return False
