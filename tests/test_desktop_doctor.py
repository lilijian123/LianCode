import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx

from liancode.agent.desktop_doctor import inspect_environment
from liancode.agent.providers import Providers
from liancode.storage import Store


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
        self.assertEqual(checks["search"]["status"], "warning")
        self.assertNotIn("sensitive body", repr(rows))
        self.assertNotIn("mcp:disabled", checks)
        self.assertEqual(discover.await_count, 2)
        self.assertTrue(all(row["elapsed_ms"] >= 0 for row in rows))
