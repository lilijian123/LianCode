"""Exercise the budget at the HTTP boundary, including a change of model mid-turn."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

import httpx

from liancode.agent import Agent, ModelConnection
from liancode.memory.context import context, size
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

    async def test_usage_calibrates_the_next_turn_and_resets_after_compaction(self):
        config = model("small", 8192, tools=False)
        await self.run_model(config, "第一轮" * 200, respond=lambda _: answer(usage={"prompt_tokens": 6200}))
        self.store = Store(self.store.path)

        def respond(frame):
            if "会话压缩" in frame["messages"][0]["content"]:
                return answer({"content": "保留第一轮决定"}, usage={"prompt_tokens": 7100})
            return answer()

        self.assertEqual(await self.run_model(config, "继续", respond=respond), "已完成")
        self.assertEqual(len(self.frames), 3)
        self.assertIn("保留第一轮决定", self.frames[-1]["messages"][0]["content"])
        self.assertEqual(self.frames[-1]["messages"][-1]["content"], "继续")
        self.assertLess(self.windows()[-1]["input_tokens"], 1500)

    async def test_correction_is_based_on_raw_estimate_and_does_not_follow_a_model_switch(self):
        config = model("small", 8192, tools=False)
        for used in (3200, 3400):
            await self.run_model(config, respond=lambda _: answer(usage={"prompt_tokens": used}))
        self.assertAlmostEqual(self.windows()[-2]["input_tokens"], 3200, delta=100)
        await self.run_model(config)
        self.assertAlmostEqual(self.windows()[-1]["input_tokens"], 3400, delta=100)
        await self.run_model(config, respond=lambda _: answer(usage={"prompt_tokens": 6200}))
        await self.run_model(model("other", 8192, tools=False))
        self.assertLess(self.windows()[-1]["input_tokens"], 1500)
        self.assertFalse(self.store.events(self.task, "compaction"))

    async def test_calibration_shrinks_optional_history_but_keeps_the_latest_receipt_notice(self):
        def respond(frame):
            if len(self.frames) == 1:
                return answer({"tool_calls": [{"index": 0, "id": "list", "function": {
                    "name": "list_files", "arguments": '{"path":"."}'}}]}, usage={"prompt_tokens": 7150})
            return answer()

        self.assertEqual(await self.run_model(model("small", 8192), respond=respond), "已完成")
        self.assertIn("先核实结果", self.frames[-1]["messages"][0]["content"])
        self.assertEqual(self.frames[-1]["messages"][-1]["content"], "你好")

    async def test_compaction_keeps_real_tool_status_across_restart_and_repeated_summaries(self):
        config = model("test", 16384)
        (self.project / "a.txt").write_text("文件原文", encoding="utf-8")
        calls = [{"index": 0, "id": "a", "function": {"name": "read_file", "arguments": '{"path":"a.txt"}'}},
                 {"index": 1, "id": "b", "function": {
                     "name": "write_file", "arguments": '{"path":"b.txt","text":"proposed"}'}}]
        status = await self.run_model(config, respond=lambda _: answer({"tool_calls": calls})
                                      if len(self.frames) == 1 else answer())
        self.assertEqual(status, "已拒绝")
        for _ in range(2):
            self.assertEqual(await self.run_model(config, "/compact"), "已完成")
            self.store = Store(self.store.path)
        await self.run_model(config, "接着做")
        summary = self.frames[-1]["messages"][0]["content"]
        self.assertIn("近期工具执行记录", summary)
        evidence = json.loads(summary.split("近期工具执行记录\n")[-1])
        self.assertEqual(evidence, [
            {"name": "read_file", "path": "a.txt", "status": "completed"},
            {"name": "write_file", "path": "b.txt", "status": "denied"},
        ])
        self.assertNotIn("proposed", summary)
        self.assertNotIn("文件原文", summary)

    def test_oversized_batch_leaves_notice_when_even_call_ids_cannot_fit(self):
        user = {"role": "user", "content": "读文件"}
        calls = [{"id": str(i), "type": "function", "function": {"name": "read_file", "arguments": "{}"}}
                 for i in range(20)]
        history = [user, {"role": "assistant", "content": "", "tool_calls": calls},
                   *[{"role": "tool", "tool_call_id": call["id"], "content": "已读取"} for call in calls]]
        messages = context("规则", history, [], 300)
        self.assertIn("已截断", messages[0]["content"])
        self.assertIn("20", messages[0]["content"])
        self.assertEqual(messages[1:], [user])
        self.assertLess(size(messages), 300)

    async def test_latest_batch_shares_remaining_budget_without_losing_receipts(self):
        calls = []
        for index in range(5):
            name = f"{index}.txt"
            (self.project / name).write_text(f"开始{index}" + "资料" * 700 + f"末尾{index}", encoding="utf-8")
            calls.append({"index": index, "id": name, "function": {
                "name": "read_file", "arguments": json.dumps({"path": name})}})

        def respond(frame):
            return answer({"tool_calls": calls}) if len(self.frames) == 1 else answer()

        for limit in (4096, 8192, 32768):
            with self.subTest(limit=limit):
                self.task = self.store.new_task(str(self.project), "读文件")
                self.frames.clear()
                status = await self.run_model(model("test", limit), "阅读这五个文件", respond=respond)
                self.assertEqual(status, "已完成")
                first, followup = self.frames
                self.assertIn(first["messages"][-1], followup["messages"])
                receipts = [m for m in followup["messages"] if m["role"] == "tool"]
                self.assertEqual([m["tool_call_id"] for m in receipts], [call["id"] for call in calls])
                raw = [m for m in self.store.messages(self.task) if m["role"] == "tool"]
                self.assertEqual(len(raw), 5)
                for i, receipt in enumerate(receipts):
                    self.assertIn(f"开始{i}", receipt["content"])
                    self.assertIn(f"末尾{i}", receipt["content"])
                    self.assertIn("资料" * 700, raw[i]["content"])
                    self.assertNotIn("evidence", receipt)
                    if limit == 32768:
                        self.assertEqual(dict(receipt, evidence={"name": "read_file", "path": f"{i}.txt",
                                                                "status": "completed"}), raw[i])
                    else:
                        self.assertIn("已截断", receipt["content"])
                window = self.windows()[-1]
                self.assertLessEqual(window["input_tokens"] + window["response_reserved"], limit)
                if limit == 8192:
                    self.assertGreater(len(receipts[0]["content"]), 800)

    async def test_4k_loads_only_requested_extra_tools_and_keeps_disabled_tools_hidden(self):
        self.store.save("disabled_tools", "create_pptx", True)
        self.store.save("workbench", "mcp_enabled", False)

        def respond(frame):
            if len(self.frames) == 1:
                return answer({"tool_calls": [{"index": 0, "id": "load", "function": {
                    "name": "discover_tools", "arguments": '{"names":["create_docx","todo_list"]}'}}]})
            return answer()

        status = await self.run_model(model("small", 4096), respond=respond)
        self.assertEqual(status, "已完成")
        first, second = [{item["function"]["name"]: item["function"] for item in frame["tools"]}
                         for frame in self.frames]
        self.assertTrue({"read_file", "write_file", "run_tests", "discover_tools"} <= first.keys())
        self.assertFalse({"create_docx", "todo_list", "team_spawn", "cron_create"} & first.keys())
        self.assertNotIn("create_pptx", str(first["discover_tools"]))
        self.assertEqual(second.keys() - first.keys(), {"create_docx", "todo_list"})
        self.assertNotIn("create_pptx", second)
        self.assertEqual(self.store.events(self.task, "tool_finished")[0]["data"]["status"], "completed")
        self.approve.assert_not_awaited()

    async def test_discovery_does_not_grant_disabled_tools_or_leak_into_the_next_run(self):
        self.store.save("disabled_tools", "create_docx", True)

        def respond(frame):
            if len(self.frames) <= 2:
                name = "create_docx" if len(self.frames) == 1 else "team_list"
                return answer({"tool_calls": [{"index": 0, "id": name, "function": {
                    "name": "discover_tools", "arguments": json.dumps({"names": [name]})}}]})
            return answer()

        config = model("normal", 32768)
        self.assertEqual(await self.run_model(config, respond=respond), "已完成")
        self.assertEqual(await self.run_model(config), "已完成")
        names = [{tool["function"]["name"] for tool in frame["tools"]} for frame in self.frames]
        self.assertEqual(["team_list" in items for items in names], [False, False, True, False])
        self.assertFalse(any("create_docx" in items for items in names))
        self.assertEqual([row["data"]["status"] for row in self.store.events(self.task, "tool_finished")],
                         ["failed", "completed"])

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
