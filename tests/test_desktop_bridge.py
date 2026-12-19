import asyncio
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from threading import Event
from time import time
from unittest.mock import patch

import httpx
from keyring.backend import KeyringBackend

from liancode.agent.desktop_bridge import DesktopSessionServer
from liancode.agent.transport import exclusive_session_writer
from liancode.collaboration import Teams
from liancode.orchestration import Planning
from liancode.storage import Store


class TemporaryKeyring(KeyringBackend):
    priority = 1

    def __init__(self):
        self.passwords = {}

    def get_password(self, service, username):
        return self.passwords.get((service, username))

    def set_password(self, service, username, password):
        self.passwords[service, username] = password

    def delete_password(self, service, username):
        del self.passwords[service, username]


class DesktopBridgeTests(unittest.IsolatedAsyncioTestCase):
    @unittest.skipUnless(shutil.which("git"), "Git is not installed")
    async def test_doctor_probes_a_real_worktree_with_desktop_stdin_held_open(self):
        subprocess.run(["git", "init", "--quiet", str(self.project)], stdin=subprocess.DEVNULL, check=True)
        task = Store(self.database).new_task(str(self.project), "体检")
        for _ in range(2):
            result = await self.request("doctor", task=task)
            checks = {row["id"]: row for row in result["report"]["checks"]}
            self.assertEqual(checks["git"]["status"], "ok", checks["git"])
            self.assertIn("已识别", checks["git"]["detail"])
            self.assertEqual(checks["search"]["status"], "skipped")
            self.assertIsNone(self.process.returncode)

    async def test_doctor_reports_write_contention_without_submitting_model_messages(self):
        requests = []

        async def serve(reader, writer):
            try:
                headers = await reader.readuntil(b"\r\n\r\n")
                method, path, _ = headers.splitlines()[0].split()
                requests.append((method, path.split(b"?")[0]))
                payload = b'{"results":[]}' if path.startswith(b"/meta/") else b'{"data":[]}'
                writer.write(b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Type: application/json\r\nContent-Length: "
                             + str(len(payload)).encode() + b"\r\n\r\n" + payload)
                await writer.drain()
            finally:
                writer.close()
                await writer.wait_closed()

        store = Store(self.database)
        task = store.new_task(str(self.project), "体检")
        async with await asyncio.start_server(serve, "127.0.0.1", 0) as server:
            url = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"
            provider = {"id": "doctor", "name": "Fixture", "preset": "custom-openai", "protocol": "openai",
                        "endpoint": url + "/vendor", "network_mode": "direct", "models": [{"id": "test"}]}
            self.assertTrue((await self.request("provider_save", provider=provider, secret="fixture-doctor-key"))["ok"])
            store.save("network", "searxng_url", url + "/meta")
            with closing(sqlite3.connect(self.database)) as writer:
                writer.execute("BEGIN IMMEDIATE")
                busy = await self.request("doctor", task=task)
                self.assertTrue(busy["ok"])
                self.assertFalse(busy["persisted"])
                row = next(row for row in busy["report"]["checks"] if row["id"] == "sqlite")
                self.assertEqual(row["status"], "warning")
                writer.rollback()
            result = await self.request("doctor", task=task)
        self.assertTrue(result["ok"])
        self.assertTrue(result["persisted"])
        report = result["report"]
        checks = {row["id"]: row for row in report["checks"]}
        self.assertEqual(checks["sqlite"]["status"], "ok")
        self.assertEqual(checks["provider:doctor"]["status"], "ok")
        self.assertEqual(checks["search"]["status"], "ok")
        self.assertNotIn("fixture-doctor-key", repr(report))
        self.assertEqual(store.events(task, "doctor_report")[0]["data"], report)
        self.assertEqual(store.messages(task), [])
        self.assertEqual(store.events(task, "run_started"), [])
        self.assertCountEqual(requests, [(b"GET", b"/vendor/models"), (b"GET", b"/meta/search")] * 2)

    async def asyncSetUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.workspace = Path(directory.name).resolve()
        self.project = self.workspace / "workspace"
        self.project.mkdir()
        self.database = self.workspace / "data" / "liancode.db"
        self.token = "bridge-test-token"
        await self.start_bridge()
        self.addAsyncCleanup(self.stop_bridge)

    async def start_bridge(self):
        self.process = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "liancode.agent.sidecar", "--desktop-bridge",
            "--store", str(self.database), "--port", "0",
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            env=dict(os.environ, LIANCODE_SESSION_TOKEN=self.token, PYTHONPATH=str(Path(__file__).parent),
                     PYTHON_KEYRING_BACKEND="test_desktop_bridge.TemporaryKeyring",
                     LIANCODE_SEARXNG_URL="",
                     LIANCODE_HARNESS_HOME=str(self.workspace / ".harness")),
        )
        line = await asyncio.wait_for(self.process.stdout.readline(), 10)
        self.assertTrue(line, (await self.process.stderr.read()).decode(errors="replace") if not line else "")
        address = json.loads(line)
        self.assertEqual(address["host"], "127.0.0.1")
        self.assertEqual(address.keys(), {"status", "host", "port"})
        self.assertEqual(address["status"], "ready")
        self.host, self.port = address["host"], address["port"]

    async def stop_bridge(self):
        self.process.stdin.close()
        try:
            await asyncio.wait_for(self.process.wait(), 5)
        except TimeoutError:
            self.process.kill()
            await self.process.wait()
            raise

    async def subscribe(self, task, last_seq):
        reader, writer = await asyncio.open_connection(self.host, self.port)
        self.addCleanup(writer.close)
        writer.write(json.dumps({"op": "auth", "token": self.token}).encode() + b"\n")
        self.assertEqual(json.loads(await asyncio.wait_for(reader.readline(), 5)), {"ok": True})
        writer.write(json.dumps({"op": "subscribe", "task": task, "last_seq": last_seq}).encode() + b"\n")
        await writer.drain()
        return reader, writer

    async def test_subscription_replays_events_and_reconciles_approval_after_restart(self):
        await self.request("add_project", path=str(self.project))
        task = (await self.request("new_task", project=str(self.project), title="重启恢复"))["task"]["id"]
        config = {"name": "test", "endpoint": "http://127.0.0.1:1/v1", "model": "fixture"}
        self.assertTrue((await self.request("save_model", config=config))["ok"])

        async def until(reader, condition, replay=None):
            async with asyncio.timeout(10):
                while line := await reader.readline():
                    frame = json.loads(line)
                    self.assertTrue(frame["ok"], frame)
                    if replay is not None:
                        replay.extend(frame.get("events", []))
                    if "snapshot" in frame and condition(frame["snapshot"]):
                        return frame
            self.fail("会话推送在收到目标状态前关闭")

        reader, writer = await self.subscribe(task, 0)
        initial = await until(reader, lambda snapshot: not snapshot["active"])
        cursor = initial["snapshot"]["event_seq"]
        writer.close()
        await writer.wait_closed()
        self.assertTrue((await self.request("submit", task=task, model="test", request_id="before-crash",
                                            prompt="写文件",
                                            direct={"name": "write_file", "arguments": {
                                                "path": "sample.txt", "text": "内容"}}))["ok"])
        reader, _ = await self.subscribe(task, cursor)
        seen = []
        approval = await until(reader, lambda snapshot: snapshot["approval"], seen)
        approval_cursor = approval["snapshot"]["event_seq"]
        self.assertGreater(approval_cursor, cursor)
        self.assertEqual([event["seq"] for event in seen], sorted({event["seq"] for event in seen}))
        self.assertEqual(seen, (await self.request("events", task=task, after=cursor))["events"])
        store = Store(self.database)
        store.save("collaboration:jobs", str(task), {
            "job": {"id": "job", "label": "未完成命令", "status": "running", "notified": False},
        })
        planning = Planning(store, self.project, task)
        planned = planning.create("中断的团队任务")["id"]
        team = Teams(store, task, planning)
        team.spawn("worker", "developer", require_plan=False)
        self.assertEqual(team.claim_ready("worker")["task_id"], planned)

        self.process.kill()
        await self.process.wait()
        await self.start_bridge()
        reader, _ = await self.subscribe(task, approval_cursor)
        recovered = await until(reader, lambda snapshot: not snapshot["active"])
        self.assertIsNone(recovered["snapshot"]["approval"])
        events = recovered["events"]
        self.assertEqual(events, (await self.request("events", task=task, after=approval_cursor))["events"])
        self.assertEqual(events[-1]["data"]["status"], "已中断")
        self.assertFalse((self.project / "sample.txt").exists())
        job = store.settings("collaboration:jobs")[str(task)]["job"]
        self.assertEqual(job["status"], "interrupted")
        self.assertEqual(job["result_sequence"], 1)
        self.assertEqual(team.list()[0]["status"], "interrupted")
        self.assertEqual([claim["task_id"] for claim in team.expired_claims()], [planned])

    async def test_sqlite_reader_keeps_working_while_another_connection_writes(self):
        store = Store(self.database)
        with closing(sqlite3.connect(self.database)) as writer, writer:
            writer.execute("BEGIN EXCLUSIVE")
            writer.execute("INSERT INTO tasks(project,title) VALUES(?,?)", (str(self.project), "尚未提交"))
            self.assertEqual((await self.request("list_tasks"))["tasks"], [])
            with closing(store.connect()) as reader:
                self.assertEqual(reader.execute("PRAGMA journal_mode").fetchone()[0], "wal")
                self.assertGreater(reader.execute("PRAGMA busy_timeout").fetchone()[0], 0)

    async def test_completed_turn_can_be_previewed_and_rolled_back_by_its_owner(self):
        store = Store(self.database)
        subprocess.run(["git", "init", "-q"], cwd=self.project, check=True)
        task = store.new_task(str(self.project), "回滚")
        another = store.new_task(str(self.project), "其他对话")
        config = {"name": "test", "endpoint": "http://127.0.0.1:1/v1", "model": "fixture"}
        self.assertTrue((await self.request("save_model", config=config))["ok"])
        target = self.project / "work.txt"
        target.write_bytes(b"before\r\n")
        self.assertTrue((await self.request("submit", task=task, model="test", request_id="rollback-source",
                                            prompt="修改文件", permission_mode="assist",
                                            direct={"name": "write_file", "arguments": {
                                                "path": "work.txt", "text": "after"}}))["ok"])
        reader, _ = await self.subscribe(task, 0)
        async with asyncio.timeout(10):
            while line := await reader.readline():
                frame = json.loads(line)
                if not frame.get("snapshot", {}).get("active", True):
                    break
        self.assertEqual(target.read_bytes(), b"after")
        run = store.events(task, "round_checkpoint")[0]["data"]["run"]
        self.assertEqual(await self.request("rollback_preview", task=another, run=run),
                         {"ok": False, "error": "task_not_found"})
        expected = [{"path": "work.txt", "change": "修改", "conflict": False}]
        self.assertEqual(await self.request("rollback_preview", task=task, run=run), {"ok": True, "files": expected})
        self.assertEqual(target.read_bytes(), b"after")
        self.assertEqual(await self.request("rollback_apply", task=task, run=run), {"ok": True, "files": expected})
        self.assertEqual(target.read_bytes(), b"before\r\n")
        self.assertEqual(len(store.events(task, "rollback_applied")), 1)

    async def test_explicit_context_and_rejection_feedback_reach_the_running_model(self):
        payloads = []

        async def model(reader, writer):
            try:
                headers = await reader.readuntil(b"\r\n\r\n")
                length = int(next(row.split(b":", 1)[1] for row in headers.splitlines()
                                  if row.lower().startswith(b"content-length:")))
                payloads.append(json.loads(await reader.readexactly(length)))
                delta = {"content": "已根据意见继续"} if len(payloads) > 1 else {
                    "tool_calls": [{"index": 0, "id": "write", "function": {
                        "name": "write_file", "arguments": json.dumps({"path": "src/session.txt", "text": "replacement"})}}]}
                body = ("data: " + json.dumps({"choices": [{"delta": delta}]}) + "\n\ndata: [DONE]\n\n").encode()
                writer.write(b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: "
                             + str(len(body)).encode() + b"\r\n\r\n" + body)
                await writer.drain()
            finally:
                writer.close()
                await writer.wait_closed()

        store = Store(self.database)
        task = store.new_task(str(self.project), "引用和反馈")
        (self.project / "src").mkdir()
        source = self.project / "src" / "session.txt"
        source.write_text("original context", encoding="utf-8")
        store.event(task, None, "check", "最近测试失败日志")
        options = await self.request("context_search", project=str(self.project), task=task, query="sst")
        self.assertIn({"kind": "file", "name": "src/session.txt"}, options["items"])
        options = await self.request("context_search", project=str(self.project), task=task, query="")
        self.assertIn({"kind": "directory", "name": "src"}, options["items"])
        self.assertIn({"kind": "diff", "name": "Git Diff"}, options["items"])
        self.assertIn({"kind": "output", "name": "近期终端/测试输出"}, options["items"])
        image = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+j7gAAAABJRU5ErkJggg=="
        async with await asyncio.start_server(model, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            config = {"name": "fixture", "endpoint": f"http://127.0.0.1:{port}/v1", "model": "fixture"}
            self.assertTrue((await self.request("save_model", config=config))["ok"])
            attachments = [{"kind": "file", "name": "src/session.txt"},
                           {"kind": "output", "name": "近期终端/测试输出"},
                           {"kind": "text", "name": "notes.txt", "data": "dragged content"},
                           {"kind": "image", "name": "screenshot.png", "data": image}]
            submit = {"task": task, "request_id": "context-run", "prompt": "检查应用",
                      "model": "fixture", "attachments": attachments}
            self.assertEqual(await self.request("submit", **submit), {"ok": False, "error": "vision_required"})
            self.assertTrue((await self.request("save_model", config=dict(config, vision=True)))["ok"])
            reader, _ = await self.subscribe(task, 0)
            self.assertTrue((await self.request("submit", **submit))["ok"])
            async with asyncio.timeout(12):
                while line := await reader.readline():
                    if approval := json.loads(line).get("snapshot", {}).get("approval"):
                        break
            self.assertEqual(approval["preview"]["kind"], "diff")
            self.assertIn("-original context", approval["preview"]["diff"])
            self.assertIn("+replacement", approval["preview"]["diff"])
            approval_id = approval["approval_id"]
            self.assertEqual(await self.request("approve", task=task, approval_id=approval_id,
                                                allow=True, feedback="先解释方案"), {"ok": False, "error": "invalid_request"})
            self.assertTrue((await self.request("approve", task=task, approval_id=approval_id, allow=False,
                                                feedback="先解释方案"))["ok"])
            async with asyncio.timeout(10):
                while line := await reader.readline():
                    frame = json.loads(line)
                    if not frame.get("snapshot", {}).get("active", True):
                        break
        self.assertEqual(source.read_text(encoding="utf-8"), "original context")
        self.assertEqual(len(payloads), 2)
        initial = next(row["content"] for row in payloads[0]["messages"] if row["role"] == "user")
        self.assertIn("original context", initial[0]["text"])
        self.assertIn("最近测试失败日志", initial[0]["text"])
        self.assertIn("dragged content", initial[0]["text"])
        self.assertEqual(initial[1], {"type": "image_url", "image_url": {"url": image}})
        self.assertIn("先解释方案", payloads[1]["messages"][-1]["content"])
        self.assertEqual(store.messages(task)[0]["content"], "检查应用")
        self.assertEqual(store.messages(task)[-1]["content"], "已根据意见继续")

    async def request(self, op, *, authenticated=True, **fields):
        reader, writer = await asyncio.open_connection(self.host, self.port)
        try:
            if authenticated:
                writer.write(json.dumps({"op": "auth", "token": self.token}).encode() + b"\n")
                await writer.drain()
                self.assertEqual(json.loads(await reader.readline()), {"ok": True})
            writer.write(json.dumps({"op": op, **fields}).encode() + b"\n")
            await writer.drain()
            return json.loads(await asyncio.wait_for(reader.readline(), 10))
        finally:
            writer.close()
            await writer.wait_closed()

    async def test_workspace_uses_shared_navigation_settings(self):
        self.assertEqual(await self.request("workspace", authenticated=False), {"ok": False, "error": "unauthorized"})
        self.assertEqual((await self.request("workspace"))["projects"], [])
        self.assertFalse((await self.request("workspace"))["has_usable_model"])
        self.assertFalse((await self.request("add_project", path=str(self.workspace / "missing")))["ok"])
        self.assertEqual(await self.request("add_project", path=str(self.project)),
                         {"ok": True, "project": str(self.project)})
        created = await self.request("new_task", project=str(self.project), title="  旧名称  ")
        task = created["task"]
        self.assertEqual(task["title"], "旧名称")
        renamed = await self.request("rename_task", task=task["id"], title="新名称")
        self.assertEqual(renamed["task"], dict(task, title="新名称"))
        self.assertEqual(await self.request("select_workspace", project=str(self.project), task=None), {"ok": True})
        current = await self.request("workspace")
        self.assertEqual(current["tasks"], [renamed["task"]])
        self.assertEqual(current["projects"], [str(self.project)])
        self.assertEqual(current["current_project"], str(self.project))
        self.assertEqual(current["selected_conversations"], {str(self.project): None})
        self.assertEqual(Store(self.database).settings("ui")["projects"], [str(self.project)])
        self.assertEqual((await self.request("list_tasks"))["tasks"], [renamed["task"]])

    async def test_rejected_selection_keeps_project_and_conversation_together(self):
        project = str(self.project)
        await self.request("add_project", path=project)
        original = (await self.request("new_task", project=project, title="当前"))["task"]
        added = await self.request("create_project", path=str(self.workspace), name="另一个项目", select=False)
        self.assertTrue(added["ok"])
        self.assertEqual((await self.request("workspace"))["current_project"], project)
        with closing(Store(self.database).connect()) as db, db:
            db.execute("""CREATE TRIGGER reject_selection BEFORE INSERT ON settings
                          WHEN NEW.category='selected_conversations' AND NEW.name='@free'
                          BEGIN SELECT RAISE(ABORT, 'selection rejected'); END""")
        result = await self.request("select_workspace", project="@free", task=None)
        self.assertFalse(result["ok"])
        unchanged = await self.request("workspace")
        self.assertEqual(unchanged["current_project"], project)
        self.assertEqual(unchanged["selected_conversations"], {project: original["id"]})
        with closing(Store(self.database).connect()) as db, db:
            db.execute("DROP TRIGGER reject_selection")
        self.assertTrue((await self.request("select_workspace", project="@free", task=None))["ok"])
        updated = await self.request("workspace")
        self.assertEqual(updated["current_project"], "@free")
        self.assertEqual(updated["selected_conversations"], {project: original["id"], "@free": None})

    async def test_bridge_reports_storage_failure_and_keeps_accepting_requests(self):
        config = self.workspace / ".harness"
        config.mkdir(exist_ok=True)
        (config / "workspace.json").write_text("{", encoding="utf-8")
        failure = await self.request("workspace")
        self.assertEqual(failure["code"], "invalid_local_data")
        self.assertFalse(failure["retryable"])
        self.assertIn("配置", failure["message"])
        self.assertTrue((await self.request("ping"))["ok"])

    async def test_slow_workspace_lookup_does_not_block_heartbeat(self):
        started, release = Event(), Event()

        def slow_snapshot():
            started.set()
            release.wait(2)
            return {"ok": True}

        async with httpx.AsyncClient() as client:
            bridge = DesktopSessionServer(Store(self.database), self.token, None, client)
            async with await bridge.start() as server:
                self.host, self.port = server.sockets[0].getsockname()
                with patch.object(bridge, "_workspace_snapshot", slow_snapshot):
                    slow = asyncio.create_task(self.request("workspace"))
                    try:
                        self.assertTrue(await asyncio.to_thread(started.wait, 1))
                        self.assertTrue((await asyncio.wait_for(self.request("ping"), 1))["ok"])
                        self.assertFalse(slow.done())
                    finally:
                        release.set()
                        await slow

    async def test_workspace_connection_and_task_limit_preferences(self):
        config = {"name": "test", "endpoint": "http://127.0.0.1:1/v1", "model": "fixture",
                  "tool_calling": False, "vision": True}
        self.assertTrue((await self.request("save_model", config=config))["ok"])
        workspace = await self.request("workspace")
        self.assertTrue(workspace["has_usable_model"])
        self.assertIs(workspace["models"][0]["tool_calling"], False)
        self.assertIs(workspace["models"][0]["vision"], True)

        task = Store(self.database).new_task(str(self.project), "任务提醒")
        defaults = {"cost": "1.25", "currency": "USD", "rounds": 2}
        override = {"cost": "", "currency": "CNY", "rounds": 4}
        self.assertEqual((await self.request("budget_save", budget=defaults))["budget"], defaults)
        self.assertEqual((await self.request("snapshot", task=task))["budget"], defaults)
        self.assertEqual((await self.request("budget_save", task=task, budget=override))["budget"], override)
        self.assertEqual((await self.request("budget_get", task=task))["override"], override)
        self.assertFalse((await self.request("budget_save", task=task, budget=dict(override, rounds=-1)))["ok"])
        self.assertEqual((await self.request("snapshot", task=task))["budget"], override)
        self.assertEqual((await self.request("budget_save", task=task, budget=None))["budget"], defaults)
        per_run = {"cost": "0.25", "currency": "USD", "rounds": 1}
        self.assertEqual((await self.request("budget_save", scope="run", budget=per_run))["budget"], per_run)
        snapshot = await self.request("snapshot", task=task)
        self.assertEqual(snapshot["run_budget"], per_run)
        self.assertEqual(snapshot["budget"], defaults)

    async def test_workbench_preferences_validate_and_survive_restart(self):
        defaults = (await self.request("settings_get"))["settings"]
        self.assertEqual(defaults["density"], "standard")
        self.assertEqual(defaults["compact_percent"], 80)
        changes = {"density": "compact", "code_size": 16, "window_permission": "assist",
                   "auto_title": False, "mcp_enabled": False, "cron_enabled": False}
        for key, value in changes.items():
            self.assertEqual((await self.request("settings_save", key=key, value=value))["value"], value)
        for key, value in {"code_size": True, "compact_percent": 99, "window_permission": "allow",
                           "snapshot_days": -1, "secret": "private"}.items():
            self.assertFalse((await self.request("settings_save", key=key, value=value))["ok"])
        await self.stop_bridge()
        await self.start_bridge()
        self.assertEqual((await self.request("settings_get"))["settings"], defaults | changes)
        info = await self.request("runtime_info")
        self.assertEqual(info["database"], str(self.database))
        self.assertEqual(info["config"], str(self.workspace / ".harness"))
        self.assertNotIn(str(self.workspace), json.dumps(info["diagnostic"]))
        self.assertFalse((await self.request("open_storage", kind="arbitrary"))["ok"])
        task = Store(self.database).new_task(str(self.project), "诊断样本")
        Store(self.database).event(task, None, "hook_error", {"detail": "private"})
        report = (await self.request("runtime_info"))["diagnostic"]
        self.assertEqual(report["recent_events"][0]["kind"], "hook_error")
        self.assertNotIn("private", json.dumps(report))

    async def test_snapshot_cleanup_previews_and_expires_only_old_checkpoints(self):
        store = Store(self.database)
        task = store.new_task(str(self.project), "Checkpoint retention")
        folder = self.database.with_name(self.database.name + ".checkpoints")
        folder.mkdir()
        old, latest = (store.start(task, {}) for _ in range(2))
        for run in (old, latest):
            store.save("round_checkpoints", str(run), {"project": str(self.project), "files": {}})
            (folder / f"{run}.zip").touch()
        old_file = folder / f"{old}.zip"
        timestamp = time() - 8 * 86400
        os.utime(old_file, (timestamp, timestamp))
        self.assertEqual((await self.request("snapshot_cleanup"))["count"], 0)
        await self.request("settings_save", key="snapshot_days", value=7)
        self.assertEqual((await self.request("snapshot_cleanup"))["count"], 1)
        self.assertTrue(old_file.is_file())
        self.assertEqual((await self.request("snapshot_cleanup", confirm=True))["count"], 1)
        self.assertFalse(old_file.exists())
        self.assertIsNone(store.round_checkpoint(old))
        self.assertIsNotNone(store.round_checkpoint(latest))
        self.assertTrue((folder / f"{latest}.zip").is_file())
        self.assertEqual(store.events(task, "round_checkpoint_expired")[0]["data"], {"run": old})

    async def test_project_file_tree_combines_git_status_and_read_only_preview(self):
        def git(*args):
            subprocess.run(["git", "-C", str(self.project), *args], check=True, capture_output=True)

        git("init")
        (self.project / "src").mkdir()
        edited = self.project / "src" / "main.py"
        deleted = self.project / "old.txt"
        edited.write_text("keep\noriginal\n", encoding="utf-8")
        deleted.write_text("deleted\n", encoding="utf-8")
        git("add", ".")
        git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-m", "baseline")
        edited.write_text("keep\nchanged\n", encoding="utf-8")
        deleted.unlink()
        (self.project / "staged.txt").write_text("added\n", encoding="utf-8")
        git("add", "staged.txt")
        (self.project / "untracked.txt").write_text("new\n", encoding="utf-8")
        await self.request("add_project", path=str(self.project))
        project = str(self.project)
        tree = await self.request("project_files", project=project)
        self.assertEqual({row["path"]: row["status"] for row in tree["files"]},
                         {"src/main.py": "M", "old.txt": "D", "staged.txt": "A", "untracked.txt": "U"})
        preview = await self.request("project_file", project=project, path="src/main.py")
        self.assertEqual(preview["content"], "keep\nchanged\n")
        self.assertEqual(preview["changed"], [[2, 2]])
        self.assertIn("-original", preview["diff"])
        removed = await self.request("project_file", project=project, path="old.txt")
        self.assertTrue(removed["deleted"])
        self.assertEqual(removed["content"], "deleted\n")
        self.assertFalse((await self.request("project_file", project=project, path="../outside.txt"))["ok"])
        self.assertFalse((await self.request("project_files", project=str(self.workspace)))["ok"])

    async def test_free_chat_office_receipts_preview_only_in_their_own_workspace(self):
        task = (await self.request("new_task", project="@free", title="材料"))["task"]["id"]
        other = (await self.request("new_task", project="@free", title="其他"))["task"]["id"]
        config = {"name": "fixture", "endpoint": "http://127.0.0.1:1/v1", "model": "fixture"}
        self.assertTrue((await self.request("save_model", config=config))["ok"])
        samples = (
            ("create_docx", {"path": "输出/汇报.docx", "title": "周报", "sections": [
                {"heading": "进展", "paragraphs": ["整理了四份记录"]}]}),
            ("create_pptx", {"path": "输出/汇报.pptx", "title": "周报", "slides": [
                {"title": "进展", "bullets": ["整理了四份记录"]}]}),
        )
        for name, args in samples:
            call = {"task": task, "request_id": name, "model": "fixture", "prompt": "制作周报",
                    "direct": {"name": name, "arguments": args}}
            self.assertTrue((await self.request("submit", **call))["ok"])
            async with asyncio.timeout(12):
                while not (approval := (await self.request("snapshot", task=task))["approval"]):
                    await asyncio.sleep(0.03)
                self.assertEqual(approval["preview"]["kind"], "office")
                self.assertIn("整理了四份记录", approval["preview"]["content"])
                self.assertFalse(approval.get("can_reuse"))
                await self.request("approve", task=task, approval_id=approval["approval_id"], allow=True)
                while (await self.request("snapshot", task=task))["active"]:
                    await asyncio.sleep(0.03)
            result = await self.request("project_file", project="@free", task=task, path=args["path"])
            self.assertTrue(result["ok"], result)
            self.assertIn("整理了四份记录", result["content"])
            self.assertEqual(result["office"]["format"], args["path"].split(".")[-1])
            for owner in (other, None):
                self.assertFalse((await self.request("project_file", project="@free",
                                                     task=owner, path=args["path"]))["ok"])
        self.assertFalse((await self.request("project_file_open", project="@free", task=task,
                                             path="../unrelated.txt", editor="default"))["ok"])

    async def test_direct_tool_uses_normal_approval_and_binds_the_receipt(self):
        await self.request("add_project", path=str(self.project))
        task = (await self.request("new_task", project=str(self.project), title="调用工具"))["task"]["id"]
        config = {"name": "test", "endpoint": "http://127.0.0.1:1/v1", "model": "fixture"}
        self.assertTrue((await self.request("save_model", config=config))["ok"])
        call = {"task": task, "model": "test", "request_id": "direct-1", "prompt": "调用 write_file",
                "direct": {"name": "write_file", "arguments": {"path": "sample.txt", "text": "内容"}}}
        self.assertTrue((await self.request("submit", **call))["ok"])
        for _ in range(100):
            snapshot = await self.request("snapshot", task=task)
            if snapshot["approval"]:
                break
            await asyncio.sleep(0.05)
        approval = snapshot["approval"]
        self.assertIsNotNone(approval)
        self.assertFalse((self.project / "sample.txt").exists())
        await self.request("approve", task=task, approval_id=approval["approval_id"], allow=False)
        self.assertTrue((await self.request("submit", **call))["duplicate"])
        modified = dict(call, direct={"name": "write_file", "arguments": {"path": "other.txt", "text": "内容"}})
        self.assertEqual((await self.request("submit", **modified))["error"], "request_conflict")
        self.assertFalse((self.project / "sample.txt").exists())

    async def test_permission_mode_applies_only_to_the_submitted_request(self):
        store = Store(self.database)
        task = store.new_task(str(self.project), "审批模式")
        config = {"name": "test", "endpoint": "http://127.0.0.1:1/v1", "model": "fixture"}
        self.assertTrue((await self.request("save_model", config=config))["ok"])
        call = {"task": task, "model": "test", "request_id": "assist", "prompt": "调用 write_file",
                "direct": {"name": "write_file", "arguments": {"path": "sample.txt", "text": "内容"}}}
        self.assertEqual(await self.request("submit", **call, permission_mode="other"),
                         {"ok": False, "error": "invalid_request"})
        self.assertEqual(await self.request("submit", **call, permission_mode="assist"),
                         {"ok": True, "duplicate": False})
        async with asyncio.timeout(5):
            while (snapshot := await self.request("snapshot", task=task))["active"]:
                self.assertIsNone(snapshot["approval"])
                await asyncio.sleep(0.01)
        self.assertEqual((self.project / "sample.txt").read_text(encoding="utf-8"), "内容")
        permission, = [row["data"] for row in store.events(task, "tool_permission")]
        self.assertEqual({field: permission[field] for field in
                          ("approval", "permission_mode", "reason", "resource", "project")},
                         {"approval": "approved_mode", "permission_mode": "assist", "reason": "permission_mode",
                          "resource": "sample.txt", "project": str(self.project)})
        self.assertEqual(await self.request("submit", **call, permission_mode="full"),
                         {"ok": False, "error": "request_conflict"})
        self.assertEqual(await self.request("submit", **call, permission_mode="assist"),
                         {"ok": True, "duplicate": True})
        self.assertTrue((await self.request("submit", **dict(call, request_id="ask")))["ok"])
        async with asyncio.timeout(5):
            while (approval := (await self.request("snapshot", task=task))["approval"]) is None:
                await asyncio.sleep(0.01)
        self.assertTrue((await self.request("approve", task=task, approval_id=approval["approval_id"],
                                            allow=False))["ok"])

    async def test_project_rule_auto_approves_only_eligible_file_writes(self):
        store = Store(self.database)
        task = store.new_task(str(self.project), "项目写入规则")
        config = {"name": "test", "endpoint": "http://127.0.0.1:1/v1", "model": "fixture"}
        self.assertTrue((await self.request("save_model", config=config))["ok"])
        self.assertTrue((await self.request("tool_setting", task=task, name="write_file", permission="assist"))["ok"])
        self.assertFalse((await self.request("tool_setting", task=task, name="run_command", permission="assist"))["ok"])
        self.assertTrue((await self.request("submit", task=task, model="test", request_id="project-rule",
                                            prompt="写入", permission_mode="ask", direct={
                                                "name": "write_file", "arguments": {"path": "sample.txt", "text": "内容"},
                                            }))["ok"])
        async with asyncio.timeout(5):
            while (snapshot := await self.request("snapshot", task=task))["active"]:
                self.assertIsNone(snapshot["approval"])
                await asyncio.sleep(0.01)
        self.assertEqual((self.project / "sample.txt").read_text(encoding="utf-8"), "内容")
        self.assertEqual(store.events(task, "tool_permission")[-1]["data"]["approval"], "approved_mode")

    async def test_model_credentials_stay_in_keyring_and_selected_model_runs(self):
        requests = []

        async def model(reader, writer):
            headers = await reader.readuntil(b"\r\n\r\n")
            length = int(next(line.split(b":")[1] for line in headers.splitlines()
                              if line.lower().startswith(b"content-length:")))
            request = json.loads(await reader.readexactly(length))
            requests.append((headers.lower(), request["model"]))
            if request.get("stream"):
                body = b'data: {"choices":[{"delta":{"content":"Desktop response"}}]}\n\ndata: [DONE]\n\n'
            else:
                body = b'{"choices":[{"message":{"content":"ok"}}]}'
            writer.write(b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: " +
                         str(len(body)).encode() + b"\r\n\r\n" + body)
            await writer.drain()
            writer.close()
            await writer.wait_closed()

        endpoint = await asyncio.start_server(model, "127.0.0.1", 0)
        async with endpoint:
            model_port = endpoint.sockets[0].getsockname()[1]
            config = {"name": "test", "endpoint": f"http://127.0.0.1:{model_port}/v1", "model": "fixture"}
            rejected = await self.request("save_model", config=dict(config, endpoint="https://test:embedded@example.org"))
            self.assertFalse(rejected["ok"])
            saved = await self.request("save_model", config=config, secret="fixture-secret")
            self.assertEqual(saved["model"]["name"], "test")
            self.assertEqual(await self.request("test_model", config=config), {"ok": True, "message": "连接成功"})
            self.assertEqual(requests[-1][1], "fixture")
            self.assertIn(b"authorization: bearer fixture-secret", requests[-1][0])
            moved = dict(config, endpoint=f"http://127.0.0.1:{model_port}/other")
            self.assertFalse((await self.request("test_model", config=moved))["ok"])
            self.assertFalse((await self.request("save_model", config=moved))["ok"])
            workspace = await self.request("workspace")
            canonical = workspace["model_aliases"]["test"]
            self.assertEqual(workspace["models"], [dict(saved["model"], name=canonical)])
            self.assertNotIn("fixture-secret", repr(workspace))
            self.assertNotIn(b"fixture-secret", self.database.read_bytes())
            await self.request("add_project", path=str(self.project))
            task = (await self.request("new_task", project=str(self.project), title="执行"))["task"]["id"]
            self.assertEqual(await self.request("submit", task=task, prompt="Hello", request_id="first", model="test"),
                             {"ok": True, "duplicate": False})
            async with asyncio.timeout(8):
                while (snapshot := await self.request("snapshot", task=task))["active"]:
                    await asyncio.sleep(0.01)
            self.assertIn({"role": "assistant", "content": "Desktop response"}, snapshot["messages"])
            self.assertEqual((await self.request("workspace"))["current_model"], canonical)
            self.assertEqual(Store(self.database).task_connection(task)["model"], "fixture")
            config["model"] = "updated-fixture"
            migrated = (await self.request("provider_list"))["providers"][0]
            migrated["models"].append({"id": config["model"]})
            self.assertTrue((await self.request("provider_save", provider=migrated))["ok"])
            self.assertEqual(await self.request("submit", task=task, prompt="Resume", request_id="next",
                                                model=f"provider:{migrated['id']}:{config['model']}"),
                             {"ok": True, "duplicate": False})
            async with asyncio.timeout(8):
                while (await self.request("snapshot", task=task))["active"]:
                    await asyncio.sleep(0.01)
            self.assertEqual(requests[-1][1], "updated-fixture")
            self.assertEqual(await self.request("test_model", config=config, clear_secret=True),
                             {"ok": True, "message": "连接成功"})
            self.assertNotIn(b"authorization:", requests[-1][0])
            await self.request("save_model", config=config, clear_secret=True)
            await self.request("test_model", config=config)
            self.assertNotIn(b"authorization:", requests[-1][0])

    async def test_stdin_close_stops_bridge_cleanly(self):
        requested = asyncio.Event()

        async def model(reader, writer):
            await reader.readuntil(b"\r\n\r\n")
            requested.set()
            await reader.read()
            writer.close()
            await writer.wait_closed()

        endpoint = await asyncio.start_server(model, "127.0.0.1", 0)
        async with endpoint:
            model_port = endpoint.sockets[0].getsockname()[1]
            config = {"name": "test", "endpoint": f"http://127.0.0.1:{model_port}/v1", "model": "fixture"}
            await self.request("save_model", config=config)
            await self.request("add_project", path=str(self.project))
            task = (await self.request("new_task", project=str(self.project), title="执行"))["task"]["id"]
            self.assertEqual(await self.request("submit", task=task, prompt="Waiting", request_id="first"),
                             {"ok": True, "duplicate": False})
            await asyncio.wait_for(requested.wait(), 5)
            await self.stop_bridge()
        self.assertEqual(self.process.returncode, 0)
        with exclusive_session_writer(self.database):
            events = Store(self.database).events(task, "transport_finished")
            self.assertEqual(events[-1]["data"], {"request_id": "first", "status": "已停止"})

    async def test_legacy_migration_keeps_history_cron_and_all_enabled_models(self):
        store = Store(self.database)
        task = store.new_task(str(self.project), "已有会话")
        old = {"name": "DeepSeek", "endpoint": "http://127.0.0.1:1/v1", "model": "deepseek-4pro",
               "max_rounds": 18, "context_tokens": 65536, "vision": True, "input_price": "2.5", "currency": "USD"}
        self.assertTrue((await self.request("save_model", config=old, secret="legacy-fixture"))["ok"])
        self.assertTrue((await self.request("set_task_model", task=task, model=old["name"]))["ok"])
        store.save("cron_connections", str(task), old["name"])
        run = store.start(task, old)
        store.event(task, run, "run_started", {"run": run, "connection": old["name"], "model": old["model"]})

        listing = await self.request("provider_list")
        self.assertNotIn("legacy", listing)
        provider, = listing["providers"]
        self.assertEqual(provider["name"], old["name"])
        self.assertEqual(provider["endpoint"], old["endpoint"])
        self.assertTrue(provider["has_secret"])
        self.assertEqual(provider["models"][0]["id"], old["model"])
        for field in ("max_rounds", "context_tokens", "vision", "input_price", "currency"):
            self.assertEqual(provider["models"][0][field], old[field])
        provider["models"].extend({"id": model} for model in ("deepseek-4.1flash", "deepseek-3.5"))
        self.assertTrue((await self.request("provider_save", provider=provider))["ok"])
        workspace = await self.request("workspace")
        canonical = f"provider:{provider['id']}:{old['model']}"
        self.assertEqual(workspace["model_aliases"], {old["name"]: canonical})
        self.assertEqual(workspace["current_model"], canonical)
        self.assertEqual(workspace["conversation_models"][str(task)], old["name"])
        self.assertEqual(store.settings("cron_connections")[str(task)], old["name"])
        self.assertEqual(store.events(task, "run_started")[0]["data"]["connection"], old["name"])
        group, = workspace["model_catalog"]
        self.assertEqual([item["model_id"] for item in group["models"]],
                         ["deepseek-4.1flash", "deepseek-4pro", "deepseek-3.5"])
        self.assertEqual(len((await self.request("provider_list"))["providers"]), 1)
        self.assertFalse((await self.request("provider_delete", id=provider["id"]))["ok"])

        persisted = (self.workspace / ".harness" / "providers.json").read_text(encoding="utf-8")
        self.assertEqual(json.loads(persisted)["legacy_connections"], workspace["model_aliases"])
        self.assertNotIn("legacy-fixture", persisted)
        self.assertNotIn("legacy-fixture", repr(workspace))

    async def test_catalog_and_cross_provider_selection_keep_run_identity(self):
        async def serve(reader, writer, provider):
            try:
                headers = await reader.readuntil(b"\r\n\r\n")
                fields = dict(line.split(b": ", 1) for line in headers.lower().split(b"\r\n") if b": " in line)
                body = json.loads(await reader.readexactly(int(fields[b"content-length"])))
                calls.append((provider, fields[b"authorization"], body["model"]))
                chunk = json.dumps({"choices": [{"delta": {"content": f"Reply from {provider}"}}]})
                data = f"data: {chunk}\n\ndata: [DONE]\n\n".encode()
                writer.write(b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: "
                             + str(len(data)).encode() + b"\r\n\r\n" + data)
                await writer.drain()
            finally:
                writer.close()
                await writer.wait_closed()

        calls = []
        store = Store(self.database)
        task = store.new_task(str(self.project), "跨供应商同名模型")
        async with (await asyncio.start_server(lambda r, w: serve(r, w, "alpha"), "127.0.0.1", 0) as alpha,
                    await asyncio.start_server(lambda r, w: serve(r, w, "beta"), "127.0.0.1", 0) as beta):
            for identifier, label, endpoint in [("alpha", "DeepSeek", alpha), ("beta", "Qwen", beta)]:
                provider = {"id": identifier, "name": label, "preset": "custom",
                            "endpoint": f"http://127.0.0.1:{endpoint.sockets[0].getsockname()[1]}/v1",
                            "protocol": "openai", "network_mode": "direct", "models": [{
                                "id": "shared:chat", "context_tokens": 131072, "tool_calling": True,
                                "input_price": "0.25", "currency": "USD",
                            }]}
                if identifier == "alpha":
                    provider["models"].extend({"id": model_id} for model_id in (
                        "deepseek-4pro", "deepseek-3.5", "deepseek-4.1flash",
                        "deepseek-2", "deepseek-10", "deepseek-v3", "deepseek-v3.5"))
                self.assertTrue((await self.request("provider_save", provider=provider, secret=f"test-{identifier}"))["ok"])
            config = self.workspace / ".harness" / "providers.json"
            state = json.loads(config.read_text(encoding="utf-8"))
            state["providers"]["no_key"] = dict(provider, id="no_key", name="Missing credentials")
            config.write_text(json.dumps(state), encoding="utf-8")
            catalog = (await self.request("workspace"))["model_catalog"]
            self.assertEqual([(group["provider_id"], group["provider_name"]) for group in catalog],
                             [("alpha", "DeepSeek"), ("beta", "Qwen")])
            self.assertEqual([model["model_id"] for model in catalog[0]["models"]], [
                "deepseek-10", "deepseek-4.1flash", "deepseek-4pro", "deepseek-3.5",
                "deepseek-v3.5", "deepseek-v3", "deepseek-2", "shared:chat",
            ])
            self.assertEqual((await self.request("workspace"))["current_model"], "provider:alpha:shared:chat")
            first, second = catalog[0]["models"][-1], catalog[1]["models"][0]
            self.assertEqual(first, {"provider_id": "alpha", "provider_name": "DeepSeek",
                                     "model_id": "shared:chat", "display_name": "shared:chat",
                                     "connection": "provider:alpha:shared:chat", "is_default": True,
                                     "capabilities": {"tool_use": True, "vision": None, "reasoning": None},
                                     "context_tokens": 131072,
                                     "pricing": {"input_price": "0.25", "output_price": "", "currency": "USD", "units": 1000000}})
            self.assertFalse(second["is_default"])
            turns = [("alpha", "shared:chat"), ("beta", "shared:chat"), ("alpha", "deepseek-4.1flash")]
            for index, (identifier, model_id) in enumerate(turns):
                selection = f"provider:{identifier}:{model_id}"
                self.assertTrue((await self.request("set_task_model", task=task, model=selection))["ok"])
                workspace = await self.request("workspace")
                self.assertEqual(workspace["conversation_models"][str(task)], selection)
                self.assertTrue((await self.request("submit", task=task, model=selection,
                                                     prompt=f"turn {index}", request_id=f"switch-{index}"))["ok"])
                async with asyncio.timeout(8):
                    while (snapshot := await self.request("snapshot", task=task))["active"]:
                        await asyncio.sleep(0.01)
                self.assertIn({"role": "assistant", "content": f"Reply from {identifier}"}, snapshot["messages"])
            self.assertEqual(calls, [(item, f"bearer test-{item}".encode(), model_id) for item, model_id in turns])
            events = store.events(task, "run_started")
            self.assertEqual([(row["data"]["connection"], row["data"]["model"]) for row in events],
                             [(f"provider:{item}:{model_id}", model_id) for item, model_id in turns])
            self.assertNotIn("test-alpha", repr(catalog))

    async def test_provider_settings_apply_to_next_run_and_keep_key_out_of_workspace(self):
        started = asyncio.Event()
        release = asyncio.Event()
        requests = []

        async def model(reader, writer):
            headers = await reader.readuntil(b"\r\n\r\n")
            length = int(next(line.split(b":")[1] for line in headers.splitlines()
                              if line.lower().startswith(b"content-length:")))
            requests.append((headers.lower(), json.loads(await reader.readexactly(length))["model"]))
            started.set()
            await release.wait()
            body = (b'data: {"choices":[{"delta":{"content":"Provider replied"}}]}\n\n'
                    b'data: {"usage":{"prompt_tokens":60,"completion_tokens":5,"prompt_cache_hit_tokens":24}}\n\n'
                    b'data: [DONE]\n\n')
            writer.write(b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: "
                         + str(len(body)).encode() + b"\r\n\r\n" + body)
            await writer.drain()
            writer.close()
            await writer.wait_closed()

        async with await asyncio.start_server(model, "127.0.0.1", 0) as endpoint:
            port = endpoint.sockets[0].getsockname()[1]
            tasks = Store(self.database)
            task = tasks.new_task(str(self.project), "供应商切换")
            provider = {"id": "fixture", "name": "Fixture", "preset": "custom",
                        "endpoint": f"http://127.0.0.1:{port}/v1", "protocol": "openai",
                        "network_mode": "direct", "proxy_url": "", "models": [{"id": "old"}, {"id": "new"}]}
            save = await self.request("provider_save", provider=provider, secret="provider-fixture-key")
            self.assertFalse(save["active_sessions"])
            self.assertEqual((await self.request("workspace"))["current_model"], "provider:fixture:old")
            submitted = await self.request("submit", task=task, prompt="first", request_id="provider-one")
            self.assertTrue(submitted["ok"])
            async with asyncio.timeout(6):
                await started.wait()
            provider["models"].reverse()
            save = await self.request("provider_save", provider=provider)
            self.assertTrue(save["active_sessions"])
            release.set()
            async with asyncio.timeout(6):
                while (await self.request("snapshot", task=task))["active"]:
                    await asyncio.sleep(0.01)
            self.assertEqual((await self.request("workspace"))["current_model"], "provider:fixture:new")
            self.assertTrue((await self.request("set_task_model", task=task, model="provider:fixture:new"))["ok"])
            self.assertEqual((await self.request("workspace"))["conversation_models"], {str(task): "provider:fixture:new"})
            await self.request("submit", task=task, prompt="second", request_id="provider-two")
            async with asyncio.timeout(6):
                while (snapshot := await self.request("snapshot", task=task))["active"]:
                    await asyncio.sleep(0.01)
            self.assertIn({"role": "assistant", "content": "Provider replied"}, snapshot["messages"])
            self.assertEqual([name for _, name in requests], ["old", "new"])
            metrics = tasks.events(task, "context_window")
            self.assertEqual([row["data"]["estimated"] for row in metrics], [True, False, True, False])
            self.assertEqual(metrics[-1]["data"]["cached_tokens"], 24)
            self.assertTrue(all(b"authorization: bearer provider-fixture-key" in headers for headers, _ in requests))
            self.assertNotIn("provider-fixture-key", repr(await self.request("provider_list")))
            self.assertNotIn(b"provider-fixture-key", self.database.read_bytes())
