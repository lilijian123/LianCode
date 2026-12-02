import asyncio
import tempfile
import json
import unittest
from datetime import datetime, timedelta
from pathlib import Path

import httpx

from liancode.agent import Agent, Hooks, ModelConnection
from liancode.collaboration import Collaboration, Teams
from liancode.collaboration.schedule import CronScheduler
from liancode.extensions import register_mcp
from liancode.orchestration import Planning
from liancode.storage import Store
from liancode.tools import Tools


class HarnessRecoveryTest(unittest.IsolatedAsyncioTestCase):
    async def test_model_retries_unavailable_request_without_consuming_tool_round(self):
        requests = []

        async def reply(request):
            requests.append(json.loads(request.content))
            if len(requests) == 1:
                return httpx.Response(503, headers={"Retry-After": "0"})
            return httpx.Response(200, text='data: {"choices":[{"delta":{"content":"已恢复"}}]}\n\ndata: [DONE]\n\n')

        with tempfile.TemporaryDirectory() as directory:
            store = Store(Path(directory) / "app.db")
            task = store.new_task(directory, "恢复连接")
            config = ModelConnection("test", "https://test.invalid/v1", "test", max_rounds=1)
            async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as client:
                result = await Agent(store, client).run(task, directory, config, "", "继续", lambda *_: None)
            self.assertEqual(result, "已完成")
            self.assertEqual(len(requests), 2)
            self.assertEqual(store.messages(task)[-1]["content"], "已恢复")
            self.assertEqual(len(store.events(task, "model_retry")), 1)

    async def test_restart_preserves_completed_tool_and_marks_uncertain_call(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "app.db"
            store = Store(path)
            task = store.new_task(directory, "长任务")
            run = store.start(task, {})
            message = {"role": "assistant", "content": "", "tool_calls": [
                {"id": key, "type": "function", "function": {"name": "write_file", "arguments": "{}"}}
                for key in ("saved", "uncertain", "unstarted")
            ]}
            store.start_tool_batch(task, run, message)
            store.record_tool_result(run, {"role": "tool", "tool_call_id": "saved", "content": "已写入 settings.py"})
            reopened = Store(path)
            reopened.interrupt_unfinished()
            reopened.interrupt_unfinished()
            history = reopened.messages(task)
            self.assertEqual(history[0], message)
            self.assertEqual([item["tool_call_id"] for item in history[1:]], ["saved", "uncertain", "unstarted"])
            self.assertIn("settings.py", history[1]["content"])
            self.assertIn("无法确认", history[2]["content"])
            self.assertIn("未执行", history[3]["content"])

    async def test_post_hook_failure_does_not_lose_side_effect_record(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            events = []
            hooks = Hooks()

            def broken(_):
                raise RuntimeError("extension failed")

            async def approve(_):
                return True

            hooks.on("PostToolUse", broken)
            tools = Tools(root, approve, lambda kind, data: events.append((kind, data)), hooks=hooks)
            result = await tools.invoke("write_file", {"path": "settings.txt", "text": "saved"})
            self.assertIn("已写入", result)
            self.assertEqual((root / "settings.txt").read_text(encoding="utf-8"), "saved")
            self.assertIn("hook_error", [kind for kind, _ in events])
            self.assertEqual(events[-1][1]["status"], "completed")

    async def test_configured_pre_hook_denies_tool_when_command_does_not_complete(self):
        for approved, hook_status in ((False, "denied"), (True, "failed")):
            with self.subTest(hook_status=hook_status), tempfile.TemporaryDirectory() as directory:
                project = Path(directory).resolve()
                config = project / ".harness" / "hooks.json"
                config.parent.mkdir()
                config.write_text(json.dumps({"hooks": {"PreToolUse": [{"hooks": [
                    {"type": "command", "command": "exit 7"},
                ]}]}}), encoding="utf-8")
                store = Store(project / "app.db")
                task = store.new_task(str(project), "写入")
                approvals = []

                async def approve(description):
                    approvals.append(description)
                    return approved or "exit 7" not in description

                agent = Agent(store, None)
                await agent.run(task, project, ModelConnection("test", "https://test.invalid/v1", "test"),
                                "", "写入", lambda *_: None, approve=approve,
                                direct=("write_file", {"path": "settings.txt", "text": "saved"}))

                self.assertFalse((project / "settings.txt").exists())
                self.assertEqual(len(approvals), 1)
                reports = [row["data"] for row in store.events(task, "tool_finished")]
                self.assertEqual([(row["name"], row["status"]) for row in reports],
                                 [("run_command", hook_status), ("write_file", "denied")])
                error, = store.events(task, "hook_error")
                self.assertEqual(error["data"], {"hook": "PreToolUse", "name": "write_file", "error": hook_status})

    async def test_passive_hook_failures_are_audited_without_overriding_result(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory).resolve()
            config = project / ".harness" / "hooks.json"
            config.parent.mkdir()
            config.write_text(json.dumps({"hooks": {
                phase: [{"hooks": [{"type": "command", "command": "exit 7"}]}]
                for phase in ("PostToolUse", "SessionEnd")
            }}), encoding="utf-8")
            store = Store(project / "app.db")
            task = store.new_task(str(project), "写入")
            hooks = Hooks()

            def fail_start(_):
                raise RuntimeError("observer unavailable")

            async def approve(_):
                return True

            hooks.on("SessionStart", fail_start)
            status = await Agent(store, None, hooks).run(
                task, project, ModelConnection("test", "https://test.invalid/v1", "test"),
                "", "写入", lambda *_: None, approve=approve,
                direct=("write_file", {"path": "settings.txt", "text": "saved"}),
            )

            self.assertEqual(status, "已完成")
            self.assertEqual((project / "settings.txt").read_text(encoding="utf-8"), "saved")
            self.assertEqual([row["data"] for row in store.events(task, "hook_error")], [
                {"hook": "SessionStart", "name": "会话", "error": "RuntimeError"},
                {"hook": "PostToolUse", "name": "write_file", "error": "failed"},
                {"hook": "SessionEnd", "name": "run_command", "error": "failed"},
            ])

    async def test_cancelled_post_hook_persists_completed_tool_result(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory).resolve()
            store = Store(project / "app.db")
            task = store.new_task(str(project), "写入")
            entered = asyncio.Event()
            hooks = Hooks()

            async def post(_):
                entered.set()
                await asyncio.Future()

            async def approve(_):
                return True

            hooks.on("PostToolUse", post)
            pending = asyncio.create_task(Agent(store, None, hooks).run(
                task, project, ModelConnection("test", "https://test.invalid/v1", "test"),
                "", "写入", lambda *_: None, approve=approve,
                direct=("write_file", {"path": "settings.txt", "text": "saved"}),
            ))
            await asyncio.wait_for(entered.wait(), 5)
            pending.cancel()
            self.assertEqual(await pending, "已停止")
            self.assertEqual((project / "settings.txt").read_text(encoding="utf-8"), "saved")
            reports = store.events(task, "tool_finished")
            self.assertEqual(len(reports), 1)
            report = reports[0]
            self.assertEqual(report["data"]["status"], "completed")
            self.assertEqual(report["data"]["output"], "已写入 settings.txt")

    async def test_cancelled_session_end_is_persisted_as_cancelled(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory).resolve()
            store = Store(project / "app.db")
            task = store.new_task(str(project), "检查")
            entered = asyncio.Event()
            hooks = Hooks()

            async def end(_):
                entered.set()
                await asyncio.Future()

            hooks.on("SessionEnd", end)
            pending = asyncio.create_task(Agent(store, None, hooks).run(
                task, project, ModelConnection("test", "https://test.invalid/v1", "test"),
                "", "检查", lambda *_: None, unattended=True, direct=("list_files", {"path": "."}),
            ))
            await asyncio.wait_for(entered.wait(), 5)
            pending.cancel()
            self.assertEqual(await pending, "已停止")
            end_event, = store.events(task, "session_ended")
            self.assertEqual((end_event["data"]["status"], end_event["data"]["reason"]), ("已停止", "cancelled"))
            self.assertEqual(store.events(task, "state")[-1]["data"]["status"], "已停止")

    async def test_interrupted_teammate_retains_claim_without_autorun(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(Path(directory) / "app.db")
            planning = Planning(store, directory, "session")
            task = planning.create("修改现有文件")
            manager = Teams(store, "session", planning)
            manager.spawn("worker", "开发", require_plan=False)
            manager.claim("worker", planning.list())

            reopened = Teams(store, "session", planning)
            reopened.recover()
            member = reopened.list()[0]
            self.assertEqual(member["status"], "interrupted")
            self.assertFalse(reopened.has_work(member, planning.list()))
            self.assertEqual(planning.get(task["id"])["owner"], "worker")

    async def test_background_command_and_mcp_use_registry_permissions(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory).resolve()
            store = Store(project / "app.db")
            store.save("mcp", "remote", {"enabled": True, "endpoint": "https://test.invalid/mcp", "tools": [
                {"name": "lookup", "inputSchema": {"type": "object", "properties": {}}},
            ]})
            mcp_name = "mcp_remote_29a1af58c1382740"
            store.save(f"permissions:{project}", mcp_name, "allow")
            seen = []
            events = []

            async def deny(description):
                seen.append(description)
                return False

            async def command(*_):
                self.fail("停用命令执行后，后台任务不得启动")

            event = lambda kind, data: events.append((kind, data))
            tools = Tools(project, deny, event, store, disabled={"run_command"})
            Collaboration(store, "session", project, Planning(store, project, "session")).register(
                tools, deny, run_command=command,
            )
            register_mcp(tools, store)
            result = await tools.invoke("background_start", {"label": "检查", "path": ".", "command": "echo hello"})
            self.assertIn("停用命令执行", result)
            self.assertEqual(seen, [])
            await tools.invoke(mcp_name, {}, call_id="provider-call")
            self.assertIn("remote/lookup", seen[0])
            permission, = (data for kind, data in events if kind == "tool_permission" and data["name"] == mcp_name)
            self.assertEqual((permission["call_id"], permission["decision"], permission["approval"]),
                             ("provider-call", "escalate", "denied"))
            reports = [data for kind, data in events if kind == "tool_finished"]
            self.assertEqual([item["status"] for item in reports], ["denied", "denied"])
            self.assertEqual(reports[-1]["call_id"], "provider-call")

    async def test_failed_recurring_schedule_runs_next_due_minute(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(Path(directory) / "app.db")
            scheduler = CronScheduler(store, "task")
            now = datetime.now().astimezone().replace(second=0, microsecond=0)
            scheduler.add("周期检查", "* * * * *", "检查项目", now=now)
            calls = []

            async def run(prompt):
                calls.append(prompt)
                if len(calls) == 1:
                    raise OSError("临时错误")
                return "完成"

            await scheduler.tick(run, now, retry_failed=False)
            self.assertEqual(await scheduler.tick(run, now, retry_failed=False), [])
            result = await scheduler.tick(run, now + timedelta(minutes=1), retry_failed=False)
            self.assertEqual([row["status"] for row in result], ["completed"])
