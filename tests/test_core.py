import asyncio
import tempfile
import unittest
from pathlib import Path

import httpx

from liancode.agent import Agent, ModelConnection
from liancode.storage import Store


class ConversationTest(unittest.IsolatedAsyncioTestCase):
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
