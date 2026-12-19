import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import httpx

from liancode.agent.desktop_doctor import _git, inspect_environment
from liancode.agent.providers import Providers
from liancode.storage import Store


class GitProbeTest(unittest.TestCase):
    version = subprocess.CompletedProcess([], 0, "git version 2.45.0\n", "")

    def test_probes_are_read_only_and_never_inherit_desktop_input_or_repository(self):
        with (patch.dict(os.environ, GIT_DIR="wrong", GIT_WORK_TREE="wrong", GIT_INDEX_FILE="wrong"),
              patch("subprocess.run", side_effect=[
                  self.version, subprocess.CompletedProcess([], 0, "true\n", "")
              ]) as run):
            status, detail = _git("示例 项目")
        self.assertEqual(status, "ok")
        self.assertIn("已识别", detail)
        self.assertEqual(run.call_count, 2)
        for call in run.call_args_list:
            self.assertEqual(call.kwargs["stdin"], subprocess.DEVNULL)
            self.assertLessEqual(call.kwargs["timeout"], 3)
            env = call.kwargs["env"]
            self.assertTrue({"GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"}.isdisjoint(env))
            self.assertEqual(env["GIT_TERMINAL_PROMPT"], "0")
            self.assertEqual(env["GIT_OPTIONAL_LOCKS"], "0")
        self.assertEqual(run.call_args_list[1].args[0][-4:],
                         ["-C", "示例 项目", "rev-parse", "--is-inside-work-tree"])

    def test_no_project_checks_only_version(self):
        with patch("subprocess.run", return_value=self.version) as run:
            self.assertEqual(_git(None), ("ok", "git version 2.45.0"))
        run.assert_called_once()

    def test_plain_folder_bare_repo_and_read_errors_are_not_confused(self):
        cases = [
            (128, "", "fatal: not a git repository (or any of the parent directories): .git", "ok", "普通目录"),
            (0, "false", "", "warning", "不在工作树"),
            (128, "", "fatal: cannot change to 'private-path': No such file or directory", "error", "项目目录"),
            (128, "", "fatal: detected dubious ownership in repository at 'private-path'", "error", "所有权"),
            (128, "", "fatal: not a git repository: 'private-path'", "error", "仓库"),
            (128, "", "fatal: bad config line 1 in file private-path", "error", "仓库"),
        ]
        for code, stdout, stderr, expected, reason in cases:
            with (self.subTest(stderr=stderr), patch("subprocess.run", side_effect=[
                    self.version, subprocess.CompletedProcess([], code, stdout, stderr)
            ])):
                status, detail = _git("private-path")
                self.assertEqual(status, expected)
                self.assertIn(reason, detail)
                self.assertNotIn("private-path", detail)

    def test_missing_executable_and_timeouts_distinguish_the_failed_step(self):
        timeout = subprocess.TimeoutExpired("private-path", 3)
        for effects, reason in (([FileNotFoundError()], "未找到 Git"), ([timeout], "版本"),
                                ([self.version, timeout], "工作树")):
            with self.subTest(reason=reason), patch("subprocess.run", side_effect=effects):
                status, detail = _git("private-path")
                self.assertEqual(status, "error")
                self.assertIn(reason, detail)
                self.assertNotIn("private-path", detail)


class DoctorTest(unittest.IsolatedAsyncioTestCase):
    async def test_partial_failures_are_timed_and_do_not_run_tools(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            store = Store(root / "doctor.db")
            store.save("mcp", "timeout", {"enabled": True, "endpoint": "https://test.invalid/mcp"})
            store.save("mcp", "disabled", {"enabled": False, "endpoint": "https://test.invalid/disabled"})
            store.save("mcp", "healthy", {"enabled": True, "endpoint": "https://test.invalid/healthy"})
            providers = Providers(root / "providers.json")
            async def probe(endpoint):
                if endpoint.endswith("/mcp"):
                    raise TimeoutError
                return [{"name": "fixture"}]
            discover = AsyncMock(side_effect=probe)
            with (patch("liancode.agent.desktop_doctor.discover", discover),
                  patch("liancode.agent.desktop_doctor.keyring.get_password", side_effect=RuntimeError("sensitive body")),
                  patch("liancode.agent.desktop_doctor.search_location", return_value="")):
                async with httpx.AsyncClient() as client:
                    rows = await inspect_environment(store, providers, client, None)
        checks = {row["id"]: row for row in rows}
        self.assertEqual(checks["sqlite"]["status"], "ok")
        self.assertEqual(checks["keyring"]["status"], "error")
        self.assertEqual(checks["mcp:timeout"]["detail"], "检查超时")
        self.assertEqual(checks["mcp:healthy"]["status"], "ok")
        self.assertEqual(checks["providers"]["status"], "warning")
        self.assertEqual(checks["search"]["status"], "skipped")
        self.assertIn("未配置 SearXNG", checks["search"]["detail"])
        self.assertIn("网址", checks["search"]["detail"])
        self.assertNotIn("suggestion", checks["search"])
        self.assertNotIn("sensitive body", repr(rows))
        self.assertNotIn("mcp:disabled", checks)
        self.assertEqual(discover.await_count, 2)
        self.assertTrue(all(row["elapsed_ms"] >= 0 for row in rows))

    async def test_search_respects_disabled_tools_and_project_permissions_and_reports_broken_configuration(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            store = Store(root / "doctor.db")
            providers = Providers(root / "providers.json")
            handler = Mock(return_value=httpx.Response(403))
            with (patch("liancode.agent.desktop_doctor.keyring.get_password", return_value=None),
                  patch("liancode.agent.desktop_doctor._git", return_value=("ok", "git")),
                  patch.dict(os.environ, LIANCODE_SEARXNG_URL="https://search.invalid/")):
                async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                    async def search():
                        checks = await inspect_environment(store, providers, client, str(root))
                        return next(row for row in checks if row["id"] == "search")

                    store.save("disabled_tools", "web_search", True)
                    row = await search()
                    self.assertEqual(row["status"], "disabled")
                    self.assertIn("关闭", row["detail"])
                    store.delete("disabled_tools", "web_search")
                    store.save(f"permissions:{root}", "web_search", "deny")
                    row = await search()
                    self.assertEqual(row["status"], "disabled")
                    self.assertIn("项目", row["detail"])
                    handler.assert_not_called()
                    store.delete(f"permissions:{root}", "web_search")
                    failed = await search()
                    self.assertEqual(failed["status"], "error")
                    self.assertIn("403", failed["detail"])
                    handler.assert_called_once()
                    handler.return_value = httpx.Response(200, json={"results": []})
                    self.assertEqual((await search())["status"], "ok")
