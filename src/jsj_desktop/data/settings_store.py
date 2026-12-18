# -*- coding: utf-8 -*-
"""界面偏好与任务元信息的轻量持久化（settings.json）。"""
import json
import os
import threading
import uuid
from pathlib import Path

_LOCK = threading.RLock()

DEFAULTS = {
    "mask_logs": False,          # 日志显示脱敏（仅影响显示，不影响提交数据）
    "auto_scroll": True,
    "auto_reply": True,
    "theme_mode": "system",     # dark / light / system
    "tasks": [],                 # 已创建任务的展示名与绑定的档案 id
    "watcher_enabled": False,    # 剪贴板极速监听开关
    "watcher_action": "auto_start",   # auto_start / fill_only / dry_run
    "watcher_target": "all_idle",     # all_idle（全部空闲任务并行）/ active（当前任务）
    "watcher_smart_match": True,      # 字段标签智能同义匹配
    "watcher_custom_aliases": "",     # 自定义同义词映射（每行一组）
    "watcher_include_keywords": "",   # 包含关键词过滤（逗号分隔，空=不过滤）
    "watcher_exclude_keywords": "",   # 排除关键词过滤（逗号分隔）
    "watcher_sync_profile": True,     # 缺项极速补填的新字段自动写回绑定档案
    "watcher_open_browser_on_captcha": True,  # 验证码表单自动用系统浏览器打开
    "watcher_lead": "-6",             # 冲刺提前量（秒）
    "watcher_interval": "0.05",       # 冲刺提交间隔（秒，控制冲刺速度）
    "watcher_timeout": "40",          # 最长冲刺时长（秒）
    "onebot_enabled": False,          # OneBot v11 协议监听（开启时互斥禁用剪贴板极速监听）
    "onebot_host": "127.0.0.1",       # OneBot v11 本地监听地址
    "onebot_port": 5710,              # OneBot v11 本地监听端口（HTTP POST + 反向 WS）
    "onebot_secret": "",              # 可选 Access Token / Secret
    "onebot_groups": "",              # 群号白名单（逗号分隔，空=所有群）
    "onebot_senders": "",             # 发送者 QQ 白名单（逗号分隔，空=不过滤）
    "onebot_admin_only": False,       # 仅群主/管理员触发（QQ 白名单仍放行）
    "onebot_allow_private": False,    # 允许私聊消息触发
    "onebot_expand_short_url": False, # 尝试展开常见短链接
    "onebot_include_keywords": "",    # OneBot 必须含关键词
    "onebot_exclude_keywords": "",    # OneBot 排除关键词
    "launch_at_startup": False,       # 开机自动启动（Windows / macOS）
    "minimize_on_close": False,       # 关闭窗口退出时最小化（不直接结束进程）
}


class Settings:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def load(self):
        try:
            with open(self.path, "r", encoding="utf-8") as fp:
                data = json.load(fp)
            if isinstance(data, dict):
                out = dict(DEFAULTS)
                out.update(data)
                return out
        except Exception:
            pass
        return dict(DEFAULTS)

    def save(self, data):
        with _LOCK:
            tmp = self.path.with_name(self.path.name + ".tmp-" + uuid.uuid4().hex[:8])
            try:
                with open(tmp, "w", encoding="utf-8") as fp:
                    json.dump(data, fp, ensure_ascii=False, indent=2)
                os.replace(tmp, self.path)
            finally:
                try:
                    if tmp.exists():
                        tmp.unlink()
                except Exception:
                    pass
        return data
