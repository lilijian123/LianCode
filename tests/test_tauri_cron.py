import asyncio
import tempfile
import unittest
from dataclasses import asdict
from pathlib import Path
from unittest.mock import AsyncMock, patch

from liancode.agent.desktop_cron import run_due_schedule
from liancode.agent.model import ModelConnection
from liancode.collaboration import CronScheduler
from liancode.storage import Store


class TauriCronTest(unittest.IsolatedAsyncioTestCase):
    async def test_existing_due_schedule_runs_on_its_saved_task_and_connection(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder) / "app.db")
            task = store.new_task(folder, "计划任务")
            config = ModelConnection("local", "http://127.0.0.1:1", "model")
            store.save("models", config.name, asdict(config))
            store.save("cron_connections", str(task), config.name)
            scheduler = CronScheduler(store, task)
            scheduler.add("定期检查", "* * * * *", "检查代码", one_shot=True)
            agent = AsyncMock()
            agent.run.return_value = "已完成"
            runs = {}
            with patch("liancode.agent.desktop_cron.keyring.get_password", return_value=None):
                await run_due_schedule(store, runs, agent)
                await run_due_schedule(store, runs, agent)
            agent.run.assert_awaited_once()
            self.assertEqual(agent.run.await_args.args[:5], (task, folder, config, "", "计划任务 · 检查代码"))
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
