import asyncio
import json
import os
import sys
import tempfile
import unittest
from dataclasses import asdict
from pathlib import Path

from liancode.agent import ModelConnection
from liancode.storage import Store

try:
    from liancode.agent.transport import LocalSessionServer
except ModuleNotFoundError as error:
    if error.name != "liancode.agent.transport":
        raise
    LocalSessionServer = None


class LocalSessionServerTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.assertIsNotNone(LocalSessionServer, "local session protocol is not implemented")
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "app.db"
        self.store = Store(self.path)
        self.task = self.store.new_task(directory.name, "本地会话")

    async def start(self, dispatch):
        server = await LocalSessionServer(Store(self.path), "session-token", dispatch).start()
        self.addAsyncCleanup(server.wait_closed)
        self.addCleanup(server.close)
        host, port = server.sockets[0].getsockname()
        self.assertEqual(host, "127.0.0.1")
        return port

    async def connect(self, port, *, authenticate=True):
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        self.addAsyncCleanup(writer.wait_closed)
        self.addCleanup(writer.close)
        if authenticate:
            self.assertEqual(await self.request((reader, writer), "auth", token="session-token"), {"ok": True})
        return reader, writer

    async def request(self, connection, op, **fields):
        reader, writer = connection
        writer.write(json.dumps(dict(fields, op=op)).encode() + b"\n")
        await writer.drain()
        return json.loads(await asyncio.wait_for(reader.readline(), 2))

    async def test_subscription_sends_stream_deltas_and_only_appends_new_messages(self):
        release = asyncio.Event()

        async def dispatch(task, prompt, emit, approve):
            await release.wait()
            emit("text", "新片段")
            await approve("确认")
            self.store.add_message(task, {"role": "assistant", "content": "完成"})
            return "已完成"

        old = self.store.add_message(self.task, {"role": "user", "content": "历史" * 2000})
        port = await self.start(dispatch)
        control = await self.connect(port)
        await self.request(control, "submit", task=self.task, request_id="first", prompt="开始")
        stream = await self.connect(port)
        initial = await self.request(stream, "subscribe", task=self.task)
        self.assertEqual(initial["snapshot"]["message_ids"], [old])
        release.set()
        approval = json.loads(await asyncio.wait_for(stream[0].readline(), 2))
        self.assertEqual(approval.get("messages_after"), old)
        self.assertEqual(approval["snapshot"]["messages"], [])
        self.assertEqual(approval["events"][0]["data"], "新片段")
        await self.request(control, "approve", task=self.task, allow=True,
                           approval_id=approval["snapshot"]["approval"]["approval_id"])
        appended = []
        while True:
            update = json.loads(await asyncio.wait_for(stream[0].readline(), 2))
            appended.extend(update["snapshot"]["messages"])
            if not update["snapshot"]["active"]:
                break
        self.assertEqual(appended, [{"role": "assistant", "content": "完成"}])
        reconnect = await self.connect(port)
        full = await self.request(reconnect, "subscribe", task=self.task, last_seq=update["snapshot"]["event_seq"])
        self.assertEqual(len(full["snapshot"]["messages"]), 2)
        self.assertEqual(full["events"], [])

    async def test_live_text_does_not_resend_a_snapshot(self):
        start, finish = asyncio.Event(), asyncio.Event()

        async def dispatch(task, prompt, emit, approve):
            await start.wait()
            emit("text", "好")
            await finish.wait()
            return "已完成"

        self.store.add_message(self.task, {"role": "user", "content": "长历史" * 2000})
        port = await self.start(dispatch)
        control = await self.connect(port)
        await self.request(control, "submit", task=self.task, request_id="delta", prompt="继续")
        stream = await self.connect(port)
        first = await self.request(stream, "subscribe", task=self.task)
        start.set()
        delta = json.loads(await asyncio.wait_for(stream[0].readline(), 2))
        finish.set()
        self.assertNotIn("snapshot", delta.keys())
        self.assertEqual(delta["from_seq"], first["snapshot"]["event_seq"])
        self.assertEqual(delta["event_seq"], delta["events"][0]["seq"])
        self.assertEqual(delta["events"][0]["data"], "好")

    async def test_disconnect_replays_ordered_events_without_resubmitting(self):
        started, release, finished = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def dispatch(task, prompt, emit, approve):
            self.store.event(task, None, "test_event", {"prompt": prompt})
            emit("text", "开始")
            started.set()
            await release.wait()
            emit("text", "完成")
            finished.set()
            return "已完成"

        port = await self.start(dispatch)
        first = await self.connect(port)
        submission = {"task": self.task, "prompt": "继续", "request_id": "request-1"}
        self.assertEqual(await self.request(first, "submit", **submission), {"ok": True, "duplicate": False})
        await asyncio.wait_for(started.wait(), 2)
        page = await self.request(first, "events", task=self.task)
        self.assertEqual([row["kind"] for row in page["events"]], ["transport_submitted", "test_event", "text"])
        cursor = page["events"][-1]["seq"]
        first[1].close()
        await first[1].wait_closed()
        release.set()
        await asyncio.wait_for(finished.wait(), 2)

        second = await self.connect(port)
        result = await self.request(second, "events", task=self.task, after=cursor)
        self.assertEqual([row["kind"] for row in result["events"]], ["text", "transport_finished"])
        self.assertEqual(result["events"][0]["data"], "完成")
        self.assertTrue(cursor < result["events"][0]["seq"] < result["events"][1]["seq"])
        snapshot = await self.request(second, "snapshot", task=self.task)
        self.assertFalse(snapshot["active"])
        self.assertEqual(snapshot["event_seq"], result["events"][-1]["seq"])
        self.assertEqual(await self.request(second, "submit", **submission), {"ok": True, "duplicate": True})

        restarted = await self.connect(await self.start(dispatch))
        self.assertEqual(await self.request(restarted, "submit", **submission), {"ok": True, "duplicate": True})
        self.assertEqual(await self.request(restarted, "submit", **dict(submission, prompt="不同")),
                         {"ok": False, "error": "request_conflict"})
        self.assertEqual((await self.request(restarted, "events", task=self.task, after=snapshot["event_seq"]))["events"],
                         [])

    async def test_approval_available_after_reconnect_requires_boolean_and_exact_id(self):
        waiting = asyncio.Event()

        async def dispatch(task, prompt, emit, approve):
            waiting.set()
            allow = await approve("write_file")
            emit("approval_result", allow)
            return "已完成"

        port = await self.start(dispatch)
        first = await self.connect(port)
        await self.request(first, "submit", task=self.task, prompt="写入", request_id="request-1")
        await asyncio.wait_for(waiting.wait(), 2)
        first[1].close()
        await first[1].wait_closed()
        second = await self.connect(port)
        snapshot = await self.request(second, "snapshot", task=self.task)
        self.assertTrue(snapshot["active"])
        approval = snapshot["approval"]
        self.assertEqual(approval["description"], "write_file")
        decision = {"task": self.task, "approval_id": approval["approval_id"]}
        self.assertEqual(await self.request(second, "approve", **decision, allow="true"),
                         {"ok": False, "error": "invalid_request"})
        self.assertEqual(await self.request(second, "approve", **decision, allow=True, reuse=True),
                         {"ok": False, "error": "invalid_request"})
        self.assertEqual(await self.request(second, "approve", task=self.task, approval_id="wrong", allow=True),
                         {"ok": False, "error": "approval_not_pending"})
        self.assertEqual(await self.request(second, "approve", **decision, allow=False), {"ok": True})
        self.assertEqual(await self.request(second, "approve", **decision, allow=True),
                         {"ok": False, "error": "approval_not_pending"})
        events = (await self.request(second, "events", task=self.task, after=snapshot["event_seq"]))["events"]
        self.assertEqual(events[0]["data"], {"approval_id": approval["approval_id"], "allow": False})
        self.assertIs(next(row["data"] for row in events if row["kind"] == "approval_result"), False)

    async def test_reusable_approval_requires_explicit_eligible_choice(self):
        from liancode.tools.permissions import ApprovalChoice, ReusableApprovalPrompt

        waiting = asyncio.Event()
        answers = []

        async def dispatch(task, prompt, emit, approve):
            waiting.set()
            answers.append(await approve(ReusableApprovalPrompt("write_file")))
            return "已完成"

        connection = await self.connect(await self.start(dispatch))
        await self.request(connection, "submit", task=self.task, prompt="写入", request_id="request-1")
        await asyncio.wait_for(waiting.wait(), 2)
        snapshot = await self.request(connection, "snapshot", task=self.task)
        self.assertTrue(snapshot["approval"].get("can_reuse"))
        decision = {"task": self.task, "approval_id": snapshot["approval"]["approval_id"]}
        self.assertEqual(await self.request(connection, "approve", **decision, allow=False, reuse=True),
                         {"ok": False, "error": "invalid_request"})
        self.assertEqual(await self.request(connection, "approve", **decision, allow=True, reuse=True), {"ok": True})
        page = await self.request(connection, "events", task=self.task, after=snapshot["event_seq"])
        self.assertEqual(answers, [ApprovalChoice.REUSE])
        self.assertEqual(page["events"][0]["data"],
                         {"approval_id": decision["approval_id"], "allow": True, "reuse": True})

    async def test_list_tasks_supports_switching_without_exposing_model_settings(self):
        other = self.store.new_task("other project", "另一个会话")

        async def dispatch(*args):
            self.fail("Listing tasks must not dispatch a run")

        port = await self.start(dispatch)
        unauthorized = await self.connect(port, authenticate=False)
        self.assertEqual(await self.request(unauthorized, "list_tasks"),
                         {"ok": False, "error": "unauthorized"})
        connection = await self.connect(port)
        result = await self.request(connection, "list_tasks")
        self.assertEqual(result, {"ok": True, "tasks": [
            {"id": other, "project": "other project", "title": "另一个会话"},
            {"id": self.task, "project": self.store.task_details(self.task)["project"], "title": "本地会话"},
        ]})

    async def test_stop_only_cancels_the_selected_active_task(self):
        started, stopped = asyncio.Event(), asyncio.Event()

        async def dispatch(task, prompt, emit, approve):
            started.set()
            try:
                await asyncio.Future()
            finally:
                stopped.set()

        connection = await self.connect(await self.start(dispatch))
        await self.request(connection, "submit", task=self.task, prompt="执行", request_id="request-1")
        await asyncio.wait_for(started.wait(), 2)
        self.assertEqual(await self.request(connection, "submit", task=self.task, prompt="再次执行", request_id="request-2"),
                         {"ok": False, "error": "task_busy"})
        self.assertEqual(await self.request(connection, "stop", task=self.task), {"ok": True, "stopped": True})
        await asyncio.wait_for(stopped.wait(), 2)
        self.assertEqual(await self.request(connection, "stop", task=self.task), {"ok": True, "stopped": False})
        events = (await self.request(connection, "events", task=self.task))["events"]
        self.assertEqual(events[-1]["data"], {"request_id": "request-1", "status": "已停止"})

    async def test_authentication_precedes_task_access_and_operations_are_narrow(self):
        async def dispatch(*args):
            self.fail("unauthenticated request reached dispatcher")

        port = await self.start(dispatch)
        unauthorized = await self.connect(port, authenticate=False)
        self.assertEqual(await self.request(unauthorized, "snapshot", task=self.task),
                         {"ok": False, "error": "unauthorized"})
        self.assertEqual(await asyncio.wait_for(unauthorized[0].read(), 2), b"")
        bad_token = await self.connect(port, authenticate=False)
        self.assertEqual(await self.request(bad_token, "auth", token="wrong"),
                         {"ok": False, "error": "unauthorized"})
        authorized = await self.connect(port)
        self.assertEqual(await self.request(authorized, "settings", task=self.task),
                         {"ok": False, "error": "unknown_operation"})
        self.assertEqual(await self.request(authorized, "events", task=True),
                         {"ok": False, "error": "invalid_request"})
        self.assertEqual(await self.request(authorized, "events", task=self.task + 1),
                         {"ok": False, "error": "task_not_found"})

    async def test_sidecar_help_on_legacy_windows_output_encoding(self):
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "liancode.agent.sidecar", "--help",
            env=dict(os.environ, PYTHONIOENCODING="cp1252"),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        out, err = await asyncio.wait_for(proc.communicate(), 15)
        self.assertEqual(proc.returncode, 0, err)
        self.assertIn("本机会话服务", out.decode("utf-8"))

    async def test_sidecar_command_runs_agent_on_existing_task_and_bridges_approval(self):
        async def model(reader, writer):
            headers = await reader.readuntil(b"\r\n\r\n")
            length = int(next(line.split(b":")[1] for line in headers.splitlines()
                              if line.lower().startswith(b"content-length:")))
            request = json.loads(await reader.readexactly(length))
            last = request["messages"][-1]
            if last["role"] == "user" and last["content"] == "本轮复用":
                delta = {"tool_calls": [
                    {"index": index, "id": f"reuse-{index}", "function": {
                        "name": "write_file", "arguments": json.dumps({"path": path, "text": value}),
                    }}
                    for index, (path, value) in enumerate((("reuse.txt", "first"), ("./reuse.txt", "second")))
                ]}
            elif last["role"] == "user":
                delta = {"tool_calls": [{"index": 0, "id": "fixture-call", "function": {
                    "name": "write_file", "arguments": '{"path":"blocked.txt","text":"demo"}',
                }}]}
            else:
                delta = {"content": "模型回复 " + ("已拒绝" if "用户拒绝" in last.get("content", "") else "意外放行")}
            record = {"choices": [{"delta": delta}]}
            body = ("data: " + json.dumps(record) + "\n\ndata: [DONE]\n\n").encode()
            writer.write(b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: " +
                         str(len(body)).encode() + b"\r\n\r\n" + body)
            await writer.drain()
            writer.close()
            await writer.wait_closed()

        endpoint = await asyncio.start_server(model, "127.0.0.1", 0)
        async with endpoint:
            model_port = endpoint.sockets[0].getsockname()[1]
            self.store.save("models", "fixture", asdict(ModelConnection(
                "fixture", f"http://127.0.0.1:{model_port}/v1", "test")))
            self.store.register_submission(self.task, "orphaned", "old-hash", active=False)
            process = await asyncio.create_subprocess_exec(
                sys.executable, "-m", "liancode.agent.sidecar", "--store", str(self.path),
                "--model", "fixture", stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                env=dict(os.environ, LIANCODE_SESSION_TOKEN="session-token",
                         PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring"))
            connection = None
            try:
                line = await asyncio.wait_for(process.stdout.readline(), 5)
                self.assertTrue(line, (await process.stderr.read()).decode(errors="replace") if not line else "")
                address = json.loads(line)
                self.assertEqual(address, {"host": "127.0.0.1", "port": address["port"]})
                connection = await self.connect(address["port"])
                recovery = await self.request(connection, "events", task=self.task)
                self.assertEqual(recovery["events"][-1]["kind"], "transport_finished")
                self.assertEqual(recovery["events"][-1]["data"], {"request_id": "orphaned", "status": "已中断"})
                submitted = await self.request(connection, "submit", task=self.task, request_id="prompt-1",
                                               prompt="检查本机会话")
                self.assertEqual(submitted, {"ok": True, "duplicate": False})

                async def wait_approval():
                    while True:
                        snapshot = await self.request(connection, "snapshot", task=self.task)
                        if snapshot["approval"]:
                            return snapshot["approval"]
                        if not snapshot["active"]:
                            self.fail(await self.request(connection, "events", task=self.task))
                        await asyncio.sleep(0.02)

                approval = await asyncio.wait_for(wait_approval(), 5)
                self.assertIn("blocked.txt", approval["description"])
                self.assertIs(approval["can_reuse"], True)
                self.assertEqual(await self.request(connection, "approve", task=self.task,
                                                    approval_id=approval["approval_id"], allow=False), {"ok": True})

                async def wait_finished():
                    while True:
                        result = await self.request(connection, "events", task=self.task)
                        if result["events"][-1]["kind"] == "transport_finished":
                            return result["events"]
                        await asyncio.sleep(0.02)

                events = await asyncio.wait_for(wait_finished(), 5)
                self.assertEqual(events[-1]["data"]["status"], "已拒绝")
                self.assertEqual([event["data"] for event in events if event["kind"] == "text"],
                                 ["模型回复 已拒绝"])
                self.assertEqual([event["kind"] for event in events].count("run_started"), 1)
                snapshot = await self.request(connection, "snapshot", task=self.task)
                self.assertEqual(snapshot["messages"][-1]["content"], "模型回复 已拒绝")
                self.assertFalse((self.path.parent / "blocked.txt").exists())

                submitted = await self.request(connection, "submit", task=self.task, request_id="prompt-2",
                                               prompt="本轮复用")
                self.assertEqual(submitted, {"ok": True, "duplicate": False})
                approval = await asyncio.wait_for(wait_approval(), 5)
                self.assertEqual(await self.request(connection, "approve", task=self.task,
                                                    approval_id=approval["approval_id"], allow=True, reuse=True),
                                 {"ok": True})
                events = await asyncio.wait_for(wait_finished(), 5)
                self.assertEqual(events[-1]["data"], {"request_id": "prompt-2", "status": "已完成"})
                self.assertEqual([event["data"]["approval"] for event in events if event["kind"] == "tool_permission"],
                                 ["denied", "approved_request", "reused"])
                self.assertEqual((self.path.parent / "reuse.txt").read_text(encoding="utf-8"), "second")
            finally:
                if connection:
                    connection[1].close()
                    await connection[1].wait_closed()
                if process.returncode is None:
                    process.terminate()
                await process.communicate()
