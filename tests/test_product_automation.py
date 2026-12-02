import json
import tempfile
import unittest
from pathlib import Path

import httpx

from liancode.agent import Agent, ModelConnection
from liancode.collaboration import Teams
from liancode.orchestration import Planning
from liancode.storage import Store


class ProductAutomationTest(unittest.IsolatedAsyncioTestCase):
    async def test_configured_workflow_edits_project_only_after_approval(self):
        approved = []

        def respond(request):
            data = json.loads(request.content)
            if data["messages"][-1]["role"] == "user":
                self.assertEqual([item["function"]["name"] for item in data["tools"]], ["write_file"])
                delta = {"tool_calls": [{"index": 0, "id": "write", "function": {
                    "name": "write_file", "arguments": '{"path":"config.txt","text":"new setting"}',
                }}]}
            else:
                delta = {"content": "写入完成"}
            payload = json.dumps({"choices": [{"delta": delta}]}, ensure_ascii=False)
            return httpx.Response(200, text=f"data: {payload}\n\ndata: [DONE]\n\n")

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            project = root / "project"
            workflow = project / ".liancode" / "workflows"
            workflow.mkdir(parents=True)
            (workflow / "update.json").write_text(json.dumps({
                "name": "update", "description": "更新设置", "steps": {
                    "write": {"prompt": "更新配置", "tools": ["write_file"]},
                },
            }, ensure_ascii=False), encoding="utf-8")
            store = Store(root / "data.db")
            task = store.new_task(str(project), "更新")
            config = ModelConnection("fixture", "https://test.invalid/v1", "test")
            target = project / "config.txt"

            async def approve(description):
                self.assertFalse(target.exists())
                approved.append(description)
                return True

            async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
                await Agent(store, client).run(task, project, config, "", "执行工作流", lambda *_: None,
                                               approve=approve, direct=("workflow_run", {"name": "update"}))
            self.assertEqual(approved[0].splitlines()[1], str(target))
            self.assertEqual(target.read_text(encoding="utf-8"), "new setting")
            self.assertIn("新增 config.txt", store.events(task, "review")[-1]["data"])

    async def test_agent_runs_available_teammate_without_poll_tool(self):
        requests = []

        def respond(request):
            data = json.loads(request.content)
            requests.append(data)
            role = data["messages"][0]["content"]
            if role.startswith("队友") and data["messages"][-1]["role"] == "user":
                delta = {"tool_calls": [{"index": 0, "id": "finish", "function": {
                    "name": "team_finish", "arguments": '{"success":true,"detail":"已核对两个配置文件"}',
                }}]}
            else:
                delta = {"content": "已收到执行结果"}
            payload = json.dumps({"choices": [{"delta": delta}]}, ensure_ascii=False)
            return httpx.Response(200, text=f"data: {payload}\n\ndata: [DONE]\n\n")

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            project = root / "project"
            project.mkdir()
            store = Store(root / "data.db")
            task = store.new_task(str(project), "核对配置")
            planning = Planning(store, project, task)
            item = planning.create("核对两个配置文件")
            Teams(store, task, planning).spawn("reviewer", "项目审阅", require_plan=False)
            config = ModelConnection("fixture", "https://test.invalid/v1", "test")

            async def approve(_):
                return True

            async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
                await Agent(store, client).run(task, project, config, "", "继续推进任务", lambda *_: None, approve=approve)

            self.assertEqual(planning.get(item["id"])["status"], "completed")
            self.assertTrue(any(data["messages"][0]["content"].startswith("队友") for data in requests))
            self.assertTrue(store.events(task, "team_result"))
