import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

from liancode.agent import Agent, Hooks, ModelConnection
from liancode.agent.desktop_notifications import completion_title
from liancode.agent.providers import Providers
from liancode.agent.transport import LocalSessionServer
from liancode.storage import Store


def reply(text):
    return {"role": "assistant", "content": text}, {}


def batch(*tools):
    calls = [{"id": str(index), "type": "function", "function": {"name": name, "arguments": args}}
             for index, (name, args) in enumerate(tools)]
    return {"role": "assistant", "content": "", "tool_calls": calls}, {}


def write_code(text, path="calc.py"):
    return ("write_file", json.dumps({"path": path, "text": text}))


def shell(command):
    return ("run_command", json.dumps({"path": ".", "command": command}))


REMOVE = "Remove-Item -LiteralPath" if os.name == "nt" else "rm --"


def probe(expected="6", path="calc.py"):
    return ("run_tests", json.dumps({"path": path, "probe": {
        "code": "import runpy\nprint(runpy.run_path(target)['double'](3))", "expected": expected}}))


class LoopOutcomeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        root = Path(work.name).resolve()
        self.project = root / "project"
        self.project.mkdir()
        self.store = Store(root / "data.db")
        self.task = self.store.new_task(str(self.project), "检查")
        self.config = ModelConnection("fixture", "https://test.invalid/v1", "fixture")
        self.hooks = Hooks()
        self.agent = Agent(self.store, None, self.hooks)
        self.approve = AsyncMock(return_value=False)

    async def execute(self, *answers, prompt="检查", direct=None):
        self.agent.request = AsyncMock(side_effect=answers)
        return await self.agent.run(self.task, self.project, self.config, "", prompt,
                                    lambda *_: None, approve=self.approve, direct=direct)

    def last(self, kind):
        return self.store.events(self.task, kind)[-1]["data"]

    async def test_full_mode_repairs_and_retests_without_approval_requests(self):
        self.agent.request = AsyncMock(side_effect=[
            batch(write_code("def double(n): return n + 1"), probe()),
            batch(write_code("def double(n): return 2 * n"), probe()), reply("已修复")])
        result = await self.agent.run(self.task, self.project, self.config, "", "检查",
                                      lambda *_: None, approve=self.approve, permission_mode="full")
        self.assertEqual(result, "已完成", self.last("state"))
        self.assertIn("完全访问权限", self.agent.request.await_args_list[0].args[2][0]["content"])
        self.assertEqual([r["data"]["status"] for r in self.store.events(self.task, "verification")],
                         ["failed", "completed"])
        self.assertFalse(self.store.events(self.task, "approval_requested"))
        self.approve.assert_not_awaited()

    async def test_single_file_missing_tests_requires_a_fresh_behavior_check(self):
        self.approve.return_value = True
        result = await self.execute(
            batch(write_code("def double(n): return n * 2"), ("run_tests", "{}")),
            reply("已经完成"), batch(probe()), reply("实测通过"))
        self.assertEqual(result, "已完成", self.last("state"))
        self.assertEqual(self.agent.request.await_count, 4)
        prompt = self.agent.request.await_args_list[0].args[2][0]["content"]
        self.assertIn("行为验证", prompt)
        followup = self.agent.request.await_args_list[2].args[2][-1]
        self.assertIn("calc.py", followup["content"])
        self.assertIn("probe", followup["content"])
        evidence = self.last("verification")
        self.assertEqual((evidence["kind"], evidence["target"], evidence["status"], evidence["exit_code"]),
                         ("behavior", "calc.py", "completed", 0))
        self.assertEqual(evidence["tool_id"], self.last("tool_finished")["id"])
        self.assertEqual(sorted(p.name for p in self.project.iterdir()), ["calc.py"])
        self.assertIn("runpy.run_path", str(self.approve.await_args.args[0]))
        self.assertNotIn("probe", str(evidence))

    async def test_failed_observation_with_exit_zero_is_repaired_and_retested(self):
        self.approve.return_value = True
        result = await self.execute(
            batch(write_code("def double(n): return n + 1"), probe()), reply("没问题"),
            batch(write_code("def double(n): return 2 * n"), probe()), reply("已修复"))
        self.assertEqual(result, "已完成", self.last("state"))
        events = [row["data"] for row in self.store.events(self.task, "verification")]
        self.assertEqual([(e["status"], e["exit_code"]) for e in events], [("failed", 0), ("completed", 0)])
        receipts = self.store.events(self.task, "tool_finished")
        self.assertIn("实际", receipts[1]["data"]["output"])
        self.assertIn("4", receipts[1]["data"]["output"])
        self.assertIn("修复", self.agent.request.await_args_list[2].args[2][-1]["content"])

    async def test_detecting_no_test_runner_before_writing_does_not_poison_later_probes(self):
        self.approve.return_value = True
        result = await self.execute(batch(("run_tests", "{}")), batch(write_code("def double(n): return 2*n")),
                                    batch(probe("7")), batch(probe()), reply("已验证"))
        self.assertEqual(result, "已完成", self.last("state"))
        self.assertEqual([r["data"]["status"] for r in self.store.events(self.task, "verification")],
                         ["unavailable", "failed", "completed"])

    async def test_probe_cannot_hide_a_real_failed_project_test(self):
        self.approve.return_value = True
        tests = self.project / "tests"
        tests.mkdir()
        (tests / "test_failure.py").write_text("raise AssertionError('wrong')")
        result = await self.execute(batch(write_code("def double(n): return n * 2"),
                                          ("run_tests", "{}"), probe()), reply("通过"))
        self.assertEqual(result, "失败", self.last("state"))
        self.assertIn("run_tests", self.last("state")["detail"])

    async def test_rewrite_and_arbitrary_command_invalidate_completion_and_retries_are_bounded(self):
        self.approve.return_value = True
        result = await self.execute(
            batch(write_code("def double(n): return 2 * n"), probe()),
            batch(write_code("def double(n): return n"), ("run_command", '{"path":".","command":"echo passed"}')),
            reply("已通过"), reply("已经通过"), reply("还是通过"))
        self.assertEqual(result, "已暂停", self.last("state"))
        self.assertIn("未验证", self.last("state")["detail"])
        self.assertEqual(self.agent.request.await_count, 5)
        self.assertEqual(len(self.store.events(self.task, "verification")), 1)

    async def test_denied_probe_never_runs_or_reprompts(self):
        self.approve.side_effect = [True, False]
        result = await self.execute(batch(write_code("pass"), probe()), reply("没有执行"))
        self.assertEqual(result, "已拒绝", self.last("state"))
        self.assertEqual(self.last("verification")["status"], "denied")
        self.assertIsNone(self.last("verification")["exit_code"])
        self.assertFalse(self.store.events(self.task, "check"))
        self.assertEqual(self.store.messages(self.task)[-1]["content"], "没有执行")

    async def test_failed_behavior_is_not_hidden_by_a_different_file_or_by_retry_exhaustion(self):
        self.approve.return_value = True
        result = await self.execute(
            batch(write_code("def double(n): return 4"), probe(),
                  write_code("def double(n): return 6", "ok.py"), probe(path="ok.py")),
            reply("完成"), reply("完成"), reply("完成"))
        self.assertEqual(result, "失败")
        self.assertIn("calc.py", self.last("state")["detail"])
        self.assertEqual(len(self.store.events(self.task, "verification_requested")), 2)

    async def test_rejected_check_takes_priority_over_repair_after_a_failure(self):
        self.approve.side_effect = [True, True, True, False]
        result = await self.execute(batch(write_code("def double(n): return 4"), probe(),
                                          write_code("pass", "other.py"), probe(path="other.py")), reply("已拒绝"))
        self.assertEqual(result, "已拒绝", self.last("state"))
        self.assertFalse(self.store.events(self.task, "verification_requested"))

    async def test_project_tests_only_cover_edits_in_their_own_directory(self):
        self.approve.return_value = True
        tests = self.project / "part/tests"
        tests.mkdir(parents=True)
        (tests / "test_x.py").write_text("import unittest\nclass T(unittest.TestCase):\n def test_ok(self): pass")
        result = await self.execute(batch(write_code("x = 1", "part/x.py"), write_code("def double(n): return 2*n"),
                                          ("run_tests", '{"path":"part"}')), reply("完成"), batch(probe()), reply("通过"))
        self.assertEqual(result, "已完成", self.last("state"))
        feedback = self.agent.request.await_args_list[2].args[2][-1]["content"]
        self.assertIn("calc.py", feedback)
        self.assertNotIn("x.py", feedback)
        self.assertEqual([e["data"]["kind"] for e in self.store.events(self.task, "verification")],
                         ["project", "behavior"])

    async def test_background_command_runs_with_diff_baseline_disabled(self):
        self.store.save("workbench", "diff_baseline", False)
        self.approve.return_value = True
        status = await self.execute(direct=("background_start", {
            "label": "检查", "command": "echo background-ok", "path": ".",
        }))
        self.assertEqual(status, "已完成")
        job = self.last("background_result")
        self.assertEqual(job["status"], "completed", job["result"])
        self.assertIn("background-ok", job["result"])
        self.assertFalse(self.store.events(self.task, "review"))

    async def test_direct_failure_and_refusal_preserve_tool_receipt_but_not_success(self):
        failed = await self.execute(direct=("read_file", {"path": "missing.txt"}))
        self.assertEqual(failed, "失败")
        self.assertEqual(self.last("session_ended")["reason"], "failed")
        self.assertEqual(self.last("tool_finished")["status"], "failed")
        self.assertIn("read_file", self.last("state")["detail"])
        self.assertEqual(self.store.messages(self.task)[-1]["content"], self.last("tool_finished")["output"])

        denied = await self.execute(direct=("write_file", {"path": "new.txt", "text": "sample"}))
        self.assertEqual(denied, "已拒绝")
        self.assertEqual(self.last("session_ended")["reason"], "denied")
        self.assertEqual(self.last("tool_finished")["status"], "denied")
        self.assertFalse((self.project / "new.txt").exists())
        self.approve.assert_awaited_once()
        self.agent.request.assert_not_awaited()

    async def test_unavailable_explicit_delegate_fails(self):
        self.assertEqual(await self.execute(prompt="/agent absent\n检查"), "失败")

    async def test_denied_write_overrides_false_success_even_with_an_active_goal(self):
        write = ("write_file", '{"path":"result.txt","text":"new"}')
        verdict = reply('{"ok":true,"reason":"模型声称写入成功"}')
        result = await self.execute(batch(write), reply("已写入 result.txt"), verdict,
                                    prompt="/goal 创建 result.txt")
        self.assertFalse((self.project / "result.txt").exists())
        self.assertEqual(result, "已拒绝")
        self.assertEqual(self.last("goal_status")["status"], "active")
        self.assertEqual(self.last("session_ended")["reason"], "denied")
        self.assertEqual(self.store.messages(self.task)[-1]["content"], "已写入 result.txt")
        self.assertEqual(self.agent.request.await_count, 2)

    async def test_success_on_another_file_does_not_clear_denial(self):
        self.approve.side_effect = [False, True]
        actions = batch(("write_file", '{"path":"a.txt","text":"a"}'),
                        ("write_file", '{"path":"b.txt","text":"b"}'))
        self.assertEqual(await self.execute(actions, reply("处理完毕")), "已拒绝")
        self.assertTrue((self.project / "b.txt").is_file())
        self.assertFalse((self.project / "a.txt").exists())

    async def test_successful_write_to_same_target_recovers_failed_edit(self):
        self.approve.return_value = True
        result = await self.execute(batch(("edit_file", '{"path":"a.txt","old_text":"a","new_text":"b"}')),
                                    batch(("write_file", '{"path":"./a.txt","text":"b"}')), reply("补写完成"))
        self.assertEqual(result, "已完成")
        self.assertEqual((self.project / "a.txt").read_text(), "b")

    async def test_cleanup_after_successful_test_retires_the_edited_temporary_file(self):
        self.approve.return_value = True
        script = self.project / "check.py"
        script.write_text("assert 2 + 2 == 5")
        edit = ("edit_file", '{"path":"check.py","old_text":"5","new_text":"4"}')
        result = await self.execute(batch(edit), batch(shell("python check.py")),
                                    batch(shell(f"{REMOVE} check.py")), reply("检查通过，已清理"))
        self.assertFalse(script.exists())
        self.assertEqual([e["data"]["status"] for e in self.store.events(self.task, "tool_finished")],
                         ["completed", "completed", "completed"])
        self.assertEqual(result, "已完成", self.last("state"))
        self.assertFalse(self.store.events(self.task, "verification_requested"))

    async def test_cleanup_keeps_verification_for_remaining_source(self):
        self.approve.return_value = True
        result = await self.execute(batch(write_code("def double(n): return n * 2"), write_code("pass", "scratch.py")),
                                    batch(shell(f"{REMOVE} scratch.py")), reply("完成"), batch(probe()), reply("通过"))
        self.assertEqual(result, "已完成", self.last("state"))
        self.assertEqual(self.last("verification_requested")["files"], ["calc.py"])

    async def test_failed_cleanup_is_not_excused_by_a_later_successful_command(self):
        self.approve.return_value = True
        result = await self.execute(batch(write_code("pass")), batch(shell(f"{REMOVE} calc.py; exit 1")),
                                    batch(shell("echo done")), reply("完成"))
        self.assertEqual(result, "失败")
        self.assertIn("calc.py", self.last("state")["detail"])

    async def test_missing_output_at_stop_invalidates_successful_write_after_hook_rewrite(self):
        self.approve.return_value = True
        self.hooks.on("PreToolUse", lambda info: dict(info, arguments={"path": "actual.txt", "text": "v"}))
        (self.project / "requested.txt").write_text("old")

        def remove_output(report):
            (self.project / "actual.txt").unlink()

        self.hooks.on("PostToolUse", remove_output)
        result = await self.execute(batch(("write_file", '{"path":"requested.txt","text":"v"}')), reply("写完了"))
        self.assertEqual(self.last("tool_finished")["status"], "completed")
        self.assertEqual(result, "失败")
        self.assertIn("write_file", self.last("state")["detail"])
        self.assertIn("actual.txt", self.last("state")["detail"])

    async def test_failed_test_command_cannot_be_reported_as_passing(self):
        self.approve.return_value = True
        tests = self.project / "tests"
        tests.mkdir()
        (tests / "test_fixture.py").write_text("raise AssertionError('fixture failure')", encoding="utf-8")
        result = await self.execute(batch(("run_tests", "{}")), reply("测试通过"))
        self.assertEqual(self.last("tool_finished")["status"], "failed")
        self.assertIn("退出码", self.last("tool_finished")["output"])
        self.assertEqual(result, "失败")
        self.assertEqual(self.last("session_ended")["reason"], "failed")
        self.assertIn("run_tests", self.last("state")["detail"])

    async def test_goal_evaluation_error_pauses_and_future_turn_can_verify(self):
        result = await self.execute(reply("已检查"), reply("invalid"), prompt="/goal 验证")
        self.assertEqual(result, "已暂停")
        self.assertIn("目标评估失败", self.last("state")["detail"])
        self.assertNotIn("Expecting value", self.last("state")["detail"])
        self.assertEqual(self.last("goal_status")["status"], "active")
        self.assertEqual(self.last("session_ended")["reason"], "paused")
        self.assertEqual(completion_title(result, 31), "任务已暂停")
        success = reply(json.dumps({"ok": True, "reason": "验证通过"}))
        self.assertEqual(await self.execute(reply("已复查"), success), "已完成")

    async def test_goal_evaluation_block_limit_and_impossible_do_not_complete(self):
        blocked = reply(json.dumps({"ok": False, "reason": "缺少证据"}))
        result = await self.execute(*([reply("检查"), blocked] * 4), prompt="/goal 验证")
        self.assertEqual(result, "已暂停")
        self.assertIn("连续验证上限", self.last("state")["detail"])
        impossible = reply(json.dumps({"ok": False, "reason": "前提不存在", "impossible": True}))
        self.assertEqual(await self.execute(reply("无法处理"), impossible), "失败")
        self.assertEqual(self.last("goal_status")["status"], "impossible")
        self.assertIn("目标无法完成", self.last("state")["detail"])
        self.assertNotIn("前提不存在", self.last("state")["detail"])

    async def test_same_error_on_equivalent_json_pauses_mid_batch_and_retains_receipts(self):
        one = ("read_file", '{"path":"missing","max_lines":3}')
        two = ("read_file", '{ "max_lines": 3, "path": "missing" }')
        write = ("write_file", '{"path":"later.txt","text":"later"}')
        result = await self.execute(batch(one), batch(two), batch(one, write))
        self.assertEqual(result, "已暂停")
        self.assertEqual(self.agent.request.await_count, 3)
        self.assertIn("read_file", self.last("state")["detail"])
        self.assertNotIn("missing", self.last("state")["detail"])
        self.assertEqual(len(self.store.events(self.task, "tool_finished")), 3)
        self.approve.assert_not_awaited()
        reopened = Store(self.store.path)
        reopened.interrupt_unfinished()
        self.assertEqual(reopened.events(self.task, "state")[-1]["data"]["status"], "已暂停")
        receipts = [message for message in reopened.messages(self.task) if message["role"] == "tool"]
        self.assertEqual(len(receipts), 4)
        self.assertIn("未执行", receipts[-1]["content"])
        self.assertNotIn("无法确认", receipts[-1]["content"])
        self.assertEqual(await self.execute(batch(one), batch(one), batch(("list_files", '{"path":"."}')),
                                            reply("已确认")), "已完成")

    async def test_malformed_arguments_use_original_input_and_pause_before_round_limit(self):
        result = await self.execute(*(batch(("read_file", value)) for value in ("{a", "{a", "{b", "{b", "{b")))
        self.assertEqual(result, "已暂停")
        self.assertEqual(self.agent.request.await_count, 5)
        self.assertEqual(len(self.store.events(self.task, "model_format_retry")), 5)
        self.assertFalse(self.store.events(self.task, "tool_finished"))
        for row in self.store.messages(self.task):
            if row.get("tool_calls"):
                self.assertEqual(row["tool_calls"][0]["function"]["arguments"], "{}")

    async def test_changed_arguments_and_success_reset_failed_attempts_without_extra_verification(self):
        first = ("read_file", '{"path":"x","max_lines":0}')
        second = ("read_file", '{"path":"y","max_lines":0}')
        success = ("list_files", '{"path":"."}')
        sequence = [first, first, second, second, success, second, second, success]
        result = await self.execute(*(batch(tool) for tool in sequence), reply("已找到文件"))
        self.assertEqual(result, "已完成")
        self.assertEqual(self.agent.request.await_count, len(sequence) + 1)
        self.assertEqual(await self.execute(reply("你好")), "已完成")
        self.agent.request.assert_awaited_once()

    async def test_changed_error_resets_repetitions(self):
        errors = iter(("A", "A", "B", "B"))
        self.hooks.on("PostToolUse", lambda report: dict(report, output=next(errors))
                      if report["status"] == "failed" else report)
        result = await self.execute(*(batch(("read_file", '{"path":"x"}')) for _ in range(4)),
                                    batch(("list_files", '{"path":"."}')), reply("已确认"))
        self.assertEqual(result, "已完成")
        self.assertEqual([item["data"]["output"] for item in self.store.events(self.task, "tool_finished")][:4],
                         ["A", "A", "B", "B"])

    async def test_untrusted_tool_name_and_arguments_are_not_echoed_in_pause_detail(self):
        untrusted = ("A secret in an unknown tool name", '{"note":"sensitive value"}')
        result = await self.execute(*(batch(untrusted) for _ in range(3)))
        self.assertEqual(result, "已暂停")
        self.assertNotIn("secret", self.last("state")["detail"])
        self.assertNotIn("sensitive", self.last("state")["detail"])

    async def test_long_identical_errors_pause_even_when_receipt_links_differ(self):
        self.hooks.on("PostToolUse", lambda report: dict(report, output="X" * 15000))
        result = await self.execute(*(batch(("read_file", '{"path":"x"}')) for _ in range(3)))
        self.assertEqual(result, "已暂停")
        receipts = [message["content"] for message in self.store.messages(self.task) if message["role"] == "tool"]
        self.assertEqual(len(set(receipts)), 3)
        self.assertTrue(all("完整工具结果" in text for text in receipts))

    async def test_interactive_runs_ignore_default_legacy_and_custom_round_limits(self):
        for settings in ({}, {"max_rounds": 12}, {"max_rounds": 1}):
            with self.subTest(settings=settings):
                self.config = Providers.connection(
                    {"id": "local", "endpoint": "https://test.invalid/v1", "protocol": "openai"},
                    {"id": "fixture", "context_tokens": None, **settings})
                reads = [batch(("list_files", '{"path":"."}')) for _ in range(25)]
                result = await self.execute(*reads, reply("检查完成"))
                self.assertEqual(result, "已完成", self.last("state"))
                self.assertEqual(self.store.messages(self.task)[-1]["content"], "检查完成")

    async def test_interactive_agent_command_ignores_model_round_limit(self):
        self.config.max_rounds = 1
        self.store.save("agents", "reader", {"enabled": True, "role": "检查", "tools": ["list_files"]})
        result = await self.execute(batch(("list_files", '{"path":"."}')), reply("已检查"),
                                    prompt="/agent reader\n检查")
        self.assertEqual(result, "已完成", self.last("state"))
        self.assertEqual(self.store.messages(self.task)[-1]["content"], "已检查")

    async def test_scheduled_run_keeps_its_default_or_configured_round_limit(self):
        for configured, limit in ((None, 24), (12, 12), (2, 2)):
            with self.subTest(limit=limit):
                if configured is not None:
                    self.config.max_rounds = configured
                reads = [batch(("list_files", '{"path":"."}')) for _ in range(limit)]
                self.agent.request = AsyncMock(side_effect=[*reads, reply("不应超限执行")])
                result = await self.agent.run(self.task, self.project, self.config, "", "定期检查",
                                              lambda *_: None, unattended=True)
                self.assertEqual(result, "已暂停", self.last("state"))
                self.assertIn(f"{limit} 轮", self.last("state")["detail"])
                self.assertEqual(self.store.messages(self.task)[-1]["role"], "tool")
                self.assertEqual(self.last("session_ended")["reason"], "paused")
                self.assertEqual(await self.execute(reply("已检查"), prompt="继续"), "已完成")

    async def test_paused_session_keeps_queue_until_explicit_resume(self):
        server = LocalSessionServer(self.store, "token", None)
        self.store.save("session_inputs", str(self.task), [{"kind": "steer", "prompt": "下一轮"}])
        server._finish_inputs(self.task, "已暂停")
        self.assertEqual(self.store.session_inputs(self.task), [{"kind": "queue", "prompt": "下一轮"}])
        self.assertFalse(server._runs)
