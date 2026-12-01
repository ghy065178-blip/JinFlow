# -*- coding: utf-8 -*-
"""下拉选择框保存、回显、编辑态与滚轮防误改专项回归测试。

重点回归：
  * 选择「培养层次 = 硕士」后滚动左栏（含鼠标滚轮、macOS 触控板、Linux Button-4/5）
    并点击「保存信息」，绝不自动变为「博士」；
  * 全部下拉框（动态单选字段、个人信息档案、目标开放时间来源、缺项补充弹窗）
    的保存、重载、切换档案、编码回显、空值清理与编辑态均保持一致可靠。
"""
import gc
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

try:
    import tkinter as tk
    from jsj_desktop.ui.main_window import MainWindow
    HAS_TK = True
except ImportError:
    tk = None
    MainWindow = None
    HAS_TK = False

from tests.helpers import normalized


def _sample_form():
    fields, rules = normalized()
    return {
        "ok": True,
        "name": "示例活动（合成数据）",
        "status": "not_opened",
        "captcha": False,
        "open_time": "2030-01-01 10:00:00",
        "fields": fields,
        "rules": rules,
    }


@unittest.skipUnless(HAS_TK, "当前 Python 未安装 Tcl/Tk")
class DropdownIntegrityTest(unittest.TestCase):
    def _open_window(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        data_dir = Path(tmp.name)
        self.enterContext(patch.dict(os.environ, {"JSJ_DATA_DIR": tmp.name}))
        (data_dir / "settings.json").write_text(
            json.dumps({"theme_mode": "dark", "check_update_on_startup": False}),
            encoding="utf-8")
        try:
            win = MainWindow(data_dir=data_dir)
        except tk.TclError as exc:
            if "display" in str(exc).lower():
                self.skipTest(str(exc))
            raise
        self.addCleanup(gc.collect)
        self.addCleanup(win.destroy)
        win.form = _sample_form()
        win.link_var.set("https://jsj.top/f/EXAMPLE")
        win._render_form_info()
        win._render_fields()
        win.update()
        return win, data_dir

    def test_degree_level_stays_master_after_wheel_scroll_and_save(self):
        win, data_dir = self._open_window()
        degree = win.field_widgets["field_3"]
        grade = win.field_widgets["field_4"]
        cls = win.field_widgets["field_5"]

        # 所有动态单选字段均为 readonly，避免手误修改破坏选项匹配
        for item in (degree, grade, cls):
            self.assertEqual(str(item["widget"].cget("state")), "readonly")

        # 选中「硕士」与「2024级」「甲班」
        degree["var"].set("硕士")
        win._on_field_combobox_selected(degree["widget"])
        grade["var"].set("2024级")
        win._on_field_combobox_selected(grade["widget"])
        cls["var"].set("甲班")
        win._on_field_combobox_selected(cls["widget"])
        win.field_widgets["field_1"]["var"].set("<姓名占位>")
        win.field_widgets["field_2"]["var"].set("<学号占位>")
        win.field_widgets["field_6"]["var"].set("<电话占位>")
        win.update()

        # 在「培养层次」下拉框上方模拟多平台向下滚动（原根因会立即从硕士变为博士）
        cb = degree["widget"]
        tags = cb.bindtags()
        self.assertLess(tags.index(win.left_scroll._wheel_tag), tags.index("TCombobox"))
        for event_kwargs in (
            {"sequence": "<MouseWheel>", "delta": -1},
            {"sequence": "<MouseWheel>", "delta": -120},
            {"sequence": "<Button-5>"},
        ):
            cb.event_generate(**event_kwargs)
        win.update()
        self.assertEqual(degree["var"].get(), "硕士")
        self.assertEqual(cb.current(), 0)

        # 保存后磁盘 JSON、内存 cfg 和重新载入均保持「硕士」
        self.assertTrue(win._save_config(silent=True))
        saved = json.loads((data_dir / "tasks" / "t1" / "报名信息.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["培养层次"], "硕士")
        self.assertEqual(saved["年级"], "2024级")
        self.assertEqual(saved["班级"], "甲班")

        win._reload_config()
        win.update()
        self.assertEqual(degree["var"].get(), "硕士")
        self.assertEqual(cb.current(), 0)
        self.assertEqual(grade["var"].get(), "2024级")
        self.assertEqual(cls["var"].get(), "甲班")

    def test_profile_and_time_mode_comboboxes_ignore_wheel_scroll(self):
        win, _ = self._open_window()
        win.manager.profiles.add("硕士档案", {"培养层次": "硕士", "年级": "2024级", "班级": "甲班"})
        win.manager.profiles.add("博士档案", {"培养层次": "博士", "年级": "2025级"})
        win._load_profiles()
        win._select_profile(win.profile_ids[0])
        win._apply_profile()
        win._set_time_mode("1")
        win.update()

        # 滚轮经过档案下拉框与时间来源下拉框时，不应自动切换档案或时间模式
        for cb in (win.profile_sel, win.time_mode_cb):
            cb.event_generate("<MouseWheel>", delta=-120)
            cb.event_generate("<MouseWheel>", delta=-1)
        win.update()

        self.assertEqual(win._selected_profile_id(), win.profile_ids[0])
        self.assertEqual(win.field_widgets["field_3"]["var"].get(), "硕士")
        self.assertEqual(win.time_mode_var.get(), "1")
        self.assertEqual(win.time_mode_cb.current(), 0)

    def test_load_values_clears_missing_fields_and_normalizes_codes_without_auto_change(self):
        win, _ = self._open_window()
        # 先填一组值
        win.field_widgets["field_3"]["var"].set("硕士")
        win.field_widgets["field_4"]["var"].set("2024级")
        win.field_widgets["field_5"]["var"].set("甲班")

        # 切换到不含「班级」的配置时，旧「班级」必须清空，且编码/带空格的值正常回显
        win.cfg = {"培养层次": "A1", "年级": " 2025级 "}
        win._load_values()
        self.assertEqual(win.field_widgets["field_3"]["var"].get(), "硕士")
        self.assertEqual(win.field_widgets["field_3"]["widget"].current(), 0)
        self.assertEqual(win.field_widgets["field_4"]["var"].get(), "2025级")
        self.assertEqual(win.field_widgets["field_5"]["var"].get(), "")

        # 未知旧值原样回显，绝不自动改成「硕士」或「博士」
        win.cfg = {"培养层次": "历史未知选项"}
        win._load_values()
        self.assertEqual(win.field_widgets["field_3"]["var"].get(), "历史未知选项")
        self.assertEqual(win.field_widgets["field_3"]["widget"].current(), -1)

    def test_question_dialog_respects_default_single_choice_and_blocks_wheel(self):
        win, _ = self._open_window()
        req = {
            "id": "q1",
            "kind": "single",
            "label": "培养层次",
            "required": True,
            "choices": [["A1", "硕士"], ["A2", "博士"]],
            "default": "A2",
        }
        win._show_question("t1", req)
        dlg = win._question_dialog
        self.assertIsNotNone(dlg)
        cbs = [w for w in dlg.winfo_children() if w.winfo_class() == "TCombobox"]
        self.assertEqual(len(cbs), 1)
        cb = cbs[0]
        self.assertEqual(cb.get(), "博士")
        self.assertEqual(cb.current(), 1)
        # 弹窗内下拉框同样禁止滚轮误改
        cb.event_generate("<MouseWheel>", delta=120)
        win.update()
        self.assertEqual(cb.get(), "博士")
        dlg.destroy()
        win._question_dialog = None


if __name__ == "__main__":
    unittest.main()
