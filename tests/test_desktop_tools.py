import tempfile
import unittest
from pathlib import Path

from liancode.storage import Store


class DesktopToolsTests(unittest.TestCase):
    def setUp(self):
        from liancode.agent.desktop_tools import desktop_tools_operation

        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.project = str(Path(directory.name).resolve())
        self.store = Store(Path(self.project) / "test.db")
        self.task = self.store.new_task(self.project, "工具与自动化")
        self.operation = desktop_tools_operation

    def request(self, op, **values):
        return self.operation(self.store, op, {"project": self.project, "task": self.task, **values})

    def test_tool_catalog_reads_real_schema_and_persists_enabled_and_permission(self):
        def read_tool():
            return next(row for row in self.request("tool_catalog")["tools"] if row["name"] == "read_file")

        tool = read_tool()
        self.assertEqual(tool["parameters"]["required"], ["path"])
        self.assertTrue(tool["enabled"])
        self.assertTrue(self.request("tool_setting", name="read_file", enabled=False)["ok"])
        self.assertTrue(self.request("tool_setting", name="read_file", permission="ask")["ok"])
        self.assertFalse(read_tool()["enabled"])
        self.assertEqual(read_tool()["permission"], "ask")
        self.assertTrue(self.request("tool_setting", name="read_file", permission="")["ok"])
        self.assertEqual(self.store.settings(f"permissions:{self.project}"), {})
        self.assertFalse(self.request("tool_setting", name="read_file", permission="allow")["ok"])

    def test_automation_updates_todos_dependencies_and_goal_in_store(self):
        self.assertTrue(self.request("automation_action", action="todo_add", content="检查工具")["ok"])
        self.assertTrue(self.request("automation_action", action="todo_status", index=0,
                                     status="completed", content="检查工具")["ok"])
        first = self.request("automation_action", action="task_create", subject="前置")["record"]
        second = self.request("automation_action", action="task_create", subject="后续")["record"]
        self.assertTrue(self.request("automation_action", action="task_dependency", key=second["id"],
                                     dependency=first["id"])["ok"])
        self.assertFalse(self.request("automation_action", action="task_claim", key=second["id"])["ok"])
        self.assertTrue(self.request("automation_action", action="task_claim", key=first["id"])["ok"])
        self.assertTrue(self.request("automation_action", action="task_complete", key=first["id"])["ok"])
        self.store.save("session_goals", str(self.task), {"status": "completed", "condition": "通过检查"})
        self.assertTrue(self.request("automation_action", action="goal_clear")["ok"])
        response = self.request("automation")
        self.assertEqual(response["todos"], [{"content": "检查工具", "status": "completed"}])
        self.assertEqual(response["goal"]["status"], "cleared")
        self.assertEqual(next(row for row in response["tasks"] if row["id"] == second["id"])["waiting_for"], [])

    def test_cron_validates_and_uses_existing_model_binding(self):
        self.store.save("models", "示例", {"name": "示例"})
        values = {"label": "报告", "payload": "生成汇总", "one_shot": True, "model": "示例"}
        self.assertFalse(self.request("automation_action", action="cron_create", expression="bad", **values)["ok"])
        self.assertEqual(self.store.settings("cron_connections"), {})
        response = self.request("automation_action", action="cron_create", expression="0 8 * * *", **values)
        row = response["record"]
        self.assertEqual(self.store.settings("cron_connections"), {str(self.task): "示例"})
        self.assertEqual(self.request("automation")["schedules"], [row])
        self.assertTrue(self.request("automation_action", action="cron_remove", key=row["id"])["ok"])
        self.assertEqual(self.request("automation")["schedules"], [])

    def test_direct_payload_requires_a_json_object(self):
        from liancode.agent.desktop_tools import direct_tool

        self.assertEqual(direct_tool({"name": "read_file", "arguments": {"path": "中文.md"}}),
                         ("read_file", {"path": "中文.md"}))
        for value in (None, {"name": " ", "arguments": {}}, {"name": "read_file", "arguments": []},
                      {"name": "read_file", "arguments": {"offset": float("inf")}}):
            with self.subTest(value=value), self.assertRaises(ValueError):
                direct_tool(value)
