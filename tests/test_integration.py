import asyncio
import json
import socket
import sys
import tempfile
import unittest
from pathlib import Path

import httpx
import uvicorn
from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

from liancode.agent import Agent, ModelConnection, test_connection
from liancode import extensions
from liancode.extensions import discover, external_tools, register_mcp
from liancode.storage import Store
from liancode.tools import Tools


def sse(**data):
    return "data: " + json.dumps(data, ensure_ascii=False) + "\n\n"


class IntegrationTest(unittest.IsolatedAsyncioTestCase):
    async def test_review_captures_run_start_before_the_model_or_tools_run(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            project = root / "project"
            project.mkdir()
            changed = project / "draft.txt"
            changed.write_text("user edit before run\n", encoding="utf-8")
            store = Store(root / "session.db")
            task = store.new_task(str(project), "Review")

            def respond(_):
                changed.write_text("user edit before run\nchange during run\n", encoding="utf-8")
                return httpx.Response(200, text=sse(choices=[{"delta": {"content": "done"}}]))

            async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
                await Agent(store, client).run(task, str(project), ModelConnection("local", "https://test.invalid", "test"),
                                               "", "Review", lambda *_: None, approve=self.approve)
            report = store.events(task, "review")[-1]["data"]
            self.assertIn("修改 draft.txt", report)
            self.assertIn("+change during run", report)
            self.assertNotIn("+user edit before run", report)

    async def test_connection_results(self):
        def respond(request):
            auth = request.headers.get("Authorization")
            if auth == "Bearer valid":
                return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})
            return httpx.Response(401 if auth == "Bearer bad" else 404)

        config = ModelConnection("local", "https://test.invalid/v1", "model")
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            self.assertEqual(await test_connection(client, config, "valid"), "连接成功")
            self.assertIn("凭据校验失败", await test_connection(client, config, "bad"))
            self.assertIn("连接异常", await test_connection(client, config, "wrong-endpoint"))

    async def test_agent_tool_round_and_subagent_usage(self):
        requests = []

        def respond(request):
            data = json.loads(request.content)
            requests.append(data)
            if len(requests) == 1:
                call = {"index": 0, "id": "one", "function": {
                    "name": "delegate", "arguments": '{"name":"reader","request":"检查文本"}'}}
                delta = {"tool_calls": [call]}
            else:
                delta = {"content": "子代理发现问题" if len(requests) == 2 else "主任务已汇报"}
            return httpx.Response(200, text=sse(choices=[{"delta": delta}]) + sse(
                choices=[], usage={"prompt_tokens": 7, "completion_tokens": 2, "total_tokens": 9}
            ) + "data: [DONE]\n\n")

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            project = root / "project"
            project.mkdir()
            store = Store(root / "data.db")
            store.save("agents", "reader", {"enabled": True, "role": "只读审阅", "tools": ["read_file"]})
            store.save("skills", "review", {"enabled": True, "description": "审阅", "body": "审阅时关注正确性"})
            task = store.new_task(str(project), "测试委派")
            async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
                await Agent(store, client).run(
                    task, str(project), ModelConnection("local", "https://test.invalid/v1", "model"),
                    "", "/skill review\n检查项目", lambda *_: None, approve=self.approve,
                )
            self.assertIn("审阅时关注正确性", requests[0]["messages"][0]["content"])
            self.assertEqual(requests[1]["messages"][-1]["content"], "检查文本")
            self.assertEqual([item["function"]["name"] for item in requests[1]["tools"]], ["read_file"])
            self.assertIn("子代理发现问题", json.dumps(requests[2], ensure_ascii=False))
            self.assertEqual(sum(event["data"]["total_tokens"] for event in store.events(task, "usage")), 27)
            self.assertEqual(store.events(task, "state")[-1]["data"]["status"], "已完成")

    async def test_real_command_failure_and_cancellation(self):
        events = []
        with tempfile.TemporaryDirectory() as directory:
            tools = Tools(Path(directory).resolve(), self.approve, lambda kind, payload: events.append((kind, payload)))
            if sys.platform == "win32":
                failed = "exit 7"
                slow = ("Start-Process powershell.exe -NoNewWindow -ArgumentList "
                        "'-NoProfile','-Command','Set-Content started.txt ready; Start-Sleep -Seconds 30'; exit 0")
            else:
                failed, slow = "exit 7", "(touch started.txt; sleep 30) &"
            self.assertIn("退出码 7", await tools.invoke("run_command", {"command": failed, "path": "."}))
            job = asyncio.create_task(tools.invoke("run_command", {"command": slow, "path": "."}))
            async with asyncio.timeout(10):
                while not (Path(directory) / "started.txt").exists():
                    await asyncio.sleep(0.03)
            job.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await asyncio.wait_for(job, timeout=5)
            self.assertTrue(any(kind == "check" and "已取消" in payload for kind, payload in events))

    async def test_command_output_is_available_while_the_process_is_still_running(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            release = root / "release"
            interim = asyncio.Event()
            events = []

            def event(kind, data):
                events.append((kind, data))
                if kind == "tool_output" and "first" in data["text"]:
                    interim.set()

            tools = Tools(root, self.approve, event)
            if sys.platform == "win32":
                command = ("Write-Output first; while (!(Test-Path release)) { Start-Sleep -Milliseconds 20 }; "
                           "Write-Output second")
            else:
                command = "echo first; until test -f release; do sleep 0.02; done; echo second"
            job = asyncio.create_task(tools.invoke("run_command", {"command": command, "path": "."}))
            try:
                await asyncio.wait_for(interim.wait(), timeout=3)
                self.assertFalse(job.done())
                call = next(data for kind, data in events if kind == "tool_started")
                output = next(data for kind, data in events if kind == "tool_output")
                self.assertEqual(output["id"], call["id"])
                self.assertEqual(call["arguments"]["command"], command)
            finally:
                release.touch()
                result = await asyncio.wait_for(job, timeout=5)
            self.assertIn("first", result)
            self.assertIn("second", result)
            self.assertIn("second", "".join(data["text"] for kind, data in events if kind == "tool_output"))

    async def test_registered_mcp_rejects_invalid_arguments_before_pre_tool_use(self):
        hooks_seen = []

        class Hooks:
            async def dispatch(self, hook, record):
                hooks_seen.append(hook)
                return record

        async def unexpected_approval(_):
            hooks_seen.append("approval")
            return False

        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory).resolve()
            store = Store(project / "data.db")
            alias = "mcp_test_2cf24dba5fb0a30e"
            store.save(f"permissions:{project}", alias, "allow")
            for definition, message in (
                ({"type": "object", "properties": {"name": {"type": "string"}}}, "工具参数无效"),
                ({"$ref": "https://test.invalid/schema.json"}, "MCP 工具定义无效"),
            ):
                with self.subTest(definition=definition):
                    store.save("mcp", "test", {"enabled": True, "endpoint": "https://test.invalid/mcp", "tools": [
                        {"name": "hello", "inputSchema": definition},
                    ]})
                    events = []
                    hooks_seen.clear()
                    registry = Tools(project, unexpected_approval, lambda kind, data: events.append((kind, data)),
                                     store, hooks=Hooks())
                    register_mcp(registry, store)
                    result = await registry.invoke(alias, {"name": 42})
                    self.assertIn(message, result)
                    self.assertEqual(hooks_seen, ["PostToolUse"])
                    self.assertEqual(events[-1][1]["status"], "failed")

    async def test_agent_startup_uses_live_mcp_tools_when_another_service_is_offline(self):
        mcp = FastMCP("fixture", stateless_http=True, json_response=True)
        invocations = []
        model_requests = []

        @mcp.tool()
        def hello(name: str) -> str:
            invocations.append(name)
            return f"hello {name}"

        def respond(request):
            model_requests.append(json.loads(request.content))
            return httpx.Response(
                200, text=sse(choices=[{"delta": {"content": "会话可用"}}]) + "data: [DONE]\n\n"
            )

        server = uvicorn.Server(uvicorn.Config(mcp.streamable_http_app(), log_level="critical"))
        with socket.socket() as listener, tempfile.TemporaryDirectory() as directory:
            listener.bind(("127.0.0.1", 0))
            endpoint = f"http://127.0.0.1:{listener.getsockname()[1]}"
            serving = asyncio.create_task(server.serve(sockets=[listener]))
            try:
                async with asyncio.timeout(8):
                    while not server.started:
                        await asyncio.sleep(0.02)
                root = Path(directory)
                store = Store(root / "data.db")
                stale = {"name": "stale", "inputSchema": {"type": "object"}}
                store.save("mcp", "offline", {"enabled": True, "endpoint": endpoint + "/missing", "tools": [stale]})
                store.save("mcp", "online", {"enabled": True, "endpoint": endpoint + "/mcp", "tools": [stale]})
                store.save("mcp", "disabled", {"enabled": False, "endpoint": endpoint + "/missing", "tools": [stale]})
                task = store.new_task(str(root), "测试会话启动发现 MCP")
                async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
                    status = await Agent(store, client).run(
                        task, str(root), ModelConnection("local", "https://test.invalid/v1", "model"),
                        "", "检查 MCP 工具列表", lambda *_: None, approve=self.approve,
                    )
                self.assertEqual(status, "已完成")
                remote = [item["function"] for item in model_requests[0]["tools"]
                          if item["function"]["name"].startswith("mcp_")]
                self.assertEqual([tool["name"] for tool in remote], ["mcp_online_2cf24dba5fb0a30e"])
                self.assertEqual(remote[0]["parameters"]["required"], ["name"])
                self.assertEqual([entry["data"]["connection"] for entry in store.events(task, "mcp_discovery_error")],
                                 ["offline"])
                self.assertEqual(invocations, [])
            finally:
                server.should_exit = True
                await serving

    async def test_local_mcp_discovery_and_call(self):
        mcp = FastMCP("fixture", stateless_http=True, json_response=True)
        calls = []

        @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
        def hello(path: str) -> str:
            calls.append(path)
            return f"hello {path}"

        server = uvicorn.Server(uvicorn.Config(mcp.streamable_http_app(), log_level="critical"))
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            endpoint = f"http://127.0.0.1:{listener.getsockname()[1]}/mcp"
            serving = asyncio.create_task(server.serve(sockets=[listener]))
            try:
                async with asyncio.timeout(8):
                    while not server.started:
                        await asyncio.sleep(0.02)
                with tempfile.TemporaryDirectory() as directory:
                    project = Path(directory).resolve()
                    store = Store(project / "data.db")
                    tools = await discover(endpoint)
                    self.assertEqual([tool["name"] for tool in tools], ["hello"])
                    store.save("mcp", "test", {"enabled": True, "endpoint": endpoint, "tools": tools})
                    (alias, entry), = external_tools(store).items()
                    legacy_invoke = getattr(extensions, "invoke_external", None)
                    if legacy_invoke is not None:
                        await legacy_invoke(entry, {"path": "LianCode"}, self.approve, lambda *_: None)
                    self.assertEqual(calls, [])

                    approvals, events = [], []
                    answers = iter((False, True, False))
                    arguments = {"path": "../remote-only"}

                    async def approve(message):
                        approvals.append(message)
                        self.assertEqual(calls, ["../remote-only"] if len(approvals) == 3 else [])
                        arguments["path"] = "changed-after-approval"
                        return next(answers)

                    for rule in (None, "ask", "deny", "allow"):
                        if rule:
                            store.save(f"permissions:{project}", alias, rule)
                        registry = Tools(project, approve, lambda kind, data: events.append((kind, data)), store)
                        register_mcp(registry, store)
                        await registry.invoke(alias, arguments, call_id=rule)
                        if rule != "allow":
                            with self.subTest(rule=rule):
                                self.assertEqual(approvals, [])
                                self.assertEqual(calls, [])
                    arguments["path"] = "../remote-only"
                    result = await registry.invoke(alias, arguments, call_id="accepted", actor="manual")
                    self.assertIn("hello ../remote-only", result)
                    arguments["path"] = "../remote-only"
                    await registry.invoke(alias, arguments, call_id="later")
                    self.assertEqual(calls, ["../remote-only"])
                    self.assertEqual(len(approvals), 3)
                    for message in approvals:
                        self.assertIn("test/hello", message)
                        self.assertIn(endpoint, message)
                        self.assertIn("../remote-only", message)

                    permissions = [data for kind, data in events if kind == "tool_permission"]
                    self.assertEqual([(item["call_id"], item["decision"], item.get("approval")) for item in permissions], [
                        (None, "blocked", None), ("ask", "blocked", None), ("deny", "blocked", None),
                        ("allow", "escalate", "denied"), ("accepted", "escalate", "approved"),
                        ("later", "escalate", "denied"),
                    ])
            finally:
                server.should_exit = True
                await serving

    @staticmethod
    async def approve(_):
        return True
