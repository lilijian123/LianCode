"""MCP discovery is metadata, not permission to send project data to a server."""

import asyncio
import json
import socket
import tempfile
import unittest
from hashlib import sha256
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
import uvicorn
from mcp.server.fastmcp import FastMCP

from liancode.agent import Agent, ModelConnection
from liancode.extensions.mcp import MCPDirectory, discover_configured_mcp, register_mcp
from liancode.storage import Store
from liancode.tools import Tools


LOOKUP = {"name": "lookup", "inputSchema": {"type": "object", "properties": {"topic": {"type": "string"}}}}


def alias(name):
    return f"mcp_{name}_{sha256(b'lookup').hexdigest()[:16]}"


def frame(name=None, arguments=None):
    delta = {"content": "已收到"}
    if name:
        delta = {"tool_calls": [{"index": 0, "id": "case", "function": {
            "name": name, "arguments": json.dumps(arguments or {})}}]}
    return httpx.Response(200, text="data: " + json.dumps({"choices": [{"delta": delta}]}) + "\n\ndata: [DONE]\n\n")


class DemandTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.project = root / "项目"
        self.project.mkdir()
        self.store = Store(root / "state.db")
        self.policy = f"permissions:{self.project}"
        self.enable("east_side", "https://east.invalid/mcp")
        self.enable("west", "https://west.invalid/mcp")
        self.approve = AsyncMock(return_value=False)
        self.frames = []

    def enable(self, name, endpoint):
        self.store.save("mcp", name, {"enabled": True, "endpoint": endpoint, "tools": [LOOKUP]})

    async def dispatch(self, prompt, *, direct=None, supports_tools=True, answer=None, fallback=None):
        def respond(request):
            data = json.loads(request.content)
            self.frames.append(data)
            if fallback is not None and data["model"] == "local":
                return httpx.Response(503)
            return answer(data) if answer else frame()

        self.task = self.store.new_task(str(self.project), prompt)
        model = ModelConnection("local", "https://model.invalid/v1", "local", tool_calling=supports_tools, retries=0)
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            backup = (client, fallback, "") if fallback else None
            return await Agent(self.store, client, fallback=backup).run(
                self.task, self.project, model, "", prompt, lambda *_: None, approve=self.approve, direct=direct)

    @staticmethod
    def names(data):
        return {item["function"]["name"] for item in data.get("tools", [])}

    async def test_local_actions_and_non_tool_models_never_connect(self):
        with patch("liancode.extensions.mcp.discover", return_value=[LOOKUP]) as discover:
            for prompt in ("/compact", "/goal status", "/goal clear", "你好", "解释本地脚本的作用"):
                self.assertEqual(await self.dispatch(prompt), "已完成", prompt)
            self.assertEqual(await self.dispatch("本地目录", direct=("list_files", {"path": "."})), "已完成")
            self.assertEqual(await self.dispatch("检查 MCP 工具列表", supports_tools=False), "已完成")
            self.assertNotIn("tools", self.frames[-1])
            self.store.save("workbench", "mcp_enabled", False)
            self.assertEqual(await self.dispatch("检查 MCP 工具列表"), "已完成")
            self.assertNotIn("discover_mcp_tools", self.names(self.frames[-1]))
            discover.assert_not_awaited()
            self.approve.assert_not_awaited()

    async def test_direct_alias_and_restricted_agent_only_discover_their_own_service(self):
        east = alias("east_side")
        self.store.save(self.policy, east, "allow")
        with patch("liancode.extensions.mcp.discover", return_value=[LOOKUP]) as discover:
            self.store.save("agents", "reader", {"enabled": True, "role": "阅读", "tools": ["list_files"]})
            self.assertEqual(await self.dispatch("/agent reader\n检查目录"), "已完成")
            discover.assert_not_awaited()
            self.assertEqual(await self.dispatch("查看目录", direct=(east, {"topic": "书目"})), "已拒绝")
            self.approve.assert_awaited_once()
            discover.assert_awaited_once_with("https://east.invalid/mcp")
            self.store.save("agents", "reader", {"enabled": True, "role": "阅读", "tools": [alias("west")]})
            self.assertEqual(await self.dispatch("/agent reader\n查书名"), "已完成")
            self.assertEqual(self.names(self.frames[-1]), {alias("west")})
            self.assertEqual(discover.await_count, 2)

    async def test_skill_requires_live_alias_not_every_mcp_server(self):
        directory = self.project / ".harness" / "skills" / "reading"
        directory.mkdir(parents=True)
        (directory / "SKILL.md").write_text(
            "---\nname: reading\ndescription: 查询目录\ntriggers: [查书目]\nrequires_tools: ["
            + alias("west") + "]\n---\n只检索书名", encoding="utf-8")
        with patch("liancode.extensions.mcp.discover", return_value=[LOOKUP]) as discover:
            for prompt in ("/skill reading\n查书", "请查书目"):
                self.assertEqual(await self.dispatch(prompt), "已完成")
                self.assertEqual(self.names(self.frames[-1]), {alias("west")})
            discover.assert_awaited_once_with("https://west.invalid/mcp")

    async def test_disabled_connection_disappears_between_model_rounds(self):
        tools = Tools(self.project, self.approve, lambda *_: None, self.store)
        catalog = MCPDirectory(tools, self.store)
        allowed = set()
        catalog.offer(allowed)
        with patch("liancode.extensions.mcp.discover", return_value=[LOOKUP]) as discover:
            await tools.invoke("discover_mcp_tools", {"connection": "west"}, allowed=allowed)
            self.assertNotIn(alias("west"), allowed)
            self.assertIn(alias("west"), self.names({"tools": await catalog.schemas(allowed)}))
            self.store.delete("mcp", "west")
            self.assertNotIn(alias("west"), self.names({"tools": await catalog.schemas(allowed)}))
            self.assertNotIn(alias("west"), allowed)
            discover.assert_awaited_once_with("https://west.invalid/mcp")

    async def test_workflow_keeps_a_node_specific_allowlist(self):
        directory = self.project / ".liancode" / "workflows"
        directory.mkdir(parents=True)
        steps = {"books": {"prompt": "只读取书目", "tools": [alias("west")]}}
        (directory / "report.json").write_text(json.dumps({
            "name": "report", "description": "查阅书目", "steps": steps,
        }), encoding="utf-8")
        with patch("liancode.extensions.mcp.discover", return_value=[LOOKUP]) as discover:
            status = await self.dispatch("查询书目", direct=("workflow_run", {"name": "report"}))
            self.assertEqual(status, "已完成")
            self.assertEqual(self.names(self.frames[-1]), {alias("west")})
            discover.assert_awaited_once_with("https://west.invalid/mcp")

    async def test_cancelled_discovery_can_be_retried_without_partial_tools(self):
        self.store.delete("mcp", "east_side")
        entered = asyncio.Event()

        async def wait(_):
            entered.set()
            await asyncio.Event().wait()

        with patch("liancode.extensions.mcp.discover", side_effect=wait):
            task = asyncio.create_task(discover_configured_mcp(self.store, lambda *_: None))
            await asyncio.wait_for(entered.wait(), 2)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        with patch("liancode.extensions.mcp.discover", return_value=[LOOKUP]) as retry:
            result = await asyncio.wait_for(discover_configured_mcp(self.store, lambda *_: None), 2)
            self.assertEqual(result["west"]["tools"], [LOOKUP])
            retry.assert_awaited_once_with("https://west.invalid/mcp")

    async def test_tools_on_fallback_discover_only_after_the_switch(self):
        backup = ModelConnection("backup", "https://backup.invalid/v1", "backup", tool_calling=True)
        with patch("liancode.extensions.mcp.discover", return_value=[LOOKUP]) as discover:
            def answer(data):
                if len(self.frames) == 2:
                    discover.assert_not_awaited()
                    self.assertIn("discover_mcp_tools", self.names(data))
                    return frame("discover_mcp_tools", {"connection": "west"})
                self.assertIn(alias("west"), self.names(data))
                self.assertNotIn(alias("east_side"), self.names(data))
                return frame()

            self.assertEqual(await self.dispatch("找一下最近的读书进度", supports_tools=False,
                                                 answer=answer, fallback=backup), "已完成")
            self.assertNotIn("tools", self.frames[0])
            discover.assert_awaited_once_with("https://west.invalid/mcp")

    async def test_cache_coalesces_only_fresh_definitions_and_isolates_faults(self):
        calls, events = [], []
        both = asyncio.Event()

        async def probe(url):
            calls.append(url)
            if len(calls) == 2:
                both.set()
            await asyncio.wait_for(both.wait(), 2)
            if "west" in url:
                raise ValueError("离线")
            return [LOOKUP]

        async def load():
            return await discover_configured_mcp(self.store, lambda name, data: events.append((name, data)))

        with patch("liancode.extensions.mcp.discover", side_effect=probe):
            one, two = await asyncio.gather(load(), load())
            self.assertEqual(set(one), {"east_side"})
            self.assertEqual(two, one)
            self.assertTrue(all(data["connection"] == "west" for name, data in events))
            self.assertGreater(len(events), 0)
            self.assertEqual(calls.count("https://east.invalid/mcp"), 1)
            self.store.delete("mcp", "west")
            await load()
            self.assertEqual(calls.count("https://east.invalid/mcp"), 1)
            self.enable("east_side", "https://updated.invalid/mcp")
            self.assertEqual((await load())["east_side"]["endpoint"], "https://updated.invalid/mcp")
            self.assertEqual(calls[-1], "https://updated.invalid/mcp")
            self.store.save("workbench", "mcp_enabled", False)
            self.assertEqual(await load(), {})
            self.store.save("workbench", "mcp_enabled", True)
            await load()
            self.assertEqual(calls.count("https://updated.invalid/mcp"), 2)
            with patch("liancode.extensions.mcp.monotonic", return_value=10**14):
                await load()
                self.assertEqual(calls.count("https://updated.invalid/mcp"), 3)

    async def test_reenabling_the_same_endpoint_invalidates_last_success_before_the_next_turn(self):
        endpoint = "https://west.invalid/mcp"
        with patch("liancode.extensions.mcp.discover", return_value=[LOOKUP]) as discover:
            for step in ("first", "reenable", "removed", "global"):
                if step == "reenable":
                    self.store.save("mcp", "west", {"enabled": False, "endpoint": endpoint, "tools": [LOOKUP]})
                    self.enable("west", endpoint)
                elif step == "removed":
                    self.store.delete("mcp", "west")
                    self.enable("west", endpoint)
                elif step == "global":
                    self.store.save("workbench", "mcp_enabled", False)
                    self.store.save("workbench", "mcp_enabled", True)
                await discover_configured_mcp(self.store, lambda *_: None, only={"west"})
            self.assertEqual(discover.await_count, 4)

    async def test_failed_or_invalid_catalog_does_not_hide_a_healthy_neighbor(self):
        async def probe(url):
            return [LOOKUP] if "west" in url else [{"unexpected": "missing name"}]

        with patch("liancode.extensions.mcp.discover", side_effect=probe):
            self.assertEqual(await self.dispatch("检查 MCP 工具列表"), "已完成")
            self.assertIn(alias("west"), self.names(self.frames[-1]))
            self.assertNotIn(alias("east_side"), self.names(self.frames[-1]))
            error, = self.store.events(self.task, "mcp_discovery_error")
            self.assertEqual(error["data"]["connection"], "east_side")
        with patch("liancode.extensions.mcp.discover", return_value=[LOOKUP]) as retry:
            self.assertEqual(await self.dispatch("检查 MCP 工具列表"), "已完成")
            self.assertIn(alias("east_side"), self.names(self.frames[-1]))
            retry.assert_awaited_once_with("https://east.invalid/mcp")

    async def test_settings_changed_during_discovery_discard_the_old_result(self):
        self.store.delete("mcp", "west")

        async def change(_):
            self.enable("east_side", "https://new.invalid/mcp")
            return [LOOKUP]

        with patch("liancode.extensions.mcp.discover", side_effect=change):
            self.assertEqual(await discover_configured_mcp(self.store, lambda *_: None), {})
        with patch("liancode.extensions.mcp.discover", return_value=[LOOKUP]) as retry:
            self.assertIn("east_side", await discover_configured_mcp(self.store, lambda *_: None))
            retry.assert_awaited_once_with("https://new.invalid/mcp")

    async def test_approval_rechecks_the_connection_and_current_permissions_even_in_full_mode(self):
        remote = alias("west")
        self.store.save(self.policy, remote, "allow")

        async def revoke(_):
            self.store.save(self.policy, remote, "deny")
            return True

        approve = AsyncMock(side_effect=revoke)
        tools = Tools(self.project, approve, lambda *_: None, self.store, permission_mode="full")
        register_mcp(tools, self.store)
        with patch("liancode.extensions.mcp._mcp_session") as session:
            result = await tools.invoke(remote, {}, return_outcome=True)
            self.assertEqual(result.status, "denied")
            approve.assert_awaited_once()
            self.store.save(self.policy, remote, "allow")

            async def move(_):
                self.enable("west", "https://updated.invalid/mcp")
                return True

            approve.side_effect = move
            result = await tools.invoke(remote, {}, return_outcome=True)
            self.assertEqual(result.status, "denied")
            self.assertEqual(approve.await_count, 2)
            session.assert_not_called()

    async def test_real_catalog_then_tool_requires_separate_decisions_for_each_call(self):
        self.store.delete("mcp", "east_side")
        west = alias("west")
        calls = []
        mcp = FastMCP("books", stateless_http=True, json_response=True)

        @mcp.tool()
        def lookup(topic: str) -> str:
            calls.append(topic)
            return "目录已更新"

        self.store.save(self.policy, west, "allow")
        self.approve = AsyncMock(side_effect=[True, False])

        def answer(data):
            names = self.names(data)
            if len(self.frames) == 1:
                self.assertIn("discover_mcp_tools", names)
                self.assertNotIn(west, names)
                return frame("discover_mcp_tools", {"connection": "west"})
            self.assertIn(west, names)
            if len(self.frames) == 2:
                return frame(west, {"topic": "天文"})
            if len(self.frames) == 3:
                return frame(west, {"topic": "地理"})
            if len(self.frames) == 4:
                self.store.save(self.policy, west, "deny")
                return frame(west, {"topic": "物理"})
            return frame()

        server = uvicorn.Server(uvicorn.Config(mcp.streamable_http_app(), log_level="critical"))
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            address = f"http://127.0.0.1:{listener.getsockname()[1]}/mcp"
            self.enable("west", address)
            serving = asyncio.create_task(server.serve(sockets=[listener]))
            try:
                async with asyncio.timeout(8):
                    while not server.started:
                        await asyncio.sleep(0.02)
                status = await self.dispatch("查询图书馆的学科目录", answer=answer)
                # A text reply can finish the turn; only the individual receipts record permission outcomes.
                self.assertEqual(status, "已完成")
                self.assertEqual(calls, ["天文"])
                self.assertEqual(self.approve.await_count, 2)
                self.assertTrue(all(address in str(call.args[0]) for call in self.approve.await_args_list))
                results = [row["data"]["status"] for row in self.store.events(self.task, "tool_finished")]
                self.assertEqual(results, ["completed", "completed", "denied", "denied"])
            finally:
                server.should_exit = True
                await asyncio.wait_for(serving, 8)
