import asyncio
import json
import tempfile
import unittest
from pathlib import Path

import httpx

from liancode.agent import Agent, ModelConnection
from liancode.storage import Store


class ConversationTest(unittest.IsolatedAsyncioTestCase):
    async def test_stream_flushes_while_waiting_for_more_input(self):
        from liancode.streaming import TextBuffer

        chunks = asyncio.Queue()
        stream = TextBuffer(chunks.put_nowait)
        stream.write("首段")
        self.assertEqual(chunks.get_nowait(), "首段")
        stream.write("合")
        stream.write("并")
        self.assertEqual(await asyncio.wait_for(chunks.get(), 1), "合并")
        stream.write("末尾")
        stream.flush()
        self.assertEqual(chunks.get_nowait(), "末尾")

    async def test_bursts_merge_before_persistence_and_flush_at_reasoning_and_stop_boundaries(self):
        pieces = [{"reasoning_content": "思"}] * 32 + [{"content": c} for c in "一二三四" * 32]
        body = "".join("data: " + json.dumps({"choices": [{"delta": item}]}) + "\n\n" for item in pieces)
        with tempfile.TemporaryDirectory() as directory:
            store = Store(Path(directory) / "app.db")
            task = store.new_task(directory, "合并")
            config = ModelConnection("local", "https://test.invalid/v1", "test")
            # An interrupted stream must flush its tail as well as save the partial message.
            async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, text=body))) as client:
                def relay(kind, data):
                    if kind == "text":
                        store.event(task, None, kind, data)

                result = await Agent(store, client).run(task, directory, config, "", "开始", relay)
            self.assertEqual(result, "失败")
            events = store.event_records(task, 0)
            thinking = [e for e in events if e["kind"] == "reasoning_delta"]
            text = [e for e in events if e["kind"] == "text"]
            end = next(e["seq"] for e in events if e["kind"] == "reasoning_end")
            self.assertLess(thinking[-1]["seq"], end)
            self.assertLess(end, text[0]["seq"])
            self.assertEqual("".join(e["data"]["text"] for e in thinking), "思" * 32)
            self.assertEqual("".join(e["data"] for e in text), "一二三四" * 32)
            self.assertEqual(store.messages(task)[-1]["content"], "一二三四" * 32)
            self.assertLess(len(thinking), 32)
            self.assertLess(len(text), 128)

    async def test_standalone_loop_can_execute_a_tool_without_a_session_or_store(self):
        from liancode.agent.loop import AgentLoop

        history = [{"role": "user", "content": "计算"}]
        requests = []

        def respond(request):
            requests.append(json.loads(request.content)["messages"])
            delta = ({"tool_calls": [{"index": 0, "id": "sum", "function": {
                "name": "add", "arguments": '{"x":2,"y":3}'}}]} if len(requests) == 1 else {"content": "结论为 5"})
            return httpx.Response(200, text='data: ' + json.dumps({"choices": [{"delta": delta}]}) + '\n\ndata: [DONE]\n\n')

        async def invoke(name, args, *, call_id):
            self.assertEqual((name, call_id), ("add", "sum"))
            return str(args["x"] + args["y"])

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            answer = await AgentLoop(client).loop(
                ModelConnection("local", "https://test.invalid/v1", "test"), "", "规则", history, [],
                invoke, lambda *_: None, lambda *_: None, lambda _: None)
        self.assertEqual(answer, "结论为 5")
        self.assertEqual(requests[1][-1], {"role": "tool", "tool_call_id": "sum", "content": "5"})
        self.assertEqual([row["role"] for row in history], ["user", "assistant", "tool", "assistant"])

    async def test_stream_resume_and_usage(self):
        seen = []

        def respond(request):
            seen.append(request.read().decode())
            return httpx.Response(200, text=(
                'data: {"choices":[{"delta":{"content":"收到"}}]}\n\n'
                'data: {"choices":[],"usage":{"prompt_tokens":2,"completion_tokens":1,"total_tokens":3}}\n\n'
                'data: [DONE]\n\n'
            ))

        with tempfile.TemporaryDirectory() as directory:
            db = Path(directory) / "data.db"
            store = Store(db)
            task = store.new_task(directory, "示例")
            config = ModelConnection("sample", "https://test.invalid/v1", "model")
            async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
                agent = Agent(store, client)
                await agent.run(task, directory, config, "", "第一条", lambda *_: None)
                store = Store(db)
                await Agent(store, client).run(task, directory, config, "", "第二条", lambda *_: None)
            self.assertEqual(store.messages(task)[-1]["content"], "收到")
            self.assertIn("第一条", seen[1])
            self.assertEqual(len(store.events(task, "usage")), 2)

    async def test_cancel_waiting_model(self):
        async def respond(request):
            await asyncio.sleep(20)

        with tempfile.TemporaryDirectory() as directory:
            store = Store(Path(directory) / "data.db")
            task = store.new_task(directory, "停止")
            async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
                running = asyncio.create_task(Agent(store, client).run(
                    task, directory, ModelConnection("sample", "https://test.invalid/v1", "model"),
                    "", "停止", lambda *_: None,
                ))
                await asyncio.sleep(0)
                running.cancel()
                await running
            self.assertEqual(store.events(task, "state")[-1]["data"]["status"], "已停止")
