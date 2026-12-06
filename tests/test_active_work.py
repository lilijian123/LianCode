import asyncio
import json
import tempfile
import unittest
from pathlib import Path

import httpx

from liancode.agent.desktop_bridge import DesktopSessionServer
from liancode.collaboration.active import ActiveWork, WorkStopped, current_work
from liancode.storage import Store


class ActiveWorkTest(unittest.IsolatedAsyncioTestCase):
    async def test_bridge_reconnect_recovers_current_workers_and_terminal_log(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(Path(directory) / "work.db")
            task = store.new_task(directory, "Owner")
            async with httpx.AsyncClient() as client:
                bridge = DesktopSessionServer(store, "test", None, client)
                async with await bridge.start() as server:
                    host, port = server.sockets[0].getsockname()[:2]

                    async def frame(after):
                        reader, writer = await asyncio.open_connection(host, port)
                        try:
                            for payload in ({"op": "auth", "token": "test"},
                                            {"op": "subscribe", "task": task, "last_seq": after}):
                                writer.write(json.dumps(payload).encode() + b"\n")
                            await writer.drain()
                            self.assertTrue(json.loads(await reader.readline())["ok"])
                            return json.loads(await reader.readline())
                        finally:
                            writer.close()
                            await writer.wait_closed()

                    async def run():
                        current_work.get().write("started")
                        await asyncio.Future()

                    running = asyncio.create_task(bridge.active_work.run(task, "command", "Job", "Fixture", run))
                    try:
                        async with asyncio.timeout(4):
                            while not store.event_cursor(task):
                                await asyncio.sleep(0)
                            first = await frame(0)
                            cursor = first["snapshot"]["event_seq"]
                            work, = first["snapshot"]["background_work"]
                            self.assertEqual(work["log"], "started")
                            self.assertEqual((await frame(cursor))["snapshot"]["background_work"], [work])
                            stopped = await bridge._respond({"op": "background_work_stop", "task": task, "id": work["id"]})
                            self.assertTrue(stopped["ok"])
                            with self.assertRaises(WorkStopped):
                                await running
                            after = await frame(cursor)
                            self.assertEqual(after["snapshot"]["background_work"], [])
                            self.assertEqual(after["events"][-1]["data"]["log"], "started")
                    finally:
                        if not running.done():
                            running.cancel()
                            await asyncio.gather(running, return_exceptions=True)
                        await bridge.close()

    async def test_parallel_summary_scopes_stop_and_keeps_job_logs(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(Path(directory) / "work.db")
            owner = store.new_task(directory, "Owner")
            other = store.new_task(directory, "Other")
            registry = ActiveWork(store)
            release = asyncio.Event()

            async def work():
                current_work.get().write("fixture output")
                await release.wait()
                return "done"

            kinds = ("command", "subagent", "worktree")
            workers = [asyncio.create_task(registry.run(owner, kind, kind, "starting", work)) for kind in kinds]
            try:
                async with asyncio.timeout(3):
                    while len(registry.snapshot(owner)) != len(kinds) or not all(
                        row["log"] for row in registry.snapshot(owner)
                    ):
                        await asyncio.sleep(0)
                rows = registry.snapshot(owner)
                self.assertEqual([row["kind"] for row in rows], list(kinds))
                self.assertEqual(registry.snapshot(other), [])
                target = rows[1]["id"]
                self.assertFalse(registry.stop(other, target))
                self.assertTrue(registry.stop(owner, target))
                with self.assertRaises(WorkStopped):
                    await workers[1]
                self.assertEqual([row["kind"] for row in registry.snapshot(owner)], ["command", "worktree"])
                self.assertFalse(workers[0].done())
                self.assertFalse(workers[2].done())
                finished = store.events(owner, "background_work_finished")
                self.assertEqual(finished[-1]["data"]["status"], "stopped")
                self.assertIn("fixture output", finished[-1]["data"]["log"])
            finally:
                release.set()
                await asyncio.gather(*workers, return_exceptions=True)
            self.assertEqual(registry.snapshot(owner), [])
