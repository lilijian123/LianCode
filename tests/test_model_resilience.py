import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx

from liancode.agent import Agent, ModelConnection
from liancode.agent.model import test_connection as probe
from liancode.storage import Store


class ModelResilienceTest(unittest.IsolatedAsyncioTestCase):
    async def test_declared_no_tool_support_sends_a_plain_model_request(self):
        def respond(request):
            self.assertNotIn("tools", json.loads(request.content))
            reply = json.dumps({"choices": [{"delta": {"content": "普通对话"}}]})
            return httpx.Response(200, text=f"data: {reply}\n\ndata: [DONE]\n\n")

        with tempfile.TemporaryDirectory() as directory:
            store = Store(Path(directory) / "test.db")
            task = store.new_task(directory, "无工具模型")
            config = ModelConnection("test", "https://test.invalid/v1", "test", tool_calling=False)
            async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
                status = await Agent(store, client).run(task, directory, config, "", "你好", lambda *_: None)
            self.assertEqual(status, "已完成")
            self.assertEqual(store.messages(task)[-1]["content"], "普通对话")

    async def test_rate_limit_retries_for_stream_and_probe(self):
        for streaming in (False, True):
            with self.subTest(streaming=streaming):
                statuses = iter((429, 503, 200))

                def respond(request):
                    status = next(statuses)
                    if status != 200:
                        return httpx.Response(status, headers={"Retry-After": "0"})
                    reply = {"choices": [{"delta": {"content": "恢复"}, "message": {"content": "恢复"}}]}
                    return httpx.Response(status, text=f"data: {json.dumps(reply)}\n\ndata: [DONE]\n\n") if streaming else httpx.Response(status, json=reply)

                with tempfile.TemporaryDirectory() as directory, patch("asyncio.sleep", new_callable=AsyncMock) as sleep:
                    store = Store(Path(directory) / "test.db")
                    task = store.new_task(directory, "重试")
                    config = ModelConnection("test", "https://test.invalid/v1", "test", retries=2)
                    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
                        if streaming:
                            status = await Agent(store, client).run(task, directory, config, "", "请求", lambda *_: None)
                            self.assertEqual(status, "已完成")
                            self.assertEqual(store.messages(task)[-1]["content"], "恢复")
                            self.assertEqual(len(store.events(task, "model_retry")), 2)
                        else:
                            self.assertEqual(await probe(client, config, ""), "连接成功")
                    self.assertEqual(sleep.await_count, 2)

    async def test_incomplete_stream_keeps_text_and_never_executes_partial_tool_calls(self):
        reply = {"choices": [{"delta": {"content": "保留这段", "tool_calls": [
            {"index": 0, "id": "write", "function": {"name": "write_file", "arguments": '{"path":"new.txt","text":"x"}'}}
        ]}}]}
        calls = 0

        def respond(_):
            nonlocal calls
            calls += 1
            return httpx.Response(200, text=f"data: {json.dumps(reply)}\n\n")

        with tempfile.TemporaryDirectory() as directory:
            store = Store(Path(directory) / "test.db")
            task = store.new_task(directory, "断流")
            config = ModelConnection("test", "https://test.invalid/v1", "test", max_rounds=1)
            async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
                async def approve(_):
                    return True
                result = await Agent(store, client).run(task, directory, config, "", "请求", lambda *_: None,
                                                        approve=approve)
            self.assertEqual(result, "失败")
            self.assertEqual(calls, 1)
            self.assertEqual(store.messages(task)[-1], {"role": "assistant", "content": "保留这段"})
            self.assertTrue(store.events(task, "model_incomplete"))
            self.assertFalse((Path(directory) / "new.txt").exists())

    async def test_fallback_uses_its_own_credentials_and_stays_active_for_tool_followup(self):
        requests = []

        def primary(request):
            requests.append((request.url.host, request.headers["Authorization"]))
            return httpx.Response(503)

        def backup(request):
            requests.append((request.url.host, request.headers["Authorization"]))
            messages = json.loads(request.content)["messages"]
            if messages[-1]["role"] == "tool":
                self.assertIn("请纠正参数", messages[-1]["content"])
                self.assertEqual(messages[-2]["tool_calls"][0]["function"]["arguments"], "{}")
                delta = {"content": "备用完成"}
            else:
                delta = {"tool_calls": [{"index": 0, "id": "bad", "function": {
                    "name": "read_file", "arguments": '{"path":'
                }}]}
            record = json.dumps({"choices": [{"delta": delta}]})
            return httpx.Response(200, text=f"data: {record}\n\ndata: [DONE]\n\n")

        with tempfile.TemporaryDirectory() as directory:
            store = Store(Path(directory) / "test.db")
            task = store.new_task(directory, "备用连接")
            config = ModelConnection("primary", "https://primary.invalid/v1", "primary", retries=0, fallback="backup")
            alternative = ModelConnection("backup", "https://backup.invalid/v1", "backup")

            async def approve(_):
                self.fail("无效工具参数不应进入审批")

            async with (httpx.AsyncClient(transport=httpx.MockTransport(primary)) as main,
                        httpx.AsyncClient(transport=httpx.MockTransport(backup)) as second):
                runner = Agent(store, main, fallback=(second, alternative, "alternate"))
                result = await runner.run(task, directory, config, "main", "请求", lambda *_: None, approve=approve)
            self.assertEqual(result, "已完成")
            self.assertEqual(requests, [("primary.invalid", "Bearer main"),
                                        ("backup.invalid", "Bearer alternate"), ("backup.invalid", "Bearer alternate")])
            self.assertEqual(store.messages(task)[-1]["content"], "备用完成")
            self.assertEqual(len(store.events(task, "model_fallback")), 1)
