import asyncio
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import asynccontextmanager, suppress
from dataclasses import asdict
from pathlib import Path

from liancode.agent import ModelConnection
from liancode.collaboration import Teams, Worktrees
from liancode.orchestration import Planning
from liancode.storage import Store


@unittest.skipUnless(os.name == "nt", "sidecar can prove previous executor exit on Windows")
class HarnessRestartTest(unittest.IsolatedAsyncioTestCase):
    async def request(self, connection, op, **fields):
        reader, writer = connection
        writer.write(json.dumps(dict(fields, op=op)).encode() + b"\n")
        await writer.drain()
        return json.loads(await asyncio.wait_for(reader.readline(), 5))

    @asynccontextmanager
    async def session(self, path):
        token = "restart-test-token"
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "liancode.agent.sidecar", "--store", str(path), "--model", "fixture",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            env=dict(os.environ, LIANCODE_SESSION_TOKEN=token, NO_PROXY="127.0.0.1",
                     PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring"),
        )
        try:
            address = await asyncio.wait_for(process.stdout.readline(), 10)
            if not address:
                self.fail((await process.stderr.read()).decode(errors="replace"))
            connection = await asyncio.open_connection(**json.loads(address))
            try:
                self.assertEqual(await self.request(connection, "auth", token=token), {"ok": True})
                yield connection
            finally:
                connection[1].close()
                await connection[1].wait_closed()
        finally:
            if process.returncode is None:
                process.kill()
            await asyncio.wait_for(process.communicate(), 10)

    async def advance(self, connection, task, until):
        async with asyncio.timeout(15):
            while True:
                snapshot = await self.request(connection, "snapshot", task=task)
                if until(snapshot):
                    return
                if not snapshot["active"]:
                    events = (await self.request(connection, "events", task=task))["events"]
                    self.fail([(row["kind"], row["data"]) for row in events[-12:]])
                if approval := snapshot["approval"]:
                    self.assertEqual(await self.request(connection, "approve", task=task,
                                                        approval_id=approval["approval_id"], allow=True), {"ok": True})
                await asyncio.sleep(0.02)

    async def test_sidecar_restart_recovers_two_worktrees_and_deduplicates_interrupted_request(self):
        original_workers = set()
        resumed_workers = set()
        both_resumed = asyncio.Event()
        restarting = False

        async def model(reader, writer):
            try:
                headers = await reader.readuntil(b"\r\n\r\n")
                length = int(next(line.split(b":", 1)[1] for line in headers.splitlines()
                                  if line.lower().startswith(b"content-length:")))
                messages = json.loads(await reader.readexactly(length))["messages"]
                delta = {"content": "已核对"}
                if messages[0]["content"].startswith("队友 ") and messages[-1]["role"] != "tool":
                    key = json.loads(messages[1]["content"])["assignment"]["id"]
                    if not restarting:
                        original_workers.add(key)
                        # Terminating the sidecar can reset its HTTP connections.
                        with suppress(ConnectionResetError):
                            await reader.read()
                        return
                    resumed_workers.add(key)
                    if resumed_workers == set(nodes):
                        both_resumed.set()
                    await asyncio.wait_for(both_resumed.wait(), 10)
                    delta = {"tool_calls": [
                        {"index": index, "id": name, "function": {"name": name, "arguments": json.dumps(arguments)}}
                        for index, (name, arguments) in enumerate((
                            ("write_file", {"path": "worker.txt", "text": key}),
                            ("team_finish", {"success": True, "detail": "已写入验收文件"}),
                        ))
                    ]}
                body = ("data: " + json.dumps({"choices": [{"delta": delta}]}) + "\n\ndata: [DONE]\n\n").encode()
                writer.write(b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: " +
                             str(len(body)).encode() + b"\r\n\r\n" + body)
                await writer.drain()
            finally:
                writer.close()
                with suppress(ConnectionResetError):
                    await writer.wait_closed()

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            project = root / "project"
            project.mkdir()
            (project / "base.txt").write_text("baseline", encoding="utf-8")
            for args in (("init", "-q"), ("add", "base.txt"), ("-c", "user.name=Fixture", "-c",
                         "user.email=fixture@example.test", "commit", "-qm", "base")):
                await asyncio.to_thread(subprocess.run, ["git", *args], cwd=project, check=True, capture_output=True)
            path = root / "app.db"
            store = Store(path)
            task = store.new_task(str(project), "重启验收")
            plan = Planning(store, project, task)
            nodes = [plan.create(name)["id"] for name in ("first", "second")]
            team = Teams(store, task, plan)
            for name in ("one", "two"):
                team.spawn(name, "Developer", require_plan=False)
            worktrees = Worktrees(store, task, project, plan)
            request = {"task": task, "request_id": "before-restart", "prompt": "执行就绪任务"}

            async with await asyncio.start_server(model, "127.0.0.1", 0) as endpoint:
                port = endpoint.sockets[0].getsockname()[1]
                config = ModelConnection("fixture", f"http://127.0.0.1:{port}/v1", "test")
                store.save("models", "fixture", asdict(config))
                async with self.session(path) as connection:
                    self.assertEqual(await self.request(connection, "submit", **request),
                                     {"ok": True, "duplicate": False})
                    await self.advance(connection, task, lambda _: original_workers == set(nodes))
                    before = {key: worktrees.binding_for(key) for key in nodes}
                    self.assertNotEqual(before[nodes[0]]["path"], before[nodes[1]]["path"])
                    for key in nodes:
                        self.assertEqual(plan.get(key)["status"], "in_progress")
                        self.assertEqual((Path(before[key]["path"]) / "base.txt").read_text(encoding="utf-8"), "baseline")

                # The previous process is reaped. Advance persisted lease times without waiting five minutes.
                with team.records.change() as data:
                    for lease in data["claims"].values():
                        lease["expires_at"] = 0
                restarting = True
                async with self.session(path) as connection:
                    replay = (await self.request(connection, "events", task=task))["events"]
                    self.assertEqual(replay[-1]["kind"], "transport_finished")
                    self.assertEqual(replay[-1]["data"], {"request_id": "before-restart", "status": "已中断"})
                    self.assertEqual(await self.request(connection, "submit", **request), {"ok": True, "duplicate": True})
                    self.assertEqual((await self.request(connection, "events", task=task,
                                                         after=replay[-1]["seq"]))["events"], [])
                    fresh = dict(request, request_id="after-restart", prompt="恢复就绪任务")
                    self.assertEqual(await self.request(connection, "submit", **fresh), {"ok": True, "duplicate": False})
                    await self.advance(connection, task, lambda snapshot: not snapshot["active"])
                    events = (await self.request(connection, "events", task=task))["events"]

            self.assertEqual([row["data"] for row in events if row["kind"] == "transport_finished"], [
                {"request_id": "before-restart", "status": "已中断"},
                {"request_id": "after-restart", "status": "已完成"},
            ])
            self.assertEqual(sum(row["kind"] == "run_started" for row in events), 2)
            self.assertEqual({row["data"]["id"]: row["data"]["status"] for row in events
                              if row["kind"] == "team_recovery"}, dict.fromkeys(nodes, "pending"))
            self.assertEqual(resumed_workers, set(nodes))
            self.assertFalse((project / "worker.txt").exists())
            for key in nodes:
                recovered = worktrees.binding_for(key)
                self.assertEqual(recovered["path"], before[key]["path"])
                self.assertGreater(recovered["lease_version"], before[key]["lease_version"])
                self.assertEqual(plan.get(key)["status"], "review")
                self.assertEqual((Path(recovered["path"]) / "worker.txt").read_text(encoding="utf-8"), key)
