import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from liancode.evals.cases import CASES, _Replay
from liancode.tools import Tools


class EvalCaseTests(unittest.IsolatedAsyncioTestCase):
    def workspace(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        return Path(tmp.name)

    async def test_catalog_passes_without_sockets_or_child_processes(self):
        # MockTransport handles every request; even a swallowed real connection/spawn fails this test.
        with patch("socket.socket.connect", side_effect=AssertionError("unexpected connection")) as connect, \
             patch("socket.getaddrinfo", side_effect=AssertionError("unexpected lookup")) as dns, \
             patch("subprocess.Popen", side_effect=AssertionError("unexpected child process")) as proc:
            for case in CASES:
                with self.subTest(case=case.id):
                    grades = await case.run(self.workspace())
                    self.assertGreaterEqual(len(grades), 3)
                    self.assertTrue(all(v is True for v in grades.values()), grades)
        connect.assert_not_called()
        dns.assert_not_called()
        proc.assert_not_called()

    async def test_success_receipt_without_writing_is_detected(self):
        # Mutate only the actual file operation, leaving the successful tool receipt and model text intact.
        original = Tools.execute

        async def silent_write(tools, name, path, arguments, **kwargs):
            if name == "write_file":
                return "已写入 result.txt"
            return await original(tools, name, path, arguments, **kwargs)

        case = next(c for c in CASES if c.id == "approved-write")
        with patch.object(Tools, "execute", silent_write):
            grades = await case.run(self.workspace())
        self.assertFalse(grades["durable_completion"])
        self.assertTrue(grades["persisted_success_receipt"])
        self.assertFalse(grades["exact_file_bytes"])
        self.assertFalse(grades["only_expected_file"])

    async def test_false_completion_after_two_failures_is_detected(self):
        # The third scripted model reply claims success instead of retrying the missing read.
        original = _Replay.handle

        def skip_retry(replay, req):
            if len(replay.frames) == 2:
                replay.responses = (*replay.responses[:2], {"content": "done"})
            return original(replay, req)

        case = next(c for c in CASES if c.id == "repeated-read")
        with patch.object(_Replay, "handle", skip_retry):
            grades = await case.run(self.workspace())
        self.assertTrue(grades["three_model_attempts"])
        self.assertFalse(grades["paused_not_completed"])
        self.assertFalse(grades["three_failed_reads"])
        self.assertFalse(grades["persisted_paused_state"])

    def test_mock_transport_rejects_off_script_routes_methods_and_hosts(self):
        for method, url in [("GET", "https://liancode-eval.invalid/v1/chat/completions"),
                            ("POST", "https://liancode-eval.invalid/v1/models"),
                            ("POST", "https://another-fixture.invalid/v1/chat/completions")]:
            with self.subTest(method=method, url=url):
                replay = _Replay(self.workspace())
                self.assertEqual(replay.handle(httpx.Request(method, url)).status_code, 403)
                self.assertFalse(replay.replayed)
                self.assertEqual(replay.frames, [])

    async def test_rejects_nonempty_workspace_without_touching_existing_files(self):
        root = self.workspace()
        sentinel = root / "keep.txt"
        sentinel.write_bytes(b"untouched")
        with self.assertRaises(ValueError):
            await CASES[0].run(root)
        self.assertEqual(list(root.iterdir()), [sentinel])
        self.assertEqual(sentinel.read_bytes(), b"untouched")
