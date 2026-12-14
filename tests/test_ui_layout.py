import os
import tempfile
import time
import unittest
from dataclasses import asdict
from pathlib import Path
from unittest.mock import patch

os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QComboBox, QDialog, QInputDialog, QListWidget, QPlainTextEdit, QPushButton

from liancode.agent import Agent, ModelConnection
from liancode.agent.capabilities import Capabilities
from liancode.collaboration import CronScheduler
from liancode.desktop import Desktop
from liancode.memory.project import save_project_memory
from liancode.storage import Store
from liancode.tools import Tools
from liancode.ui.automation import AutomationDialog


class DesktopLayoutTest(unittest.TestCase):
    def test_project_file_is_read_only_without_disabling_manual_edits(self):
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            project = root / "季报"
            project.mkdir()
            store = Store(root / "session.sqlite")
            store.new_task(str(project), "任务")
            store.save("models", "test", asdict(ModelConnection("test", "https://test.invalid/v1", "test")))
            store.save_memory(str(project), None, "标题", "手动正文", True, False)
            save_project_memory(project, {"kind": "preference", "title": "标题", "body": "文件正文"})
            window = Desktop(store)

            def inspect(dialog):
                entries = dialog.findChild(QListWidget)
                editor = dialog.findChild(QPlainTextEdit)
                actions = {button.text(): button for button in dialog.findChildren(QPushButton)}
                self.assertEqual(entries.count(), 3)
                for index, text, readonly in ((2, "文件正文", True), (1, "手动正文", False)):
                    entries.setCurrentRow(index)
                    self.assertEqual(editor.toPlainText(), text)
                    self.assertEqual(editor.isReadOnly(), readonly)
                    self.assertEqual(actions["保存"].isEnabled(), not readonly)
                    self.assertEqual(actions["删除"].isEnabled(), not readonly)
                editor.setPlainText("改过的正文")
                actions["保存"].click()

            try:
                window.set_project(str(project))
                with patch.object(QDialog, "exec", inspect):
                    window.edit_memory()
                self.assertEqual([row["body"] for row in store.memories(str(project))], ["改过的正文"])
            finally:
                window.close()

    def test_mcp_catalog_can_allow_calls_with_approval(self):
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temporary:
            project = Path(temporary).resolve()
            store = Store(project / "app.sqlite")
            store.new_task(str(project), "任务")
            model = asdict(ModelConnection("local", "https://test.invalid/v1", "test"))
            store.save("models", "local", model)
            alias = "mcp_test_2cf24dba5fb0a30e"
            store.save("mcp", "test", {"enabled": True, "endpoint": "https://test.invalid/mcp", "tools": [
                {"name": "hello", "inputSchema": {"type": "object"}},
            ]})
            window = Desktop(store)
            window.set_project(str(project))

            def choose_permission(dialog):
                permissions = dialog.findChild(QComboBox)
                invoke = next(button for button in dialog.findChildren(QPushButton) if button.text() == "在当前任务调用")
                self.assertFalse(invoke.isEnabled())
                allow = permissions.findData("allow")
                self.assertGreaterEqual(allow, 0)
                permissions.setCurrentIndex(allow)
                self.assertTrue(invoke.isEnabled())

            try:
                with patch.object(QInputDialog, "getItem", return_value=(alias, True)), patch.object(
                    QDialog, "exec", choose_permission,
                ):
                    window.tool_catalog()
                self.assertEqual(store.settings(f"permissions:{project}").get(alias), "allow")
            finally:
                window.close()

    def test_workbench_creates_task_and_schedule_through_controls(self):
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            project = root / "project"
            project.mkdir()
            store = Store(root / "store.db")
            task = store.new_task(str(project), "会话")
            model = ModelConnection("local", "https://test.invalid/v1", "test")
            store.save("models", "local", asdict(model))
            window = Desktop(store)
            window.set_project(str(project))
            event = lambda *_: None
            caps = Capabilities(Agent(store, None), task, project, None, "", Tools(project, None, event, store),
                                event, None, recover=False)
            dialog = AutomationDialog(window, caps)
            dialog.show()
            app.processEvents()

            dialog.tabs.setCurrentIndex(1)
            page = dialog.tabs.currentWidget()
            with patch.object(dialog, "form", return_value=("验证配置", "检查所有环境")):
                next(button for button in page.findChildren(QPushButton) if button.text() == "新建").click()
            self.assertEqual(page.table.item(0, 0).text(), "验证配置")
            self.assertEqual(caps.planning.list()[0]["description"], "检查所有环境")

            dialog.tabs.setCurrentIndex(3)
            page = dialog.tabs.currentWidget()
            with patch.object(dialog, "form", return_value=("日报", "0 9 * * *", "汇报进度", False)):
                next(button for button in page.findChildren(QPushButton) if button.text() == "新建计划").click()
            self.assertEqual(page.table.item(0, 0).text(), "日报")
            self.assertEqual(caps.collaboration.cron.list()[0]["payload"], "汇报进度")
            self.assertEqual(store.settings("cron_connections")[str(task)], "local")
            dialog.close()
            window.close()

    def test_project_rail_and_theme_are_functional(self):
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            project = root / "my-project"
            project.mkdir()
            store = Store(root / "app.sqlite")
            store.new_task(str(project), "任务甲")
            window = Desktop(store)
            window.show()
            app.processEvents()

            project_item = window.navigation.topLevelItem(0)
            self.assertEqual(project_item.data(0, Qt.ItemDataRole.UserRole), (str(project), None))
            window.navigation.setCurrentItem(project_item.child(0))
            self.assertEqual(window.task_title.text(), "任务甲")
            window.tabs.setCurrentIndex(1)
            window.workspace_button.click()
            self.assertEqual(window.tabs.currentIndex(), 0)
            self.assertFalse(window.workspace_button.icon().isNull())
            self.assertLess(window.chat.mapTo(window, window.chat.rect().topLeft()).y(),
                            window.prompt.mapTo(window, window.prompt.rect().topLeft()).y())

            window.set_theme("light")
            light = window.styleSheet()
            window.theme_button.click()
            self.assertEqual(window.resolved_theme, "dark")
            self.assertNotEqual(window.styleSheet(), light)
            self.assertEqual(store.settings("ui")["theme"], "dark")
            window.close()
            restored = Desktop(store)
            self.assertEqual(restored.resolved_theme, "dark")
            restored.close()

    def test_desktop_skips_blocked_scope_and_delivers_due_schedule_to_its_original_task(self):
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            project = root / "project"
            project.mkdir()
            store = Store(root / "app.sqlite")
            blocked = store.new_task(str(project), "上次运行中断的任务")
            task = store.new_task(str(project), "计划任务")
            other = store.new_task(str(project), "前台任务")
            model = asdict(ModelConnection("local", "https://test.invalid/v1", "test"))
            store.save("models", "local", model)
            store.start(blocked, model)
            store.start(task, dict(model, endpoint="https://old.example/v1"))
            blocked_scheduler = CronScheduler(store, blocked)
            interrupted = blocked_scheduler.add("Build", "* * * * *", "上次运行结果未知")
            blocked_scheduler.add(" build ", "* * * * *", "同名任务")
            blocked_scheduler.enqueue()
            with blocked_scheduler.records.change() as records:
                records[interrupted["id"]]["status"] = "running"
            CronScheduler(store, task).add("到点检查", "* * * * *", "查看项目", one_shot=True)
            seen = []

            class AgentFixture:
                def __init__(self, *_):
                    pass

                async def run(self, task_id, _, config, secret, prompt, emit, unattended=False):
                    seen.append((task_id, config.endpoint, unattended))
                    store.add_message(task_id, {"role": "assistant", "content": prompt})
                    return "已完成"

            window = Desktop(store)
            window.set_project(str(project))
            self.assertEqual(window.task, other)
            with patch("liancode.desktop.Agent", AgentFixture), patch("liancode.desktop.keyring.get_password", return_value=None):
                window.run_due_schedule()
                deadline = time.monotonic() + 6
                while window.active and time.monotonic() < deadline:
                    app.processEvents()
                    time.sleep(0.02)
            self.assertFalse(window.active)
            self.assertEqual(window.task, other)
            self.assertEqual(seen, [(task, model["endpoint"], True)])
            self.assertEqual(store.messages(task)[-1]["content"], "计划任务 · 查看项目")
            self.assertEqual([row["status"] for row in blocked_scheduler.list()], ["running", "pending"])
            self.assertEqual(CronScheduler(store, task).list()[0]["status"], "completed")
            window.close()
