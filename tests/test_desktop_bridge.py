import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

from keyring.backend import KeyringBackend

from liancode.agent.transport import exclusive_session_writer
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
    async def asyncSetUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.workspace = Path(directory.name).resolve()
        self.project = self.workspace / "workspace"
        self.project.mkdir()
        self.database = self.workspace / "data" / "liancode.db"
        self.token = "bridge-test-token"
        self.process = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "liancode.agent.sidecar", "--desktop-bridge",
            "--store", str(self.database), "--port", "0",
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            env=dict(os.environ, LIANCODE_SESSION_TOKEN=self.token, PYTHONPATH=str(Path(__file__).parent),
                     PYTHON_KEYRING_BACKEND="test_desktop_bridge.TemporaryKeyring",
                     LIANCODE_HARNESS_HOME=str(self.workspace / ".harness")),
        )
        self.addAsyncCleanup(self.stop_bridge)
        line = await asyncio.wait_for(self.process.stdout.readline(), 10)
        self.assertTrue(line, (await self.process.stderr.read()).decode(errors="replace") if not line else "")
        address = json.loads(line)
        self.assertEqual(address["host"], "127.0.0.1")
        self.assertEqual(address.keys(), {"host", "port"})
        self.host, self.port = address["host"], address["port"]

    async def stop_bridge(self):
        self.process.stdin.close()
        try:
            await asyncio.wait_for(self.process.wait(), 5)
        except TimeoutError:
            self.process.kill()
            await self.process.wait()
            raise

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
            self.assertEqual(workspace["models"], [saved["model"]])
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
            self.assertEqual((await self.request("workspace"))["current_model"], "test")
            self.assertEqual(Store(self.database).task_connection(task)["model"], "fixture")
            config["model"] = "updated-fixture"
            await self.request("save_model", config=config)
            self.assertEqual(await self.request("submit", task=task, prompt="Resume", request_id="next"),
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
