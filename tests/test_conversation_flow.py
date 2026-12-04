import asyncio
import json
import tempfile
import unittest
from pathlib import Path

import httpx

from liancode.agent import Agent, ModelConnection
from liancode.agent.transport import LocalSessionServer
from liancode.storage import Store


class ConversationFlowTests(unittest.IsolatedAsyncioTestCase):
    async def test_queued_prompts_start_in_order_after_the_current_run(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(Path(directory) / "app.db")
            task = store.new_task(directory, "队列")
            entered = asyncio.Queue()
            release = asyncio.Event()

            async def dispatch(_, prompt, emit, approve):
                entered.put_nowait(prompt)
                if prompt == "当前任务":
                    await release.wait()
                return "已完成"

            server = LocalSessionServer(store, "token", dispatch)
            self.assertTrue((await server._respond({"op": "submit", "task": task, "prompt": "当前任务",
                                                    "request_id": "first"}))["ok"])
            self.assertEqual(await asyncio.wait_for(entered.get(), 3), "当前任务")
            for prompt in ("排队一", "排队二"):
                self.assertTrue((await server._respond({"op": "queue", "task": task, "prompt": prompt}))["ok"])
            self.assertEqual([item["prompt"] for item in store.session_inputs(task)], ["排队一", "排队二"])
            release.set()
            self.assertEqual(await asyncio.wait_for(entered.get(), 3), "排队一")
            self.assertEqual(await asyncio.wait_for(entered.get(), 3), "排队二")
            self.assertEqual(store.session_inputs(task), [])
            async with asyncio.timeout(3):
                while len(store.events(task, "transport_finished")) < 3:
                    await asyncio.sleep(0.01)

    async def test_branch_copies_only_the_selected_prefix(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(Path(directory) / "app.db")
            task = store.new_task(directory, "原处理")
            first = store.add_message(task, {"role": "user", "content": "第一轮"})
            answer = store.add_message(task, {"role": "assistant", "content": "第一轮答复"})
            store.add_message(task, {"role": "user", "content": "后续分支"})
            server = LocalSessionServer(store, "token", None)
            fork = await server._respond({"op": "branch", "task": task, "message_id": answer, "mode": "fork"})
            self.assertTrue(fork["ok"], fork)
            self.assertEqual([record["content"] for record in store.messages(fork["task"]["id"])], ["第一轮", "第一轮答复"])
            self.assertEqual(len(store.messages(task)), 3)
            regen = await server._respond({"op": "branch", "task": task, "message_id": first, "mode": "regenerate"})
            self.assertEqual(regen["prompt"], "第一轮")
            self.assertEqual(store.messages(regen["task"]["id"]), [])

    async def test_reasoning_and_steer_skip_pending_tools_without_losing_the_turn(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(Path(directory) / "app.db")
            task = store.new_task(directory, "转向")
            seen = []
            requests = []

            def respond(request):
                requests.append(json.loads(request.content)["messages"])
                choice = {"delta": {"content": "已按补充说明继续"}} if len(requests) > 1 else {"delta": {
                    "reasoning_content": "已找到两种方案",
                    "tool_calls": [
                        {"index": index, "id": str(index), "function": {"name": name, "arguments": "{}"}}
                        for index, name in enumerate(("first", "second"))
                    ],
                }}
                return httpx.Response(200, text=f"data: {json.dumps({'choices': [choice]})}\n\ndata: [DONE]\n\n")

            async def invoke(name, arguments, *, call_id):
                seen.append(name)
                return "已执行"

            async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
                server = LocalSessionServer(store, "token", None)
                server._runs[task] = object()
                async def tool(name, arguments, *, call_id):
                    result = await invoke(name, arguments, call_id=call_id)
                    await server._respond({"op": "steer", "task": task, "prompt": "改为只检查"})
                    return result
                config = ModelConnection("fixture", "https://test.invalid/v1", "fixture")
                answer = await Agent(store, client).loop(
                    config, "", "项目规则", [{"role": "user", "content": "开始"}], [], tool,
                    lambda kind, data: store.event(task, None, kind, data), lambda *_: None,
                    lambda messages: store.add_messages(task, messages), steer=server.steering(task))
            self.assertEqual(seen, ["first"])
            self.assertEqual(answer, "已按补充说明继续")
            self.assertIn("改为只检查", requests[-1][-1]["content"])
            self.assertIn("未执行", requests[-1][-2]["content"])
            self.assertTrue(store.events(task, "reasoning_delta"))
            self.assertTrue(store.events(task, "reasoning_end"))
