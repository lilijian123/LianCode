import asyncio
import json
import tempfile
import unittest
from pathlib import Path

import httpx

from liancode.agent import Agent, ModelConnection
from liancode.agent.desktop_bridge import DesktopSessionServer, desktop_permission_mode
from liancode.agent.transport import LocalSessionServer
from liancode.storage import Store


class ConversationFlowTests(unittest.IsolatedAsyncioTestCase):
    async def test_desktop_queued_and_unconsumed_steering_inputs_keep_their_own_permissions(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(Path(directory) / "app.db")
            task = store.new_task(directory, "队列权限")
            calls = []

            async def dispatch(_, prompt, emit, approve):
                calls.append((prompt, desktop_permission_mode.get()))
                return "已完成"

            server = DesktopSessionServer(store, "token", dispatch, None)
            for request in (
                {"op": "submit", "prompt": "当前", "permission_mode": "full", "request_id": "first"},
                {"op": "queue", "prompt": "旧输入"},
                {"op": "queue", "prompt": "排队", "permission_mode": "assist"},
                {"op": "steer", "prompt": "下一轮", "permission_mode": "full"},
                {"op": "queue", "prompt": "询问", "permission_mode": "ask"},
            ):
                self.assertTrue((await server._respond(dict(request, task=task)))["ok"])
            async with asyncio.timeout(3):
                while server._runs:
                    await asyncio.sleep(0.01)
            self.assertEqual(calls, [("当前", "full"), ("旧输入", "ask"), ("排队", "assist"),
                                     ("下一轮", "full"), ("询问", "ask")])

    async def test_desktop_idle_steer_and_manual_queue_resume_use_sent_permissions(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(Path(directory) / "app.db")
            task = store.new_task(directory, "继续权限")
            calls = []

            async def dispatch(_, prompt, emit, approve):
                server.steering(task)(True)
                calls.append((prompt, desktop_permission_mode.get()))
                return "已暂停"

            server = DesktopSessionServer(store, "token", dispatch, None)
            for op, prompt, mode in (("steer", "当前", "assist"), ("steer", "中途补充", "full"), ("queue", "继续", "full")):
                self.assertTrue((await server._respond({"op": op, "task": task, "prompt": prompt,
                                                        "permission_mode": mode}))["ok"])
            await server._runs[task]
            self.assertEqual(await server._respond({"op": "queue_next", "task": task}), {"ok": True, "started": True})
            await server._runs[task]
            self.assertEqual(calls, [("当前", "assist"), ("继续", "full")])
            self.assertEqual(store.session_inputs(task), [])

    async def test_invalid_or_non_desktop_queue_permissions_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(Path(directory) / "app.db")
            task = store.new_task(directory, "权限校验")
            for server, mode in ((DesktopSessionServer(store, "token", None, None), "other"),
                                 (LocalSessionServer(store, "token", None), "full")):
                server._runs[task] = object()
                for op in ("queue", "steer"):
                    self.assertEqual(await server._respond({"op": op, "task": task, "prompt": "排队",
                                                            "permission_mode": mode}),
                                     {"ok": False, "error": "invalid_request"})
            self.assertEqual(store.session_inputs(task), [])

    async def test_local_server_does_not_apply_a_saved_desktop_permission(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(Path(directory) / "app.db")
            task = store.new_task(directory, "本地队列")
            store.save("session_inputs", str(task), [
                {"id": "desktop", "kind": "queue", "prompt": "排队", "permission_mode": "full"},
            ])

            async def dispatch(_, prompt, emit, approve):
                return desktop_permission_mode.get()

            server = LocalSessionServer(store, "token", dispatch)
            await server._respond({"op": "queue_next", "task": task})
            self.assertEqual(await server._runs[task], "ask")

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
