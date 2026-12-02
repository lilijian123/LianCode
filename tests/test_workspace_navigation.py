import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from liancode.agent.desktop_bridge import DesktopSessionServer
from liancode.storage import Store


class WorkspaceNavigationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.harness = self.root / ".harness"
        self.enterContext(patch("os.environ", dict(os.environ, LIANCODE_HARNESS_HOME=str(self.harness))))
        self.store = Store(self.root / "history.sqlite")
        self.client = await self.enterAsyncContext(httpx.AsyncClient())
        self.server = self.reopen()
        self.project = self.root / "repo"
        self.project.mkdir()

    def reopen(self):
        return DesktopSessionServer(self.store, "test-token", None, self.client)

    async def request(self, op, **fields):
        return await self.server._respond({"op": op, **fields})

    async def test_project_and_free_chats_keep_history_when_moved(self):
        added = await self.request("add_project", path=str(self.project), name="应用源码")
        project = added["project"]
        sources = [{"kind": "local", "value": str(self.root)}, {"kind": "git", "value": "https://example.com/example.git"}]
        self.assertTrue((await self.request("update_project", project=project, name="发行版本", sources=sources))["ok"])
        free = (await self.request("new_task", project="@free", title="一个问题"))["task"]
        other = (await self.request("new_task", project="@free", title="第二个问题"))["task"]
        first_root = Path(self.store.task_details(free["id"])["project"])
        second_root = Path(self.store.task_details(other["id"])["project"])
        self.assertTrue(first_root.is_relative_to(self.harness))
        self.assertTrue(first_root.is_dir())
        self.assertNotEqual(first_root, second_root)
        self.store.add_message(free["id"], {"role": "user", "content": "保留这句话"})
        self.assertTrue((await self.request("move_task", task=free["id"], project=project))["ok"])
        self.server = self.reopen()
        workspace = await self.request("workspace")
        self.assertEqual(workspace["project_details"][project], {"name": "发行版本", "path": project, "sources": sources})
        self.assertIn(dict(free, project=project), workspace["tasks"])
        self.assertEqual(self.store.task_details(free["id"])["project"], project)
        self.assertEqual(self.server.workspace.context(project, free["id"]), {
            "project_sources": sources, "free_conversation": False,
        })
        self.assertEqual((await self.request("snapshot", task=free["id"]))["messages"][0]["content"], "保留这句话")
        saved = json.loads((self.harness / "workspace.json").read_text(encoding="utf-8"))
        self.assertIn(str(free["id"]), saved["conversations"][str(self.store.path)])

    async def test_delete_project_keeps_chat_and_source_directory(self):
        project = str(self.project)
        await self.request("add_project", path=project)
        task = (await self.request("new_task", project=project, title="随后保留"))["task"]["id"]
        self.assertTrue((await self.request("delete_project", project=project))["ok"])
        self.assertTrue(self.project.is_dir())
        workspace = await self.request("workspace")
        self.assertEqual(workspace["projects"], [])
        self.assertEqual(workspace["tasks"], [{"id": task, "project": "@free", "title": "随后保留"}])
        self.assertTrue((await self.request("delete_task", task=task))["ok"])
        self.assertEqual((await self.request("workspace"))["tasks"], [])
        self.assertEqual((await self.request("snapshot", task=task))["error"], "task_not_found")

    async def test_existing_sqlite_projects_are_discoverable(self):
        task = self.store.new_task(str(self.project), "旧任务")
        workspace = await self.request("workspace")
        self.assertIn(str(self.project), workspace["projects"])
        self.assertEqual(workspace["project_details"][str(self.project)]["name"], self.project.name)
        self.assertEqual(workspace["tasks"][0]["id"], task)

    async def test_alternate_database_does_not_inherit_membership_for_same_id(self):
        free = (await self.request("new_task", project="@free", title="自由会话"))["task"]
        other = Store(self.root / "secondary.sqlite")
        other_id = other.new_task(str(self.project), "项目会话")
        self.assertEqual(free["id"], other_id)
        self.server = DesktopSessionServer(other, "test-token", None, self.client)
        self.assertEqual((await self.request("workspace"))["tasks"][0]["project"], str(self.project))
