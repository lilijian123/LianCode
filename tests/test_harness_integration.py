import asyncio
import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

import httpx

from liancode.agent import Agent, Hooks, ModelConnection
from liancode.agent.capabilities import Capabilities
from liancode.collaboration.schedule import CronScheduler, ScheduledRunStopped
from liancode.extensions.skills import Skills
from liancode.storage import Store
from liancode.tools import Tools


def stream_reply(delta):
    return httpx.Response(200, text="data: " + json.dumps({"choices": [{"delta": delta}]}) + "\n\ndata: [DONE]\n\n")


class HarnessIntegrationTest(unittest.IsolatedAsyncioTestCase):
    async def test_s01_indexes_yaml_frontmatter_and_loads_body_on_demand(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory).resolve()
            path = project / ".harness" / "skills" / "review" / "SKILL.md"
            path.parent.mkdir(parents=True)
            header = (
                "---\nname: review\ndescription: >-\n  Review code: inspect\n  the diff first.\n"
                "triggers:\n  - review changes\nrequires_tools: [read_file]\n---\n"
            )
            path.write_text(header + "ORIGINAL_BODY", encoding="utf-8")
            store = Store(project / "db")
            store.save("skills", "manual", {"enabled": True, "description": "Manual", "body": "Stored body"})
            skills = Skills(store, project)

            self.assertIn("Review code: inspect the diff first.", skills.listing())
            self.assertNotIn("ORIGINAL_BODY", skills.listing())
            metadata = skills.metadata["review"]
            self.assertEqual(metadata.triggers, ("review changes",))
            self.assertEqual(metadata.requires_tools, ("read_file",))
            self.assertEqual(skills.metadata["manual"].triggers, ())
            self.assertEqual(await skills.load({"name": "manual"}), "Stored body")
            path.write_text(header + "UPDATED_BODY", encoding="utf-8")
            self.assertIn("UPDATED_BODY", await skills.load({"name": "review"}))

    async def test_s01_rejects_invalid_metadata_and_unknown_tools(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory).resolve()
            root = project / ".harness" / "skills"
            for name, extra in {
                "bad-triggers": "triggers: review",
                "bad-tool-type": "requires_tools: [4]",
                "unknown-tool": "requires_tools: [missing_tool]",
                "unknown-field": "trigger: [review]",
                "unsafe-yaml": "triggers: !!python/tuple [review]",
                "known-tool": "requires_tools: [read_file]",
            }.items():
                path = root / name / "SKILL.md"
                path.parent.mkdir(parents=True)
                path.write_text(f"---\nname: {name}\ndescription: Valid\n{extra}\n---\nBODY", encoding="utf-8")
            store = Store(project / "db")
            tools = Tools(project, None, lambda *_: None, store)
            self.assertEqual(set(Skills(store, project).skills), {"known-tool", "unknown-tool"})
            skills = Skills(store, project, tool_names=tools.entries)
            self.assertEqual(set(skills.skills), {"known-tool"})
            for detail in ("bad-triggers", "bad-tool-type", "missing_tool", "unknown-field", "unsafe-yaml"):
                self.assertTrue(any(detail in message for message in skills.diagnostics), skills.diagnostics)

    async def test_s01_imports_only_pinned_superpowers_skills_with_manifest_metadata(self):
        core_names = {
            "brainstorming", "dispatching-parallel-agents", "executing-plans", "finishing-a-development-branch",
            "receiving-code-review", "requesting-code-review", "subagent-driven-development", "systematic-debugging",
            "test-driven-development", "using-git-worktrees", "using-superpowers", "verification-before-completion",
            "writing-plans", "writing-skills",
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            project = root / "project"
            config = project / ".harness" / "skills.json"
            config.parent.mkdir(parents=True)
            for name in core_names | {"diagnosing-superpowers"}:
                path = root / "upstream" / name / "SKILL.md"
                path.parent.mkdir(parents=True)
                path.write_text(f"---\nname: {name}\ndescription: Imported description\n---\nUPSTREAM_BODY",
                                encoding="utf-8")
            manifest = {"superpowers": {"path": "../upstream", "version": "7.0.1", "skills": {
                "brainstorming": {"triggers": ["debug plan"], "requires_tools": ["read_file"]},
            }}}
            config.write_text(json.dumps(manifest), encoding="utf-8")
            store = Store(root / "db")
            skills = Skills(store, project)
            self.assertEqual(set(skills.skills), core_names)
            metadata = skills.metadata["brainstorming"]
            self.assertEqual((metadata.source, metadata.version), ("superpowers", "7.0.1"))
            self.assertEqual(metadata.triggers, ("debug plan",))
            self.assertEqual(metadata.requires_tools, ("read_file",))
            self.assertEqual(skills.metadata["using-superpowers"].triggers, ())
            self.assertIn("UPSTREAM_BODY", await skills.load({"name": "brainstorming"}))

            manifest["superpowers"]["version"] = "7.0.2"
            config.write_text(json.dumps(manifest), encoding="utf-8")
            unsupported = Skills(store, project)
            self.assertFalse(unsupported.skills)
            self.assertTrue(any("7.0.1" in message for message in unsupported.diagnostics))

    async def test_s02_matches_most_specific_available_trigger_and_intersects_tools(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory).resolve()
            store = Store(project / "db")
            for name, trigger, required in (
                ("general", "review", ""),
                ("specific", "Review changes", "read_file"),
                ("specific-tie", "review changes", "read_file"),
                ("unavailable", "review changes today", "write_file"),
                ("unknown", "please review changes today", "missing_tool"),
            ):
                path = project / ".harness" / "skills" / name / "SKILL.md"
                path.parent.mkdir(parents=True)
                path.write_text(
                    f"---\nname: {name}\ndescription: Example\ntriggers: [{trigger}]\n"
                    f"requires_tools: [{required}]\n---\nBODY", encoding="utf-8",
                )
            tools = Tools(project, None, lambda *_: None, store)
            skills = Skills(store, project, tool_names=tools.entries)
            chosen, allowed = skills.match("Please REVIEW CHANGES today", {"read_file", "list_files"})

            self.assertEqual(chosen, skills.metadata["specific"])
            self.assertEqual(allowed, frozenset({"read_file"}))
            self.assertNotIn("unknown", skills.metadata)
            chosen, allowed = skills.match("Please REVIEW CHANGES today", {"list_files"})
            self.assertEqual(chosen.name, "general")
            self.assertEqual(allowed, frozenset())

    async def test_s02_unmatched_skill_remains_in_index_without_loading_body(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory).resolve()
            path = project / ".harness" / "skills" / "review" / "SKILL.md"
            path.parent.mkdir(parents=True)
            path.write_text("---\nname: review\ndescription: Review\ntriggers: [review]\n---\nBODY", encoding="utf-8")
            skills = Skills(Store(project / "db"), project)
            path.unlink()

            self.assertIsNone(skills.match("Write a summary", {"read_file"}))
            self.assertIn("review", skills.listing())
            chosen, _ = skills.match("review", {"read_file"})
            self.assertEqual(chosen.name, "review")

    async def test_s02_applies_skill_body_and_scope_to_model_requests_and_dispatch(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory).resolve()
            store = Store(project / "db")
            for name, trigger, tools, body in (
                ("review", "review changes", "read_file", "REVIEW_PLAYBOOK"),
                ("rewrite", "rewrite", "write_file", "REWRITE_PLAYBOOK"),
            ):
                path = project / ".harness" / "skills" / name / "SKILL.md"
                path.parent.mkdir(parents=True)
                path.write_text(
                    f"---\nname: {name}\ndescription: A skill\ntriggers: [{trigger}]\n"
                    f"requires_tools: [{tools}]\n---\n{body}", encoding="utf-8",
                )
            requests = []

            def respond(request):
                requests.append(json.loads(request.content))
                if len(requests) == 1:
                    return stream_reply({"tool_calls": [{"index": 0, "id": "write", "function": {
                        "name": "write_file", "arguments": '{"path":"scope.txt","text":"unexpected"}',
                    }}]})
                return stream_reply({"content": "完成"})

            async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
                agent = Agent(store, client)
                for prompt, expects_scoped_tools in (
                    ("Please REVIEW CHANGES", True), ("/skill review\nExplain", True), ("Summarize", False),
                ):
                    task = store.new_task(str(project), prompt)
                    first_request = len(requests)
                    self.assertEqual(await agent.run(task, project, self.connection(), "", prompt,
                                                     lambda *_: None, approve=self.approve), "已完成")
                    request = requests[first_request]
                    self.assertEqual("REVIEW_PLAYBOOK" in request["messages"][0]["content"], expects_scoped_tools)
                    self.assertNotIn("REWRITE_PLAYBOOK", request["messages"][0]["content"])
                    shown_tools = {tool["function"]["name"] for tool in request["tools"]}
                    if expects_scoped_tools:
                        self.assertEqual(shown_tools, {"read_file"})
                    else:
                        self.assertIn("write_file", shown_tools)
                        self.assertIn("- review", request["messages"][0]["content"])

            self.assertFalse((project / "scope.txt").exists())
            result = next(item["content"] for item in requests[1]["messages"] if item["role"] == "tool")
            self.assertIn("工具不可用或未授权", result)

    async def test_hook_config_matches_lifecycle_payloads_in_config_order(self):
        calls = []

        async def run_command(command, payload, phase):
            calls.append((command, payload, phase))

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "hooks.json"
            path.write_text(json.dumps({"hooks": {
                "SessionStart": [{"matcher": "startup|resume", "hooks": [
                    {"type": "command", "command": "start"},
                ]}],
                "PreToolUse": [
                    {"matcher": "read_file", "hooks": [
                        {"type": "command", "command": "first"},
                        {"type": "command", "command": "second"},
                    ]},
                    {"matcher": "read_.*|write_file", "hooks": [{"type": "command", "command": "regex"}]},
                    {"hooks": [{"type": "command", "command": "always"}]},
                ],
                "PostToolUse": [
                    {"matcher": "", "hooks": [{"type": "command", "command": "post"}]},
                    {"matcher": "*", "hooks": [{"type": "command", "command": "wildcard"}]},
                ],
                "SessionEnd": [{"matcher": "other", "hooks": [{"type": "command", "command": "end"}]}],
            }}), encoding="utf-8")
            hooks = Hooks()
            self.assertEqual(hooks.load_config(path, run_command), [])

        start = {"source": "resume"}
        tool = {"name": "read_file", "arguments": {"path": "example.txt"}}
        nonmatch = {"name": "prefix_read_file"}
        post = {"name": "read_file", "result": "example"}
        end = {"reason": "other"}
        await hooks.dispatch("SessionStart", {})
        await hooks.dispatch("SessionStart", start)
        self.assertEqual(await hooks.dispatch("PreToolUse", tool), tool)
        await hooks.dispatch("PreToolUse", nonmatch)
        await hooks.dispatch("PostToolUse", post)
        await hooks.dispatch("SessionEnd", {"reason": "logout"})
        await hooks.dispatch("SessionEnd", end)
        self.assertEqual(calls, [
            ("start", start, "SessionStart"), ("first", tool, "PreToolUse"), ("second", tool, "PreToolUse"),
            ("regex", tool, "PreToolUse"), ("always", tool, "PreToolUse"), ("always", nonmatch, "PreToolUse"),
            ("post", post, "PostToolUse"), ("wildcard", post, "PostToolUse"), ("end", end, "SessionEnd"),
        ])

    async def test_hook_config_reports_unsupported_entries_without_registering_them(self):
        calls = []
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "hooks.json"
            path.write_text(json.dumps({"hooks": {
                "Stop": [{"hooks": [{"type": "command", "command": "unknown event"}]}],
                "PreToolUse": [
                    {"matcher": "[", "hooks": [{"type": "command", "command": "bad regex"}]},
                    {"hooks": [
                        {"type": "prompt", "command": "bad type"},
                        {"type": "command", "command": "bad option", "async": True},
                        {"type": "command", "command": "valid"},
                    ]},
                    {"once": True, "hooks": [{"type": "command", "command": "bad group option"}]},
                ],
            }}), encoding="utf-8")
            hooks = Hooks()
            diagnostics = hooks.load_config(path, lambda command, payload, phase: calls.append(command))

        self.assertEqual(len(diagnostics), 5)
        for detail in ("Stop", "matcher", "prompt", "async", "once"):
            self.assertTrue(any(detail in diagnostic for diagnostic in diagnostics), diagnostics)
        await hooks.dispatch("Stop", {})
        await hooks.dispatch("PreToolUse", {"name": "read_file"})
        self.assertEqual(calls, ["valid"])

    async def test_goal_runs_independent_evaluator_and_continues(self):
        requests = []

        def respond(request):
            data = json.loads(request.content)
            requests.append(data)
            if "独立评估器" in data["messages"][-1]["content"]:
                okay = len(requests) == 4
                return stream_reply({"content": json.dumps({"ok": okay, "reason": "补充测试记录", "impossible": False})})
            return stream_reply({"content": "当前执行结果"})

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            project = root / "project"
            project.mkdir()
            store = Store(root / "db")
            task = store.new_task(str(project), "目标")
            async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
                status = await Agent(store, client).run(task, project, self.connection(), "", "/goal \n用检查结果证明",
                                                        lambda *_: None, approve=self.approve)
            self.assertEqual(status, "已完成")
            self.assertEqual(len(requests), 4)
            self.assertNotIn("tools", requests[1])
            self.assertIn("目标校验未通过", requests[2]["messages"][-1]["content"])
            self.assertEqual(store.settings("session_goals")[str(task)]["status"], "completed")

    async def test_project_skill_is_loaded_by_tool_and_hooks_run(self):
        requests = []
        seen_hooks = []

        def respond(request):
            data = json.loads(request.content)
            requests.append(data)
            if len(requests) == 1:
                return stream_reply({"tool_calls": [{"index": 0, "id": "load", "function": {
                    "name": "load_skill", "arguments": '{"name":"review"}',
                }}]})
            return stream_reply({"content": "已读取 Skill"})

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            project = root / "project"
            skill = project / ".liancode" / "skills" / "review"
            skill.mkdir(parents=True)
            (skill / "SKILL.md").write_text("---\nname: review\ndescription: Review changes\n---\nCUSTOM_RULE",
                                          encoding="utf-8")
            store = Store(root / "db")
            task = store.new_task(str(project), "Skill")
            hooks = Hooks()
            for phase in ("SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop", "SessionEnd"):
                hooks.on(phase, lambda _, phase=phase: seen_hooks.append(phase))

            def fail_post(_):
                raise RuntimeError("observer unavailable")

            hooks.on("PostToolUse", fail_post)
            async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
                status = await Agent(store, client, hooks).run(task, project, self.connection(), "", "检查改动",
                                                              lambda *_: None, approve=self.approve)
            self.assertEqual(status, "已完成")
            self.assertIn("Review changes", requests[0]["messages"][0]["content"])
            self.assertNotIn("CUSTOM_RULE", json.dumps(requests[0]))
            self.assertIn("CUSTOM_RULE", requests[1]["messages"][-1]["content"])
            self.assertEqual(seen_hooks, ["SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse",
                                          "Stop", "SessionEnd"])
            self.assertIn("CUSTOM_RULE", store.events(task, "tool_finished")[-1]["data"]["output"])
            self.assertEqual(store.events(task, "hook_error")[-1]["data"]["hook"], "PostToolUse")

    async def test_session_lifecycle_reports_startup_resume_and_final_outcome(self):
        seen = []
        hooks = Hooks()
        hooks.on("SessionStart", lambda data: seen.append(data))
        hooks.on("SessionEnd", lambda data: seen.append(data))

        def fail_end(_):
            raise RuntimeError("snapshot unavailable")

        hooks.on("SessionEnd", fail_end)
        responses = iter((stream_reply({"content": "完成"}), httpx.Response(401), None))

        def respond(_):
            if response := next(responses):
                return response
            raise asyncio.CancelledError()

        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory).resolve()
            store = Store(project / "db")
            task = store.new_task(str(project), "生命周期")
            async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
                agent = Agent(store, client, hooks)
                for source, reason, status in (
                    ("startup", "completed", "已完成"),
                    ("resume", "failed", "失败"),
                    ("resume", "cancelled", "已停止"),
                ):
                    with self.subTest(reason=reason):
                        result = await agent.run(task, project, self.connection(), "private-api-key", "private-prompt",
                                                 lambda *_: None)
                        self.assertEqual(result, status)
                        self.assertTrue(store.events(task, "session_started"))
                        self.assertTrue(store.events(task, "session_ended"))
                        start = store.events(task, "session_started")[-1]
                        end = store.events(task, "session_ended")[-1]
                        payload = {"task": task, "run": start["run"], "project": str(project), "source": source}
                        self.assertEqual(seen[-2:], [payload, dict(payload, reason=reason, status=status)])
                        self.assertEqual([start["data"], end["data"]], seen[-2:])
            self.assertEqual(len(seen), 6)
            self.assertEqual(len(store.events(task, "session_started")), 3)
            self.assertEqual(len(store.events(task, "session_ended")), 3)
            self.assertEqual([row["data"]["hook"] for row in store.events(task, "hook_error")], ["SessionEnd"] * 3)

    async def test_configured_hook_command_requires_approval_and_does_not_trigger_tool_hooks(self):
        approvals = []

        async def approve(description):
            approvals.append(description)
            return True

        def respond(request):
            if json.loads(request.content)["messages"][-1]["content"] == "停止":
                raise asyncio.CancelledError()
            return stream_reply({"content": "完成"})

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            project = root / "project"
            config = project / ".harness" / "hooks.json"
            config.parent.mkdir(parents=True)
            config.write_text(json.dumps({"hooks": {
                "SessionStart": [{"hooks": [{"type": "command", "command": "echo hook-ran > hook.txt"}]}],
                "PostToolUse": [{"hooks": [{"type": "command", "command": "echo nested > nested.txt"}]}],
                "UnknownEvent": [],
            }}), encoding="utf-8")
            store = Store(root / "db")
            task = store.new_task(str(project), "配置钩子")
            transport = httpx.MockTransport(respond)
            async with httpx.AsyncClient(transport=transport) as client:
                agent = Agent(store, client)
                await agent.run(task, project, self.connection(), "", "检查", lambda *_: None)
                self.assertFalse((project / "hook.txt").exists())

                await agent.run(task, project, self.connection(), "", "检查", lambda *_: None, approve=approve)
                self.assertTrue((project / "hook.txt").exists())
                self.assertFalse((project / "nested.txt").exists())
                (project / "hook.txt").unlink()

                store.save(f"permissions:{project}", "run_command", "deny")
                await agent.run(task, project, self.connection(), "", "检查", lambda *_: None, approve=approve)
                self.assertFalse((project / "hook.txt").exists())

                store.delete(f"permissions:{project}", "run_command")
                config.write_text(json.dumps({"hooks": {"SessionEnd": [{
                    "matcher": "cancelled", "hooks": [{"type": "command", "command": "echo ended > hook.txt"}],
                }]}}), encoding="utf-8")
                status = await agent.run(task, project, self.connection(), "", "停止", lambda *_: None, approve=approve)
                self.assertEqual(status, "已停止")
                self.assertFalse((project / "hook.txt").exists())

            self.assertEqual(len(approvals), 1)
            permissions = [row["data"] for row in store.events(task, "tool_permission")]
            self.assertEqual([(row["actor"], row.get("approval")) for row in permissions],
                             [("hook", "denied"), ("hook", "approved"), ("hook", None)])
            self.assertEqual(permissions[-1]["decision"], "blocked")
            self.assertIn("UnknownEvent", store.events(task, "hook_config")[-1]["data"]["message"])

    async def test_project_workflow_runs_dependency_order_through_agent_tool(self):
        requests = []

        def respond(request):
            data = json.loads(request.content)
            requests.append(data["messages"][-1]["content"])
            answer = '{"value":"checked"}' if len(requests) == 1 else "结果已汇总"
            return stream_reply({"content": answer})

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            project = root / "project"
            workflows = project / ".liancode" / "workflows"
            workflows.mkdir(parents=True)
            (workflows / "report.json").write_text(json.dumps({
                "name": "report", "description": "项目报告",
                "steps": {
                    "inspect": {"prompt": "检查材料", "schema": {
                        "type": "object", "required": ["value"], "properties": {"value": {"type": "string"}},
                    }},
                    "report": {"depends_on": ["inspect"], "prompt": "汇总检查结果"},
                },
            }, ensure_ascii=False), encoding="utf-8")
            store = Store(root / "db")
            task = store.new_task(str(project), "工作流")
            async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
                await Agent(store, client).run(task, project, self.connection(), "", "直接运行工作流",
                                              lambda *_: None, approve=self.approve,
                                              direct=("workflow_run", {"name": "report"}))
            self.assertEqual(len(requests), 2)
            self.assertIn("检查材料", requests[0])
            self.assertIn('"inspect": {"value": "checked"}', requests[1])
            self.assertIn("结果已汇总", store.messages(task)[-1]["content"])
            self.assertEqual(store.events(task, "workflow_finished")[-1]["data"]["status"], "completed")

    async def test_worktree_worker_keeps_project_permission_policy(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            project = root / "project"
            project.mkdir()
            worktree = root / "worktree"
            worktree.mkdir()
            store = Store(root / "db")
            task = store.new_task(str(project), "队友权限")
            store.save(f"permissions:{project}", "write_file", "deny")
            approvals = []

            async def approve(description):
                approvals.append(description)
                return True

            class Runtime:
                async def loop(self, config, secret, rules, history, schemas, invoke, event, emit, save):
                    return await invoke("write_file", {"path": "file.txt", "text": "new"})

            runtime = Runtime()
            runtime.store = store
            event = lambda *_: None
            tools = Tools(project, approve, event, store)
            caps = Capabilities(runtime, task, project, self.connection(), "", tools, event, approve)
            caps.collaboration.worktrees.path_for = lambda _: worktree
            caps.collaboration.team.may_mutate = lambda _: True
            result = await caps.teammate({"name": "worker", "role": "开发", "require_plan": False}, {"id": "task"}, [])
            self.assertIn("项目权限规则已拒绝", result["detail"])
            self.assertFalse((worktree / "file.txt").exists())
            self.assertEqual(approvals, [])

    async def test_explicitly_stopped_schedule_does_not_retry_same_occurrence(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(Path(directory) / "db")
            scheduler = CronScheduler(store, "task")
            now = datetime.now().astimezone().replace(second=0, microsecond=0)
            scheduler.add("once", "* * * * *", "check", one_shot=True, now=now)
            scheduler.add("repeat", "* * * * *", "check", now=now)

            async def stop(_):
                raise ScheduledRunStopped()

            result = await scheduler.tick(stop, now, retry_failed=False)
            self.assertEqual([row["status"] for row in result], ["cancelled", "cancelled"])
            self.assertEqual(scheduler.enqueue(now), [])
            self.assertEqual([row["label"] for row in scheduler.enqueue(now + timedelta(minutes=1))], ["repeat"])

    @staticmethod
    def connection():
        return ModelConnection("fixture", "https://test.invalid/v1", "fake")

    @staticmethod
    async def approve(_):
        return True
