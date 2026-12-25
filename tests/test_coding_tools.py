import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx

from liancode.orchestration.planning import Planning, register_planning
from liancode.storage import Store
from liancode.tools import Tools
from liancode.tools.permissions import ApprovalChoice


class CodingToolsTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.project = Path(temp.name).resolve()
        self.store = Store(self.project / "harness.sqlite")
        self.approve = AsyncMock(return_value=True)
        self.events = []

    def tools(self, **settings):
        return Tools(self.project, self.approve, lambda *event: self.events.append(event), self.store, **settings)

    async def test_fetch_converts_html_with_relative_links_and_omits_scripts(self):
        def serve(request):
            self.assertEqual(str(request.url), "https://docs.example/guide")
            self.assertNotIn("Authorization", request.headers)
            return httpx.Response(200, headers={"Content-Type": "text/html"}, text=(
                '<main><h1>Guide</h1><p>Read <a href="./more">more</a>.</p>'
                '<script>not content</script><ul><li>First</li></ul></main>'
            ))

        async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as client:
            tools = self.tools(http_client=client)
            result = await tools.invoke("fetch_url", {"url": "https://docs.example/guide"}, return_outcome=True)
            self.assertEqual(result.status, "completed")
            self.assertIn("# Guide", result.output)
            self.assertIn("[more](https://docs.example/more)", result.output)
            self.assertIn("- First", result.output)
            self.assertNotIn("not content", result.output)
            self.assertEqual((await tools.invoke("fetch_url", {"url": "file:///etc/hosts"},
                                                 return_outcome=True)).status, "failed")
        self.approve.assert_not_awaited()

    async def test_search_uses_configured_searxng_and_respects_project_deny(self):
        def serve(request):
            self.assertEqual(request.url.path, "/public/search")
            self.assertEqual(dict(request.url.params), {"q": "coding agents", "format": "json"})
            return httpx.Response(200, json={"results": [
                {"title": "Official docs", "url": "https://docs.example/", "content": "Search result"},
            ]})

        with patch("liancode.tools.coding.getenv", return_value="https://search.example/public/"):
            async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as client:
                result = await self.tools(http_client=client).invoke("web_search", {"query": "coding agents"})
                self.assertIn("https://docs.example/", result)
                self.store.save(f"permissions:{self.project}", "web_search", "deny")
                denied = await self.tools(http_client=client).invoke("web_search", {"query": "coding agents"}, return_outcome=True)
                self.assertEqual(denied.status, "denied")
        self.approve.assert_not_awaited()

    async def test_search_returns_actionable_diagnosis_and_uses_desktop_override(self):
        seen = []

        def serve(request):
            seen.append(str(request.url))
            return httpx.Response(403)

        with patch("liancode.tools.coding.getenv", return_value=""):
            async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as client:
                tools = self.tools(http_client=client)
                absent = await tools.invoke("web_search", {"query": "topic"})
                self.assertIn("设置 → 联网搜索", absent)
                self.assertIn("fetch_url", absent)
                self.assertEqual(seen, [])
                self.store.save("network", "searxng_url", "https://configured.example")
                unreachable = await tools.invoke("web_search", {"query": "topic"})
                self.assertIn("HTTP 403", unreachable)
                self.assertIn("JSON", unreachable)
                self.assertEqual(len(seen), 1)
                self.assertTrue(any(kind == "search_diagnostic" for kind, _ in self.events))

    async def test_todo_write_uses_write_permission(self):
        task = self.store.new_task(str(self.project), "planning")
        planning = Planning(self.store, self.project, task)
        tools = self.tools()
        register_planning(tools, planning)
        todos = [{"content": "Review diff", "status": "pending"}]
        self.approve.return_value = False
        outcome = await tools.invoke("todo_write", {"todos": todos}, return_outcome=True)
        self.assertEqual(outcome.status, "denied")
        self.assertEqual(planning.todo_items(), [])
        self.approve.return_value = True
        outcome = await tools.invoke("todo_write", {"todos": todos}, return_outcome=True)
        self.assertEqual(outcome.status, "completed")
        self.assertEqual(planning.todo_items(), todos)
        self.assertIn("require-approval", [data.get("classification") for kind, data in self.events
                                            if kind == "tool_permission"])

    async def test_diff_preview_reports_staged_and_unstaged_changes_without_commit(self):
        def git(*args):
            return subprocess.check_output(["git", "-C", str(self.project), *args], stderr=subprocess.DEVNULL)

        git("init")
        file = self.project / "file.txt"
        file.write_text("base", encoding="utf-8")
        git("add", "file.txt")
        git("-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-m", "fixture")
        head = git("rev-parse", "HEAD")
        file.write_text("staged", encoding="utf-8")
        git("add", "file.txt")
        file.write_text("unstaged", encoding="utf-8")
        outcome = await self.tools().invoke("diff_preview", {}, return_outcome=True)
        self.assertEqual(outcome.status, "completed")
        self.assertIn("+staged", outcome.output)
        self.assertIn("+unstaged", outcome.output)
        self.assertEqual(git("rev-parse", "HEAD"), head)
        self.approve.assert_not_awaited()

    async def test_full_runs_project_tests_and_repeated_probes_without_saving_consent(self):
        (self.project / "package.json").write_text('{"scripts":{"test":"echo one"}}')
        (self.project / "main.py").write_text("x = 1")
        self.approve.return_value = False
        tools = self.tools(permission_mode="full")
        probe = {"path": "main.py", "probe": {"code": "from main import x\nprint(x)", "expected": "1"}}
        with patch("liancode.tools.registry.command", new=AsyncMock(return_value=("ok", 0))) as command:
            for args in ({}, probe, probe):
                result = await tools.invoke("run_tests", args, return_outcome=True)
                self.assertEqual(result.status, "completed", result.output)
            command.assert_awaited_once()
        self.approve.assert_not_awaited()
        self.assertFalse(self.store.settings("test_approvals"))
        decisions = [data for kind, data in self.events if kind == "tool_permission"]
        self.assertEqual([(d["approval"], d["permission_mode"], d["resource"]) for d in decisions],
                         [("approved_mode", "full", path) for path in (".", "main.py", "main.py")])

    async def test_tests_respect_assist_and_explicit_project_rules(self):
        (self.project / "main.py").write_text("x = 1")
        args = {"path": "main.py", "probe": {"code": "from main import x\nprint(x)", "expected": "1"}}
        self.approve.return_value = False
        assist = self.tools(permission_mode="assist")
        self.assertEqual((await assist.invoke("run_tests", args, return_outcome=True)).status, "denied")
        full = self.tools(permission_mode="full")
        for policy in ("ask", "deny"):
            self.store.save(f"permissions:{self.project}", "run_tests", policy)
            self.assertEqual((await full.invoke("run_tests", args, return_outcome=True)).status, "denied")
        self.assertEqual(self.approve.await_count, 2)

    async def test_default_requires_approval_then_reuses_verified_test_command(self):
        manifest = self.project / "package.json"
        manifest.write_text('{"scripts":{"test":"echo one"}}', encoding="utf-8")
        self.approve.return_value = ApprovalChoice.REUSE
        with patch("liancode.tools.registry.command", new=AsyncMock(return_value=("ok", 0))) as command:
            first = await self.tools().invoke("run_tests", {}, return_outcome=True)
            self.assertEqual(first.status, "completed")
            self.assertIn("npm test", self.approve.await_args.args[0])
            self.assertEqual(command.await_args.args[1], "npm test")

            self.approve.reset_mock()
            second = await self.tools().invoke("run_tests", {}, return_outcome=True)
            self.assertEqual(second.status, "completed")
            self.approve.assert_not_awaited()

            manifest.write_text('{"scripts":{"test":"echo one","pretest":"echo changed"}}', encoding="utf-8")
            self.approve.return_value = False
            third = await self.tools().invoke("run_tests", {}, return_outcome=True)
            self.assertEqual(third.status, "denied")
            self.approve.assert_awaited_once()
            self.assertEqual(command.await_count, 2)

            self.store.save(f"permissions:{self.project}", "run_tests", "deny")
            self.approve.reset_mock()
            self.assertEqual((await self.tools().invoke("run_tests", {}, return_outcome=True)).status, "denied")
            self.approve.assert_not_awaited()

    async def test_probe_rechecks_denial_while_awaiting_approval(self):
        (self.project / "main.py").write_text("x = 1")
        async def revoke(_):
            self.store.save(f"permissions:{self.project}", "run_tests", "deny")
            return True
        self.approve.side_effect = revoke
        result = await self.tools().invoke("run_tests", {"path": "main.py", "probe": {
            "code": "from main import x\nprint(x)", "expected": "1"}}, return_outcome=True)
        self.assertEqual(result.status, "denied")
        self.assertFalse(any(kind == "check" for kind, _ in self.events))

    async def test_probe_rejects_a_constant_print_that_never_uses_the_target(self):
        (self.project / "main.py").write_text("raise RuntimeError()")
        result = await self.tools().invoke("run_tests", {"path": "main.py", "probe": {
            "code": "print('pass')", "expected": "pass"}}, return_outcome=True)
        self.assertEqual(result.status, "failed")

    async def test_probe_checks_a_cli_in_its_directory_and_never_reuses_approval(self):
        folder = self.project / "有 空格"
        folder.mkdir()
        (folder / "main.py").write_text("import sys\nprint(int(sys.argv[1]) * 2)", encoding="utf-8")
        tools = self.tools()
        args = {"path": "有 空格/main.py", "probe": {
            "code": "import subprocess,sys\nsubprocess.run([sys.executable, target, '7'], check=True)",
            "expected": "14"}}
        for _ in range(2):
            result = await tools.invoke("run_tests", args, return_outcome=True)
            self.assertEqual(result.status, "completed", result.output)
        self.assertEqual(self.approve.await_count, 2)
        self.assertEqual([p.name for p in folder.iterdir()], ["main.py"])

    async def test_tests_once_does_not_persist_and_policy_ask_overrides_reuse(self):
        (self.project / "tests").mkdir()
        (self.project / "tests" / "test_demo.py").write_text("", encoding="utf-8")
        with patch("liancode.tools.registry.command", new=AsyncMock(return_value=("ok", 0))) as command:
            self.assertEqual((await self.tools().invoke("run_tests", {}, return_outcome=True)).status, "completed")
            self.approve.assert_awaited_once()
            self.assertIn("-m unittest discover -s tests", command.await_args.args[1])
            self.approve.return_value = ApprovalChoice.REUSE
            await self.tools().invoke("run_tests", {})
            self.assertEqual(self.approve.await_count, 2)
            self.store.save(f"permissions:{self.project}", "run_tests", "ask")
            self.approve.return_value = False
            self.assertEqual((await self.tools().invoke("run_tests", {}, return_outcome=True)).status, "denied")
            self.assertEqual(self.approve.await_count, 3)

    async def test_same_declared_node_test_reuses_across_two_projects(self):
        first = self.project / "first"
        second = self.project / "second"
        for project in (first, second):
            project.mkdir()
            (project / "package.json").write_text(
                f'{{"name":"{project.name}","scripts":{{"test":"echo fixture"}}}}', encoding="utf-8",
            )
        self.approve.return_value = ApprovalChoice.REUSE
        with patch("liancode.tools.registry.command", new=AsyncMock(return_value=("ok", 0))) as command:
            first_run = Tools(first, self.approve, lambda *_: None, self.store)
            second_run = Tools(second, self.approve, lambda *_: None, self.store)
            await first_run.invoke("run_tests", {})
            self.assertIn("其他项目", str(self.approve.await_args.args[0]))
            outcome = await second_run.invoke("run_tests", {}, return_outcome=True)
            self.assertEqual(outcome.status, "completed")
            self.approve.assert_awaited_once()
            self.assertEqual(command.await_count, 2)

    async def test_tests_emit_command_output_and_real_exit_status(self):
        tests = self.project / "tests"
        tests.mkdir()
        (tests / "test_demo.py").write_text(
            "import unittest\nclass Fixture(unittest.TestCase):\n"
            "    def test_demo(self):\n        print('coding-tool live output')\n"
            "        self.assertTrue(True)\n", encoding="utf-8",
        )
        outcome = await self.tools().invoke("run_tests", {}, return_outcome=True)
        self.assertEqual(outcome.status, "completed", outcome.output)
        self.assertIn("Ran 1 test", outcome.output)
        self.assertTrue(any("coding-tool live output" in data["text"] for kind, data in self.events
                            if kind == "tool_output"))

    async def test_tests_never_allow_dangerous_declared_scripts(self):
        (self.project / "package.json").write_text('{"scripts":{"test":"diskpart"}}', encoding="utf-8")
        outcome = await self.tools(permission_mode="full").invoke("run_tests", {}, return_outcome=True)
        self.assertEqual(outcome.status, "denied", outcome.output)
        self.approve.assert_not_awaited()
        self.assertTrue(any(data["decision"] == "blocked" and data["classification"] == "never"
                            for kind, data in self.events if kind == "tool_permission"))
