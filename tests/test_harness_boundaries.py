"""Offline regression checks across session, memory, MCP and subagent boundaries."""

import asyncio
import json
import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import uvicorn
from mcp.server.fastmcp import FastMCP

from liancode.agent import Agent, ModelConnection
from liancode.collaboration.active import ActiveWork
from liancode.extensions.mcp import discover, external_tools, register_mcp
from liancode.memory import SessionContext
from liancode.memory.project import project_context_sections
from liancode.storage import Store
from liancode.tools import Tools


def quiet(*_):
    pass


class HarnessBoundaryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        root = Path(workspace.name).resolve()
        self.project = root / "项目甲"
        self.other = root / "项目乙"
        self.project.mkdir()
        self.other.mkdir()
        self.store = Store(root / "test.db")
        self.task = self.store.new_task(str(self.project), "工作汇报")

    async def test_compaction_restart_keeps_a_whole_receipt_and_separates_tasks(self):
        task = self.task
        other = self.store.new_task(str(self.other), "独立会话")
        self.store.add_message(other, {"role": "user", "content": "不应暴露给甲"})
        self.store.add_messages(task, [
            {"role": "user", "content": "往期材料 " * 350},
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": "a", "type": "function", "function": {"name": "read_file", "arguments": "{}"}},
                {"id": "b", "type": "function", "function": {"name": "list_files", "arguments": "{}"}},
            ]},
            {"role": "tool", "tool_call_id": "a", "content": "已有记录"},
            {"role": "tool", "tool_call_id": "b", "content": "会议材料"},
            {"role": "assistant", "content": "已整理"},
        ])
        user = {"role": "user", "content": "请继续"}
        current = self.store.add_message(task, user)
        previous = self.store.messages(task)
        writer = AsyncMock(return_value="甲项目决定用简洁标题")
        session = SessionContext(self.store, task, current, user)
        await session.prepare("规则", [], 3600, writer, quiet, force=True)
        restarted = Store(self.store.path)
        self.assertEqual(restarted.messages(task), previous)
        self.assertIsNone(restarted.checkpoint(other))
        self.assertNotIn("不应暴露给甲", str(writer.await_args))
        resumed = SessionContext(restarted, task, current, user)
        outgoing = await resumed.prepare("规则", [], 8000, writer, quiet)
        self.assertIn("甲项目决定", outgoing[0]["content"])
        self.assertEqual(outgoing[-1], user)
        self.assertEqual(outgoing.count(user), 1)
        for batch in (writer.await_args.args[1], outgoing):
            roles = [m["role"] for m in batch]
            if "tool" in roles:
                index = roles.index("tool")
                self.assertEqual(roles[index - 1:index + 2], ["assistant", "tool", "tool"])
                self.assertEqual([c["id"] for c in batch[index - 1]["tool_calls"]], ["a", "b"])
        self.assertEqual(writer.await_count, 1)

    async def test_project_and_manual_memory_after_restart_with_corrupt_entry(self):
        tools = Tools(self.project, AsyncMock(return_value=True), quiet, self.store)
        submitted = await tools.invoke("suggest_memory", {"text": "蓝鲸项目采用横排图表"}, return_outcome=True)
        self.assertEqual(submitted.status, "completed")
        folder = self.project / ".harness" / "memory"
        (folder / "incomplete.json").write_text("{", encoding="utf-8")
        (folder / "wrong.json").write_text("[]", encoding="utf-8")
        self.store.save_memory(str(self.project), None, "固定偏好", "保留来源", True, True)
        self.store.save_memory(str(self.project), None, "蓝鲸项目", "已经禁用", False, False)
        self.store.save_memory(str(self.other), None, "蓝鲸项目", "乙方项目专有", True, True)
        store = Store(self.store.path)
        _, memory, used = project_context_sections(store, self.project, "蓝鲸项目", 6000)
        self.assertIn("横排图表", memory)
        self.assertIn("保留来源", memory)
        self.assertEqual(len(used), 2)
        self.assertNotIn("已经禁用", memory)
        self.assertNotIn("乙方项目专有", memory)
        other = project_context_sections(store, self.other, "蓝鲸项目", 6000)[1]
        self.assertIn("乙方项目专有", other)
        self.assertNotIn("横排图表", other)
        self.assertEqual(project_context_sections(store, self.project, "蓝鲸项目", 6000,
                                                 search_memories=False)[1:], ("", []))

    async def test_mcp_failure_recovery_policy_and_disconnect(self):
        calls = []
        mcp = FastMCP("local", stateless_http=True, json_response=True)

        @mcp.tool()
        def word_count(text: str) -> int:
            calls.append(text)
            if not text.strip():
                raise ValueError("缺少正文")
            return len(text)

        server = uvicorn.Server(uvicorn.Config(mcp.streamable_http_app(), log_level="critical"))
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            url = f"http://127.0.0.1:{listener.getsockname()[1]}/mcp"
            serving = asyncio.create_task(server.serve(sockets=[listener]))
            try:
                async with asyncio.timeout(8):
                    while not server.started:
                        await asyncio.sleep(0.02)
                self.store.save("mcp", "local", {"enabled": True, "endpoint": url, "tools": await discover(url)})
                alias, = external_tools(self.store)
                policy = f"permissions:{self.project}"
                approve = AsyncMock(return_value=True)
                self.store.save(policy, alias, "deny")
                registry = Tools(self.project, approve, quiet, self.store)
                register_mcp(registry, self.store)
                denied = await registry.invoke(alias, {"text": "不发送"}, return_outcome=True)
                self.assertEqual(denied.status, "denied")
                approve.assert_not_awaited()
                self.assertEqual(calls, [])
                self.store.save(policy, alias, "allow")
                registry = Tools(self.project, approve, quiet, self.store)
                register_mcp(registry, self.store)
                failed = await registry.invoke(alias, {"text": ""}, return_outcome=True)
                self.assertEqual(failed.status, "failed")
                result = await registry.invoke(alias, {"text": "测试正文"}, return_outcome=True)
                self.assertEqual(result.status, "completed")
                self.assertEqual(json.loads(result.output)["content"][0]["text"], "4")
                self.assertEqual(calls, ["", "测试正文"])
            finally:
                server.should_exit = True
                await asyncio.wait_for(serving, 8)
        async with asyncio.timeout(10):
            offline = await registry.invoke(alias, {"text": "离线"}, return_outcome=True)
        self.assertEqual(offline.status, "failed")
        self.assertIn("MCP 调用失败", offline.output)
        self.assertEqual(calls, ["", "测试正文"])

    async def delegate(self, handler, **options):
        self.store.save("agents", "reader", {"enabled": True, "role": "只读校对", "tools": ["read_file", "delegate"]})
        agent = Agent(self.store, None)
        agent.request = handler
        return await agent.run(self.task, self.project, ModelConnection("local", "https://test.invalid/v1", "fixture"),
                               "", "/agent reader\n校对这一条", quiet, approve=AsyncMock(return_value=False), **options)

    async def test_subagent_has_private_history_and_no_implicit_write_or_recursion(self):
        self.store.add_message(self.task, {"role": "user", "content": "主会话其他材料"})
        handler = AsyncMock(return_value=({"role": "assistant", "content": "校对完毕"}, {}))
        self.assertEqual(await self.delegate(handler), "已完成")
        messages, schemas = handler.await_args.args[2:4]
        self.assertNotIn("主会话其他材料", str(messages))
        self.assertIn("只读校对", messages[0]["content"])
        self.assertEqual(messages[-1]["content"], "校对这一条")
        self.assertEqual([item["function"]["name"] for item in schemas], ["read_file"])
        self.assertEqual(self.store.messages(self.task)[-1]["content"], "校对完毕")
        failure = AsyncMock(side_effect=httpx.ReadTimeout("fixture"))
        self.assertEqual(await self.delegate(failure), "失败")
        self.assertEqual(self.store.events(self.task, "tool_finished")[-1]["data"]["status"], "failed")

    async def test_read_only_reviewer_cannot_create_or_delegate_work(self):
        calls = [("write_file", {"path": "校对结果.txt", "text": "正文"}),
                 ("delegate", {"name": "reader", "request": "重复校对"})]
        handler = AsyncMock(side_effect=[
            ({"role": "assistant", "content": "", "tool_calls": [
                {"id": name, "type": "function", "function": {"name": name, "arguments": json.dumps(data)}}
                for name, data in calls
            ]}, {}),
            ({"role": "assistant", "content": "仅提供校对意见。"}, {}),
        ])
        self.assertEqual(await self.delegate(handler), "已完成")
        self.assertEqual(handler.await_count, 2)
        receipts = [item for item in handler.await_args.args[2] if item["role"] == "tool"]
        self.assertEqual([item["tool_call_id"] for item in receipts], ["write_file", "delegate"])
        self.assertTrue(all("工具不可用或未授权" in item["content"] for item in receipts))
        self.assertFalse((self.project / "校对结果.txt").exists())
        self.assertEqual([item["role"] for item in self.store.messages(self.task)], ["user", "assistant"])

    async def test_stopping_delegated_work_clears_only_its_own_active_item(self):
        active, started = ActiveWork(self.store), asyncio.Event()

        async def hold(*_):
            started.set()
            await asyncio.Event().wait()

        running = asyncio.create_task(self.delegate(hold, active_work=active))
        try:
            await asyncio.wait_for(started.wait(), 5)
            item, = active.snapshot(self.task)
            self.assertFalse(active.stop(self.task + 1, item["id"]))
            self.assertTrue(active.stop(self.task, item["id"]))
            self.assertEqual(await asyncio.wait_for(running, 5), "已停止")
            self.assertEqual(active.snapshot(self.task), [])
            self.assertEqual(self.store.events(self.task, "background_work_finished")[-1]["data"]["status"], "stopped")
        finally:
            if not running.done():
                running.cancel()
                await asyncio.gather(running, return_exceptions=True)
