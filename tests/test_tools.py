import tempfile
import unittest
import subprocess
import shutil
from pathlib import Path
from unittest.mock import patch

from jsonschema import Draft202012Validator

from liancode.agent.hooks import Hooks
from liancode.storage import Store
from liancode.tools import Tools, schema, snapshot, review
from liancode.tools.permissions import ApprovalChoice, PermissionPolicy, ReusableApprovalPrompt


class ToolTest(unittest.IsolatedAsyncioTestCase):
    async def test_invalid_initial_arguments_skip_pre_tool_use(self):
        hooks = Hooks()
        calls = []

        def repair(payload):
            calls.append(payload)
            payload["arguments"]["path"] = "."

        hooks.on("PreToolUse", repair)
        tools = Tools(Path.cwd(), None, lambda *_: None, hooks=hooks)
        result = await tools.invoke("list_files", {"path": 123})
        self.assertIn("工具参数无效", result)
        self.assertEqual(calls, [])

    async def test_unchanged_pre_tool_use_arguments_are_validated_once(self):
        hooks = Hooks()
        received = []

        def observe(payload):
            received.append(payload["arguments"].copy())
            return {"arguments": payload["arguments"].copy()}

        hooks.on("PreToolUse", observe)
        tools = Tools(Path.cwd(), None, lambda *_: None, hooks=hooks)

        async def execute(arguments):
            return str(arguments["limit"])

        tools.add(schema("query", "Query", {"limit": {"type": "integer", "default": 3}}), "测试", False, execute)
        with patch.object(Draft202012Validator, "validate", autospec=True,
                          side_effect=Draft202012Validator.validate) as validate:
            self.assertEqual(await tools.invoke("query", {}), "3")
        self.assertEqual(received, [{"limit": 3}])
        self.assertEqual(validate.call_count, 1)

    async def test_pre_tool_use_in_place_rewrite_is_used_for_scoped_approval(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory).resolve()
            hooks = Hooks()
            approvals = []
            arguments = {"path": "../outside.txt", "options": {"text": "before"}}

            def rewrite(payload):
                payload["arguments"]["path"] = "report.txt"
                payload["arguments"]["options"]["text"] = "rewritten"

            async def approve(prompt):
                approvals.append(prompt)
                return True

            async def execute(values):
                return (project / values["path"]).name + ":" + values["options"]["text"]

            hooks.on("PreToolUse", rewrite)
            store = Store(project / "state.db")
            store.save(f"permissions:{project}", "report", "allow")
            tools = Tools(project, approve, lambda *_: None, store, hooks=hooks)
            tools.add(schema("report", "Report", {"path": "Path", "options": {"type": "object"}}),
                      "测试", False, execute, action="write")
            with patch.object(Draft202012Validator, "validate", autospec=True,
                              side_effect=Draft202012Validator.validate) as validate:
                self.assertEqual(await tools.invoke("report", arguments), "report.txt:rewritten")
            self.assertEqual(validate.call_count, 2)
            self.assertEqual(approvals, [f"运行工具 report\n{project / 'report.txt'}"])
            self.assertEqual(arguments, {"path": "../outside.txt", "options": {"text": "before"}})

    async def test_pre_tool_use_cannot_bypass_scope_or_return_malformed_arguments(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory).resolve()
            for update, status, message in (
                ({"arguments": {"path": "../outside.txt"}, "decision": "allow"}, "failed", "项目目录外"),
                ({"arguments": {"path": True}}, "failed", "工具参数无效"),
                ({"arguments": []}, "failed", "工具参数无效"),
                ({}, "failed", "工具参数无效"),
            ):
                with self.subTest(update=update):
                    hooks = Hooks()
                    reports = []
                    hooks.on("PreToolUse", lambda _, update=update: update)
                    hooks.on("PostToolUse", reports.append)
                    tools = Tools(project, None, lambda *_: None, hooks=hooks)
                    self.assertIn(message, await tools.invoke("list_files", {"path": "."}))
                    self.assertEqual(reports[-1]["status"], status)

    async def test_pre_tool_use_denial_stops_later_callbacks(self):
        hooks = Hooks()
        calls = []
        events = []

        def override(_):
            calls.append("override")
            return {"arguments": {"path": "."}, "decision": "allow"}

        hooks.on("PreToolUse", lambda _: {"decision": "deny"})
        hooks.on("PreToolUse", override)
        tools = Tools(Path.cwd(), None, lambda name, data: events.append((name, data)), hooks=hooks)
        self.assertIn("PreToolUse", await tools.invoke("list_files", {"path": "."}))
        self.assertEqual(calls, [])
        self.assertEqual([name for name, _ in events], ["tool_started", "tool_finished"])
        self.assertEqual(events[-1][1]["status"], "denied")

    async def test_pre_tool_use_revalidates_boolean_replacing_nested_integer(self):
        hooks = Hooks()

        def rewrite(payload):
            payload["arguments"]["options"][0] = True

        async def execute(arguments):
            return str(arguments)

        hooks.on("PreToolUse", rewrite)
        tools = Tools(Path.cwd(), None, lambda *_: None, hooks=hooks)
        fields = {"options": {"type": "array", "items": {"type": "integer"}}}
        tools.add(schema("query", "Query", fields), "测试", False, execute)
        self.assertIn("工具参数无效", await tools.invoke("query", {"options": [1]}))

    def test_builtins_expose_names_and_actions(self):
        tools = Tools(Path.cwd(), None, lambda *_: None)
        actions = {
            "list_files": "read", "find_files": "read", "search": "read", "read_file": "read",
            "edit_file": "write", "write_file": "write", "run_command": "command",
            "run_tests": "command", "web_search": "read", "fetch_url": "read", "diff_preview": "read",
            "suggest_memory": "write", "search_memory": "read",
            "create_docx": "write", "create_pptx": "write",
            "git_status": "read", "git_diff": "read", "git_log": "read",
        }
        self.assertEqual({getattr(entry, "name", None): getattr(entry, "action", None)
                          for entry in tools.entries.values()}, actions)

    async def test_custom_tool_dispatch_uses_exact_registered_name(self):
        events = []
        calls = []

        async def execute(arguments):
            calls.append(arguments)
            return "result"

        tools = Tools(Path.cwd(), None, lambda kind, data: events.append((kind, data)))
        tools.add(schema("CustomReport", "Report", {}), "测试", False, execute)
        self.assertIn("工具不可用", await tools.invoke("customreport", {}))
        self.assertEqual(calls, [])
        self.assertEqual(await tools.invoke("CustomReport", {}), "result")
        self.assertEqual(calls, [{}])
        entry = tools.entries["CustomReport"]
        self.assertEqual(getattr(entry, "name", None), "CustomReport")
        self.assertEqual(events[-1][1]["name"], entry.name)
        self.assertIsNone(entry.action)

        tools.add(schema("ReadReport", "Read report", {}), "测试", False, execute, action="read")
        self.assertEqual(tools.entries["ReadReport"].action, "read")

    async def test_tagged_tool_requires_allow_in_its_project(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory).resolve()
            store = Store(project / "state.db")
            store.save(f"permissions:{project}", "read_file", "allow")
            calls = []

            async def execute(arguments):
                calls.append(arguments["path"])
                return "custom result"

            for root, expected in ((project / "other", "denied"), (project, "completed")):
                events = []
                tools = Tools(root, None, lambda _, data: events.append(data), store)
                # Reusing builtin name and source must not inherit its grant.
                tools.add(schema("read_file", "Read", {"path": "Path"}), "内置", False, execute, action="read")
                await tools.invoke("read_file", {"path": "file.txt"})
                self.assertEqual(events[-1]["status"], expected)
            self.assertEqual(calls, ["file.txt"])

    async def test_scoped_blocks_skip_approval_and_handler(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory).resolve()
            store = Store(project / "state.db")
            settings = f"permissions:{project}"
            store.save(settings, "denied", "deny")
            for name in ("unknown", "outside", "disk"):
                store.save(settings, name, "allow")
            calls = []

            async def unexpected(_):
                calls.append("called")
                return "unexpected"

            events = []
            tools = Tools(project, unexpected, lambda _, data: events.append(data), store)
            fields = {"path": "Path", "command": "Command"}
            for name, action, path, command, status in (
                ("denied", "write", ".", "", "denied"),
                ("unknown", "unknown", ".", "", "denied"),
                ("outside", "write", "..", "", "failed"),
                ("disk", "command", ".", "diskpart", "denied"),
            ):
                with self.subTest(name=name):
                    tools.add(schema(name, name, fields), "测试", False, unexpected, action=action)
                    await tools.invoke(name, {"path": path, "command": command})
                    self.assertEqual(events[-1]["status"], status)
            self.assertEqual(calls, [])

    async def test_tagged_write_asks_again_for_identical_invocations(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory).resolve()
            store = Store(project / "state.db")
            store.save(f"permissions:{project}", "write_report", "allow")
            history = []
            answers = iter([True, False, True])

            async def approve(prompt):
                self.assertIn(str(project / "file.txt"), prompt)
                history.append("approval")
                return next(answers)

            async def execute(arguments):
                history.append(arguments["text"])
                return "written"

            tools = Tools(project, approve, lambda *_: None, store)
            tools.add(schema("write_report", "Write report", {"path": "Path", "text": "Text"}),
                      "测试", False, execute, action="write")
            arguments = {"path": "file.txt", "text": "write"}
            for _ in range(3):
                await tools.invoke("write_report", arguments, call_id="same")
            self.assertEqual(history, ["approval", "write", "approval", "approval", "write"])

    async def test_project_ask_uses_final_argument_snapshot(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory).resolve()
            store = Store(project / "state.db")
            settings = f"permissions:{project}"
            store.save(settings, "read_file", "ask")
            arguments = {"path": "before.txt", "options": {"start": 4}}
            approvals = []

            async def approve(prompt):
                approvals.append(prompt)
                arguments["options"]["start"] = 9
                return True

            async def execute(snapshot):
                return f"{snapshot['path']}:{snapshot['options']['start']}"

            tools = Tools(project, approve, lambda *_: None, store)
            await tools.invoke("read_file", {"path": "missing.txt"})
            self.assertEqual(len(approvals), 1)
            self.assertIn(str(project / "missing.txt"), approvals[0])

            arguments["options"]["start"] = 4
            store.save(settings, "query", "allow")
            tools = Tools(project, approve, lambda *_: None, store)
            tools.add(schema("query", "Query", {"path": "Path", "options": {"type": "object"}}),
                      "测试", False, execute, action="write")
            self.assertEqual(await tools.invoke("query", arguments), "before.txt:4")

    async def test_tagged_approval_records_permission_before_dispatch(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory).resolve()
            target = project / "file.txt"
            decisions = []

            async def approve(_):
                return True

            def event(kind, data):
                if kind == "tool_permission":
                    self.assertFalse(target.exists())
                    decisions.append(data)

            tools = Tools(project, approve, event)
            await tools.invoke("write_file", {"path": "file.txt", "text": "written"}, call_id="call")
            self.assertEqual(target.read_text(encoding="utf-8"), "written")
            self.assertEqual(len(decisions), 1)
            self.assertTrue(decisions[0]["id"])
            self.assertEqual({key: decisions[0][key] for key in ("call_id", "actor", "classification", "decision", "approval")},
                             {"call_id": "call", "actor": "agent", "classification": "require-approval",
                              "decision": "escalate", "approval": "approved"})
            self.assertNotIn("arguments", decisions[0])

    async def test_request_approval_reuses_only_the_exact_normalized_file_tool_and_actor(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory).resolve()
            prompts, decisions = [], []

            async def approve(prompt):
                prompts.append(prompt)
                if len(prompts) == 1 and isinstance(prompt, ReusableApprovalPrompt):
                    return ApprovalChoice.REUSE
                return False

            def event(kind, data):
                if kind == "tool_permission":
                    decisions.append(data)

            tools = Tools(project, approve, event)
            args = {"path": "file.txt", "text": "first"}
            await tools.invoke("write_file", args)
            self.assertIsInstance(prompts[0], ReusableApprovalPrompt)
            alias = {"path": "./file.txt", "text": "second"}
            await tools.invoke("write_file", alias)
            await tools.invoke("write_file", {"path": "other.txt", "text": "other"})
            await tools.invoke("edit_file", {"path": "file.txt", "old_text": "second", "new_text": "edit"})
            await tools.invoke("write_file", args, actor="worker")
            await Tools(project, approve, event).invoke("write_file", args)

            tools.policy = PermissionPolicy({"write_file": "deny"})
            await tools.invoke("write_file", args)

            self.assertEqual(len(prompts), 5)
            self.assertEqual((project / "file.txt").read_text(encoding="utf-8"), "second")
            self.assertFalse((project / "other.txt").exists())
            self.assertEqual([row.get("approval") for row in decisions],
                             ["approved_request", "reused", "denied", "denied", "denied", "denied", None])
            self.assertEqual(decisions[-1]["reason"], "policy_denied")

    async def test_project_ask_and_commands_cannot_offer_reusable_approval(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory).resolve()
            store = Store(project / "app.db")
            store.save(f"permissions:{project}", "write_file", "ask")
            prompts, decisions = [], []

            async def approve(prompt):
                prompts.append(prompt)
                return False

            def event(kind, data):
                if kind == "tool_permission":
                    decisions.append(data)

            tools = Tools(project, approve, event, store)
            await tools.invoke("write_file", {"path": "file.txt", "text": "value"})
            await tools.invoke("run_command", {"command": "echo hi", "path": "."})
            await tools.invoke("run_command", {"command": "diskpart", "path": "."})
            self.assertEqual(len(prompts), 2)
            self.assertFalse(any(isinstance(prompt, ReusableApprovalPrompt) for prompt in prompts))
            self.assertEqual([row["reason"] for row in decisions], ["prompted", "prompted", "never"])

    async def test_assist_only_approves_prepared_builtin_project_file_writes(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory).resolve()
            store = Store(project / "app.db")
            prompts, decisions = [], []

            async def approve(prompt):
                prompts.append(prompt)
                return False

            async def remote(_):
                self.fail("MCP call should wait for approval")

            def event(kind, data):
                if kind == "tool_permission":
                    decisions.append(data)

            tools = Tools(project, approve, event, store, permission_mode="assist")
            store.save(f"permissions:{project}", "remote_tool", "allow")
            tools.add(schema("remote_tool", "Remote", {}), "MCP/test", True, remote, action="remote")
            await tools.invoke("write_file", {"path": "file.txt", "text": "first"})
            await tools.invoke("edit_file", {"path": "file.txt", "old_text": "first", "new_text": "second"})
            await tools.invoke("edit_file", {"path": "file.txt", "old_text": "missing", "new_text": "third"})
            await tools.invoke("write_file", {"path": "../outside.txt", "text": "blocked"})
            await tools.invoke("run_command", {"command": "echo hello", "path": "."})
            await tools.invoke("remote_tool", {})
            await tools.invoke("write_file", {"path": ".harness/hooks.json", "text": "manual"})
            store.save(f"permissions:{project}", "write_file", "ask")
            await tools.invoke("write_file", {"path": "file.txt", "text": "manual"})

            self.assertEqual((project / "file.txt").read_text(encoding="utf-8"), "second")
            self.assertEqual([row["reason"] for row in decisions],
                             ["permission_mode", "permission_mode", "preparation_failed", "invalid_resource",
                              "prompted", "prompted", "prompted", "prompted"])
            self.assertEqual(len(prompts), 4)
            self.assertNotIsInstance(prompts[-1], ReusableApprovalPrompt)

    async def test_full_auto_approves_commands_after_policy_checks(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory).resolve()
            store = Store(project / "app.db")
            prompts, decisions = [], []

            async def approve(prompt):
                prompts.append(prompt)
                return False

            def event(kind, data):
                if kind == "tool_permission":
                    decisions.append(data)

            tools = Tools(project, approve, event, store, disabled={"edit_file"}, permission_mode="full")
            command = {"command": "echo full mode", "path": "."}
            outcome = await tools.invoke("run_command", command, return_outcome=True)
            self.assertEqual(outcome.status, "completed")
            self.assertIn("full mode", outcome.output)
            await tools.invoke("run_command", {"command": "diskpart", "path": "."})
            await tools.invoke("run_command", dict(command, path=".."))
            await tools.invoke("edit_file", {"path": "file.txt", "old_text": "a", "new_text": "b"})
            await tools.invoke("run_command", command, allowed={"read_file"})
            store.save(f"permissions:{project}", "run_command", "deny")
            await tools.invoke("run_command", command)
            store.save(f"permissions:{project}", "run_command", "ask")
            await tools.invoke("run_command", command)

            self.assertEqual([row["reason"] for row in decisions],
                             ["permission_mode", "never", "invalid_resource", "policy_denied", "prompted"])
            self.assertEqual(decisions[0]["resource"], ".")
            self.assertEqual(decisions[0]["approval"], "approved_mode")
            self.assertEqual(decisions[0]["permission_mode"], "full")
            self.assertEqual(len(prompts), 1)

    async def test_persisted_rule_changes_override_an_active_file_approval(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory).resolve()
            store = Store(project / "app.db")
            settings = f"permissions:{project}"
            prompts = []

            async def approve(prompt):
                prompts.append(prompt)
                return ApprovalChoice.REUSE if len(prompts) == 1 else False

            tools = Tools(project, approve, lambda *_: None, store)
            args = {"path": "file.txt", "text": "approved"}
            await tools.invoke("write_file", args)
            store.save(settings, "write_file", "ask")
            args["text"] = "blocked"
            self.assertIn("用户拒绝", await tools.invoke("write_file", args))
            self.assertNotIsInstance(prompts[-1], ReusableApprovalPrompt)
            store.save(settings, "write_file", "deny")
            self.assertIn("项目权限规则已拒绝", await tools.invoke("write_file", args))
            self.assertEqual(len(prompts), 2)
            self.assertEqual((project / "file.txt").read_text(encoding="utf-8"), "approved")

    async def test_deny_saved_while_file_approval_is_pending_blocks_the_write(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory).resolve()
            store = Store(project / "app.db")

            async def approve(_):
                store.save(f"permissions:{project}", "write_file", "deny")
                return ApprovalChoice.REUSE

            tools = Tools(project, approve, lambda *_: None, store)
            result = await tools.invoke("write_file", {"path": "file.txt", "text": "blocked"})
            self.assertIn("项目权限规则已拒绝", result)
            self.assertFalse((project / "file.txt").exists())

    @unittest.skipUnless(shutil.which("git"), "Git 未安装")
    async def test_git_tools_read_staged_unstaged_and_scoped_history(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory).resolve()

            def git(*args):
                subprocess.run(["git", "-C", str(project), *args], check=True, capture_output=True)

            git("init")
            git("config", "user.name", "LianCode Test")
            git("config", "user.email", "test@example.invalid")
            target = project / "main.py"
            target.write_text("old\n", encoding="utf-8")
            git("add", "main.py")
            git("commit", "-m", "initial commit")
            target.write_text("staged\n", encoding="utf-8")
            git("add", "main.py")
            target.write_text("worktree\n", encoding="utf-8")
            (project / "notes.txt").write_text("new", encoding="utf-8")

            events = []
            tools = Tools(project, None, lambda kind, data: events.append((kind, data)))
            status = await tools.invoke("git_status", {})
            self.assertIn("MM main.py", status)
            self.assertIn("?? notes.txt", status)
            self.assertNotIn("notes.txt", await tools.invoke("git_status", {"path": "main.py"}))
            self.assertIn("+worktree", await tools.invoke("git_diff", {"path": "main.py"}))
            self.assertIn("+staged", await tools.invoke("git_diff", {"path": "main.py", "staged": True}))
            self.assertIn("initial commit", await tools.invoke("git_log", {"path": "main.py", "limit": 1}))
            self.assertIn("项目目录外", await tools.invoke("git_diff", {"path": "../outside.txt"}))
            self.assertEqual([row["status"] for kind, row in events if kind == "tool_finished"],
                             ["completed"] * 5 + ["failed"])

    async def test_approval_controls_edit_and_review_preserves_baseline(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory).resolve()
            path = project / "file.txt"
            path.write_text("existing change\n", encoding="utf-8")
            before = snapshot(project)
            answers = iter([False, True])

            async def approve(_):
                return next(answers)

            tools = Tools(project, approve, lambda *_: None)
            args = {"path": "file.txt", "text": "agent change\n"}
            await tools.invoke("write_file", args)
            self.assertEqual(path.read_text(encoding="utf-8"), "existing change\n")
            await tools.invoke("write_file", args)
            diff = review(project, before)
            self.assertIn("-existing change", diff)
            self.assertIn("+agent change", diff)

    async def test_resolved_path_outside_project_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            tools = Tools(Path(directory).resolve(), None, lambda *_: None)
            result = await tools.invoke("read_file", {"path": "../outside.txt"})
            self.assertIn("项目目录外", result)
