"""Exercise the budget at the HTTP boundary, including a change of model mid-turn."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

import httpx

from liancode.agent import Agent, ModelConnection
from liancode.memory.context import size
from liancode.storage import Store


def answer(delta=None, usage=None):
    body = {"choices": [{"delta": delta or {"content": "收到"}}]}
    if usage:
        body["usage"] = usage
    return httpx.Response(200, text=f"data: {json.dumps(body)}\n\ndata: [DONE]\n\n")


def model(name, limit, *, tools=True, protocol="OpenAI Chat Completions"):
    return ModelConnection(name, f"https://{name}.invalid/v1", name, retries=0, context_tokens=limit,
                           tool_calling=tools, protocol=protocol)


class ModelBudgetTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.project = Path(tmp.name).resolve() / "材料"
        self.project.mkdir()
        self.store = Store(self.project.parent / "session.db")
        self.task = self.store.new_task(str(self.project), "预算")
        self.frames = []
        self.approve = AsyncMock(return_value=False)

    async def run_model(self, config, prompt="你好", *, fallback=None, respond=None, hook=None, images=()):
        def capture(request):
            frame = json.loads(request.content)
            self.frames.append(frame)
            if fallback and frame["model"] == config.model:
                return httpx.Response(503)
            return respond(frame) if respond else answer()

        async with httpx.AsyncClient(transport=httpx.MockTransport(capture)) as client:
            agent = Agent(self.store, client, fallback=(client, fallback, "") if fallback else None)
            if hook:
                agent.hooks.on("BeforeModelRequest", hook)
            return await agent.run(self.task, self.project, config, "", prompt, lambda *_: None,
                                   approve=self.approve, images=images)

    def windows(self):
        return [row["data"] for row in self.store.events(self.task, "context_window")]

    async def test_tool_free_4k_sends_only_visible_messages_without_spurious_compaction(self):
        self.store.add_messages(self.task, [{"role": "user", "content": "上一个问题"},
            {"role": "assistant", "content": "保留这条回答", "thinking": {"text": "中间记录" * 3000}}])
        result = await self.run_model(model("small", 4096, tools=False))
        self.assertEqual(result, "已完成")
        frame, = self.frames
        self.assertNotIn("tools", frame)
        self.assertEqual(frame["messages"][-1], {"role": "user", "content": "你好"})
        self.assertEqual(frame["messages"][-2], {"role": "assistant", "content": "保留这条回答"})
        self.assertFalse(self.store.events(self.task, "compaction"))
        report, = self.windows()
        self.assertLess(report["input_tokens"], 1000)
        self.assertGreater(report["response_reserved"], 0)
        self.assertIn("thinking", self.store.messages(self.task)[1])

    async def test_real_overflow_is_blocked_without_sending_or_dropping_the_prompt(self):
        prompt = "文" * 3800
        self.assertEqual(await self.run_model(model("small", 4096, tools=False), prompt), "失败")
        self.assertEqual(self.frames, [])
        self.assertEqual(self.store.messages(self.task)[0]["content"], prompt)

    async def test_fallback_reselects_history_before_replay_even_without_usage(self):
        self.store.add_messages(self.task, [{"role": "user", "content": "旧材料" * 1600},
                                            {"role": "assistant", "content": "已收到旧材料"}])
        result = await self.run_model(model("first", 32768), fallback=model("backup", 4096, tools=False))
        self.assertEqual(result, "已完成")
        original, retry = self.frames
        self.assertIn("tools", original)
        self.assertNotIn("tools", retry)
        self.assertGreater(size(original["messages"]), 4096)
        self.assertLess(size(retry["messages"]), 4096)
        self.assertEqual(retry["messages"][-1]["content"], "你好")
        self.assertEqual([r["limit"] for r in self.windows()], [32768, 4096])
        self.assertEqual(len(self.store.events(self.task, "model_fallback")), 1)

    async def test_backup_can_enable_tools_and_replans_followup_with_real_usage(self):
        def respond(frame):
            self.assertIn("list_files", [entry["function"]["name"] for entry in frame["tools"]])
            if frame["messages"][-1]["role"] == "tool":
                return answer(usage={"prompt_tokens": 6042, "completion_tokens": 5})
            return answer({"tool_calls": [{"index": 0, "id": "list", "function": {
                "name": "list_files", "arguments": json.dumps({"path": "."})}}]})

        result = await self.run_model(model("first", 4096, tools=False),
                                      fallback=model("backup", 16384), respond=respond)
        self.assertEqual(result, "已完成")
        self.assertEqual([f["model"] for f in self.frames], ["first", "backup", "backup"])
        self.assertNotIn("tools", self.frames[0])
        self.assertEqual([r["limit"] for r in self.windows()], [4096, 16384, 16384, 16384])
        self.assertEqual(self.windows()[-1]["input_tokens"], 6042)
        self.assertFalse(self.windows()[-1]["estimated"])

    async def test_fallback_that_cannot_fit_mandatory_content_is_never_called(self):
        result = await self.run_model(model("first", 32768), "记录" * 2200,
                                      fallback=model("backup", 4096, tools=False))
        self.assertEqual(result, "失败")
        self.assertEqual([f["model"] for f in self.frames], ["first"])

    async def test_hook_growth_is_checked_again_at_the_transport_boundary(self):
        def expand(request):
            return {"messages": [*request["messages"], {"role": "user", "content": "材料" * 4000}]}
        result = await self.run_model(model("test", 8192), hook=expand)
        self.assertEqual(result, "失败")
        self.assertEqual(self.frames, [])

    async def test_hook_and_image_costs_reach_the_context_meter_without_charging_base64_bytes(self):
        def prepend(request):
            rule = {"role": "system", "content": "用户选择的规则" * 100}
            return {"messages": [rule, *request["messages"]]}

        config = model("vision", 4096, tools=False)
        config.vision = True
        result = await self.run_model(config, hook=prepend, images=["data:image/png;base64," + "A" * 15000])
        self.assertEqual(result, "已完成")
        payload, = self.frames
        self.assertEqual(len(payload["messages"][-1]["content"]), 2)
        report, = self.windows()
        self.assertGreater(report["input_tokens"], 1600)
        self.assertLess(report["input_tokens"], 4096 - report["response_reserved"])
        self.assertEqual(sum(v["tokens"] for v in report["breakdown"].values()), 4096)

    async def test_anthropic_completion_reservation_fits_the_actual_input(self):
        def respond(payload):
            return httpx.Response(200, text='data: {"type":"content_block_delta","index":0,'
                                  '"delta":{"type":"text_delta","text":"完成"}}\n\n'
                                  'data: {"type":"message_stop"}\n\n')

        config = model("anthropic", 4096, tools=False, protocol="Anthropic Messages")
        self.assertEqual(await self.run_model(config, respond=respond), "已完成")
        frame, = self.frames
        cost = size({name: frame[name] for name in ("messages", "system")})
        self.assertEqual(self.windows()[-1]["input_tokens"], cost)
        self.assertGreater(frame["max_tokens"], 0)
        self.assertLessEqual(frame["max_tokens"] + cost, 4096)
