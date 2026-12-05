import asyncio
import tempfile
import unittest
from dataclasses import asdict, replace
from pathlib import Path
from unittest.mock import AsyncMock, patch

from liancode.agent.desktop_cron import run_due_schedule
from liancode.agent.model import ModelConnection
from liancode.agent.providers import Providers
from liancode.collaboration import CronScheduler
from liancode.storage import Store


class TauriCronTest(unittest.IsolatedAsyncioTestCase):
    async def test_existing_due_schedule_runs_on_its_saved_task_and_connection(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder) / "app.db")
            task = store.new_task(folder, "计划任务")
            config = ModelConnection("local", "http://127.0.0.1:1", "old-model")
            store.save("models", config.name, asdict(config))
            store.save("cron_connections", str(task), config.name)
            scheduler = CronScheduler(store, task)
            scheduler.add("定期检查", "* * * * *", "检查代码", one_shot=True)
            agent = AsyncMock()
            agent.run.return_value = "已完成"
            runs = {}
            providers = Providers(Path(folder) / "providers.json")
            passwords = {config.name: "fixture-key"}
            with (patch("liancode.agent.providers.keyring.get_password", side_effect=lambda _, name: passwords.get(name)),
                  patch("liancode.agent.providers.keyring.set_password", side_effect=lambda _, name, key: passwords.update({name: key})),
                  patch("liancode.agent.desktop_cron.Agent", return_value=agent)):
                providers.migrate_legacy(store.settings("models"), config.name)
                canonical = providers.aliases()[config.name]
                provider, = (await providers.respond("provider_list", {}))["providers"]
                provider["models"].insert(0, {"id": "new-default"})
                self.assertTrue((await providers.respond("provider_save", {"provider": provider}))["ok"])
                await run_due_schedule(store, runs, agent, providers=providers)
                await run_due_schedule(store, runs, agent, providers=providers)
            agent.run.assert_awaited_once()
            self.assertEqual(agent.run.await_args.args[:5],
                             (task, folder, replace(config, name=canonical), "fixture-key", "计划任务 · 检查代码"))
            self.assertEqual(store.settings("cron_connections")[str(task)], config.name)
            self.assertTrue(agent.run.await_args.kwargs["unattended"])
            self.assertEqual(scheduler.list()[0]["status"], "completed")
            self.assertEqual(runs, {})

    async def test_window_shutdown_preserves_unknown_schedule_state(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder) / "app.db")
            task = store.new_task(folder, "任务")
            config = ModelConnection("local", "http://127.0.0.1:1", "model")
            store.save("models", config.name, asdict(config))
            store.save("cron_connections", str(task), config.name)
            scheduler = CronScheduler(store, task)
            scheduler.add("检查", "* * * * *", "检查代码", one_shot=True)
            started = asyncio.Event()

            async def model(*args, **kwargs):
                started.set()
                try:
                    await asyncio.Future()
                except asyncio.CancelledError:
                    return "已停止"

            agent = AsyncMock()
            agent.run.side_effect = model
            with patch("liancode.agent.desktop_cron.keyring.get_password", return_value=None):
                poller = asyncio.create_task(run_due_schedule(store, {}, agent))
                await asyncio.wait_for(started.wait(), 1)
                poller.cancel()
                await asyncio.gather(poller, return_exceptions=True)
            self.assertEqual(scheduler.list()[0]["status"], "running")
