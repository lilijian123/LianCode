import asyncio
import json
import tempfile
import unittest
from pathlib import Path

import httpx

from liancode.agent.desktop_bridge import DesktopSessionServer
from liancode.agent.desktop_notifications import approval_summary, completion_title
from liancode.storage import Store


class DesktopNoticeTests(unittest.IsolatedAsyncioTestCase):
    def test_threshold_and_private_approval_summary(self):
        self.assertIsNone(completion_title("已完成", 29.999))
        self.assertEqual(completion_title("已完成", 30), "任务已完成")
        self.assertEqual(completion_title("失败", 0), "任务执行中断")
        self.assertEqual(completion_title("已中断", 0), "任务执行中断")
        self.assertIsNone(completion_title("已停止", 300))
        self.assertEqual(approval_summary({"preview": {"kind": "command", "command": "git push --token secret"}}),
                         "运行命令 · git")
        self.assertEqual(approval_summary({"preview": {"kind": "diff", "target": r"C:\private\notes.md"}}),
                         "修改文件 · notes.md")

    async def test_feed_resumes_ignores_resolved_approvals_and_respects_toggle(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(Path(directory) / "fixture.db")
            task = store.new_task(directory, "会话")
            store.event(task, None, "desktop_notification", {"title": "old"})
            async with httpx.AsyncClient() as client:
                bridge = DesktopSessionServer(store, "token", None, client)
                async with await bridge.start() as server:
                    host, port = server.sockets[0].getsockname()[:2]

                    async def read(after):
                        reader, writer = await asyncio.open_connection(host, port)
                        try:
                            for request in ({"op": "auth", "token": "token"},
                                            {"op": "subscribe", "notifications": True, "last_seq": after}):
                                writer.write(json.dumps(request).encode() + b"\n")
                            await writer.drain()
                            self.assertTrue(json.loads(await reader.readline())["ok"])
                            return json.loads(await asyncio.wait_for(reader.readline(), 2))
                        finally:
                            writer.close()
                            await writer.wait_closed()

                    cursor = (await read(None))["cursor"]
                    approval = {"approval_id": "a", "description": "confidential"}
                    pending = asyncio.get_running_loop().create_future()
                    bridge._approvals[task] = (approval, pending)
                    store.event(task, None, "transport_approval_requested", approval)
                    notice = await read(cursor)
                    self.assertEqual([row["title"] for row in notice["notices"]], ["LianCode 需要你的批准"])
                    self.assertNotIn("confidential", repr(notice))
                    pending.set_result(True)
                    self.assertEqual((await read(cursor))["notices"], [])
                    bridge._finished_notice(task, "已完成", 30)
                    frame = await read(notice["cursor"])
                    self.assertEqual(frame["notices"][-1]["body"], "会话")
                    self.assertEqual((await read(frame["cursor"]))["notices"], [])
                    store.save("workbench", "desktop_notifications", False)
                    bridge._finished_notice(task, "失败", 1)
                    disabled = await read(frame["cursor"])
                    self.assertGreater(disabled["cursor"], frame["cursor"])
                    self.assertEqual(disabled["notices"], [])
                    await bridge.close()
