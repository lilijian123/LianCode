import json
import os
import tempfile
import threading
import time
import unittest
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PySide6.QtWidgets import QApplication

from liancode.agent import ModelConnection
from liancode.desktop import Desktop
from liancode.storage import Store


class DesktopTest(unittest.TestCase):
    def test_project_switch_and_extension_entries(self):
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory).resolve()
            other = project / "other"
            other.mkdir()
            store = Store(project / "test.db")
            task = store.new_task(str(project), "任务甲")
            store.add_message(task, {"role": "user", "content": "任务甲消息"})
            store.new_task(str(other), "任务乙")
            store.save("skills", "review", {"description": "检查改动", "body": "审阅", "enabled": True})
            window = Desktop(store)
            window.set_project(str(project))
            self.assertIn("任务甲消息", window.chat.toPlainText())
            self.assertTrue(window.instructions.isEnabled())
            window.set_project(str(other))
            self.assertEqual(window.navigation.currentItem().text(0), "任务乙")
            self.assertNotIn("任务甲消息", window.chat.toPlainText())
            window.close()
        app.processEvents()

    def test_window_submit_approves_edit_and_displays_diff(self):
        class Model(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if payload["messages"][-1]["role"] == "tool":
                    delta = {"content": "编辑完成"}
                else:
                    call = {"index": 0, "id": "work", "function": {
                        "name": "write_file",
                        "arguments": json.dumps({"path": "sample.txt", "text": "新内容\n"}),
                    }}
                    delta = {"tool_calls": [call]}
                data = "data: " + json.dumps({"choices": [{"delta": delta}]}) + "\n\ndata: [DONE]\n\n"
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                self.wfile.write(data.encode())

        app = QApplication.instance() or QApplication([])

        def wait_for(predicate):
            until = time.monotonic() + 8
            while time.monotonic() < until:
                app.processEvents()
                if predicate():
                    return
                time.sleep(0.02)
            self.fail("等待桌面执行事件超时")

        with ThreadingHTTPServer(("127.0.0.1", 0), Model) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with tempfile.TemporaryDirectory() as directory, patch("liancode.desktop.keyring.get_password", return_value=None):
                    root = Path(directory)
                    project = root / "project"
                    project.mkdir()
                    other = root / "other"
                    other.mkdir()
                    sample = project / "sample.txt"
                    sample.write_text("已有内容\n", encoding="utf-8")
                    store = Store(root / "data.db")
                    connection = ModelConnection("fixture", f"http://127.0.0.1:{server.server_port}/v1", "fixture")
                    store.save("models", "fixture", asdict(connection))
                    window = Desktop(store)
                    window.set_project(str(other))
                    window.set_project(str(project))
                    self.assertIsNone(window.task)
                    self.assertTrue(window.send.isEnabled())
                    window.task_button.click()
                    self.assertEqual(store.tasks(str(project.resolve())), [])
                    window.prompt.setPlainText("修改 sample.txt")
                    window.send.click()
                    wait_for(lambda: not window.approval_panel.isHidden())
                    first_task = window.task
                    self.assertEqual(store.task_details(first_task)["title"], "修改 sample.txt")
                    window.navigation.setCurrentItem(window.navigation.topLevelItem(0))
                    window.prompt.setPlainText("另一个项目的草稿")
                    self.assertIsNone(window.task)
                    self.assertTrue(window.approval_panel.isHidden())
                    self.assertEqual(window.return_running.text(), "查看待审批对话")
                    window.return_running.click()
                    self.assertEqual(window.task, first_task)
                    self.assertFalse(window.approval_panel.isHidden())
                    self.assertIn("已有内容", sample.read_text(encoding="utf-8"))
                    window.answer(True)
                    wait_for(lambda: not window.active)
                    self.assertEqual(sample.read_text(encoding="utf-8"), "新内容\n")
                    self.assertIn("编辑完成", window.chat.toPlainText())
                    self.assertIn("+新内容", window.review.toPlainText())
                    self.assertEqual(window.checks.toPlainText(), "未运行检查")
                    window.set_project(str(other))
                    self.assertEqual(window.prompt.toPlainText(), "另一个项目的草稿")
                    window.set_project(str(project))
                    self.assertEqual(window.task, first_task)

                    sample.write_text("用户后续修改\n", encoding="utf-8")
                    window.prompt.setPlainText("再次编辑 sample.txt")
                    window.send.click()
                    wait_for(lambda: not window.approval_panel.isHidden())
                    window.stop.click()
                    wait_for(lambda: not window.active)
                    self.assertEqual(window.status.text(), "已停止")
                    self.assertEqual(sample.read_text(encoding="utf-8"), "用户后续修改\n")
                    self.assertIn("无文件变更", window.review.toPlainText())
                    self.assertEqual(len(store.tasks(str(project.resolve()))), 1)
                    window.close()
            finally:
                server.shutdown()
                thread.join()
