import asyncio
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from liancode.agent import Agent, ModelConnection
from liancode.collaboration import Teams, Worktrees
from liancode.collaboration.active import ActiveWork
from liancode.orchestration import Planning
from liancode.storage import Store


def stream_reply(delta):
    return httpx.Response(200, text="data: " + json.dumps({"choices": [{"delta": delta}]}) + "\n\ndata: [DONE]\n\n")


def calls(*tools):
    return stream_reply({"tool_calls": [
        {"index": index, "id": f"{name}-{index}", "function": {
            "name": name, "arguments": json.dumps(arguments),
        }} for index, (name, arguments) in enumerate(tools)
    ]})


class HarnessCoordinatorTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        self.project = root / "project"
        self.project.mkdir()
        (self.project / "base.txt").write_text("baseline", encoding="utf-8")
        for command in (("init", "-q"), ("add", "."),
                        ("-c", "user.email=fixture@example.test", "-c", "user.name=Fixture", "commit", "-qm", "base")):
            subprocess.run(["git", *command], cwd=self.project, check=True, capture_output=True)
        self.store = Store(root / "db")
        self.session = self.store.new_task(str(self.project), "协调测试")
        self.plan = Planning(self.store, self.project, self.session)
        self.team = Teams(self.store, self.session, self.plan)
        self.worktrees = Worktrees(self.store, self.session, self.project, self.plan)
        self.events = []
        self.approvals = []

    async def approve(self, description):
        self.approvals.append(description)
        return True

    async def run_agent(self, respond, **options):
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            return await Agent(self.store, client).run(
                self.session, self.project, ModelConnection("fixture", "https://test.invalid/v1", "fake"), "", "执行就绪任务",
                lambda kind, data: self.events.append((kind, data)), coordinator=True,
                approve=options.pop("approve", self.approve), **options,
            )

    async def test_stopping_one_worktree_keeps_changes_and_other_worker_running(self):
        jobs = ActiveWork(self.store)
        for name in ("alpha", "beta"):
            self.plan.create(name)
            self.team.spawn(name, "Developer", require_plan=False)
        waiting = {name: asyncio.Event() for name in ("alpha", "beta")}
        release = asyncio.Event()

        async def respond(request):
            messages = json.loads(request.content)["messages"]
            identity = messages[0]["content"]
            if not identity.startswith("队友 "):
                return stream_reply({"content": "主对话仍在运行"})
            name = identity.removeprefix("队友 ").partition("。")[0]
            # The first request writes in the worker's own tree, then the worker waits.
            if not any(row["role"] == "tool" for row in messages):
                return calls(("write_file", {"path": "worker.txt", "text": name}))
            if "team_finish" not in str(messages[-2:]):
                waiting[name].set()
                await release.wait()
                return calls(("team_finish", {"success": True, "detail": "已核对结果"}))
            return stream_reply({"content": "完成"})

        run = asyncio.create_task(self.run_agent(respond, active_work=jobs))
        try:
            async with asyncio.timeout(15):
                await asyncio.gather(*(flag.wait() for flag in waiting.values()))
                active = {row["label"]: row for row in jobs.snapshot(self.session)}
                self.assertEqual({row["kind"] for row in active.values()}, {"worktree"})
                self.assertTrue(jobs.stop(self.session, active["alpha"]["id"]))
                while any(row["label"] == "alpha" for row in jobs.snapshot(self.session)):
                    await asyncio.sleep(.01)
                self.assertEqual([row["label"] for row in jobs.snapshot(self.session)], ["beta"])
                self.assertFalse(run.done())
                release.set()
                self.assertEqual(await run, "已完成")
        finally:
            if not run.done():
                run.cancel()
                await asyncio.gather(run, return_exceptions=True)
        results = {member["name"]: member["history"][-1] for member in self.team.list()}
        self.assertEqual(results["alpha"]["status"], "blocked")
        self.assertEqual(results["beta"]["status"], "review")
        for name, outcome in results.items():
            self.assertEqual((self.worktrees.path_for(outcome["task"]) / "worker.txt").read_text(), name)

    async def test_resume_and_run_two_ready_workers_independently_until_review(self):
        first = self.plan.create("one", acceptance_criteria=["独立修改"])["id"]
        second = self.plan.create("two", acceptance_criteria=["独立修改"])["id"]
        dependent = self.plan.create("dependent")["id"]
        self.plan.update(dependent, [first, second])
        self.team.spawn("one", "Developer", require_plan=False)
        self.team.spawn("two", "Developer", require_plan=False)
        self.team.clock = lambda: 0
        old = self.team.claim_ready("one")
        prior = await self.worktrees.create(old["task_id"], self.approve, owner="one", lease_version=old["lease_version"])
        await self.team.start_claimed("one", old["task_id"], old["lease_version"], self.worktrees)
        self.store.save_harness_checkpoint(old["task_id"], self.project, planning=self.plan,
                                           worktree=prior, lease=dict(old, owner="one"))
        arrivals = set()
        ready = asyncio.Event()
        checked = []

        async def respond(request):
            data = json.loads(request.content)
            if not data["messages"][0]["content"].startswith("队友 "):
                return stream_reply({"content": "查看结果"})
            messages = data["messages"]
            task = json.loads(messages[1]["content"])["assignment"]
            key = task["id"]
            if messages[-1]["role"] == "tool":
                checked.append(messages[-2]["content"])
                return stream_reply({"content": "完成"})
            self.assertIn(key, (first, second))
            self.assertEqual(self.plan.get(key)["status"], "in_progress")
            self.assertEqual(task["acceptance_criteria"], ["独立修改"])
            arrivals.add(key)
            if len(arrivals) == 2:
                ready.set()
            await asyncio.wait_for(ready.wait(), 5)
            return calls(("write_file", {"path": "worker.txt", "text": key}),
                         ("team_finish", {"success": True, "detail": "已核对工作结果"}))

        result = await self.run_agent(respond, cooperating_writer=True,
                                      execution_has_ended=lambda lease: lease["task_id"] == old["task_id"])
        self.assertEqual(result, "已完成")
        self.assertEqual(arrivals, {first, second})
        self.assertTrue(all("已写入" in text for text in checked))
        self.assertEqual(len(checked), 2)
        permissions = [data for kind, data in self.events if kind == "tool_permission" and data["name"] == "write_file"]
        self.assertEqual({data["actor"] for data in permissions}, {"team/one", "team/two"})
        self.assertFalse((self.project / "worker.txt").exists())
        self.assertEqual(self.plan.ready(), [])
        for key in (first, second):
            self.assertEqual(self.plan.get(key)["status"], "review")
            self.assertEqual((self.worktrees.path_for(key) / "worker.txt").read_text(), key)
            self.assertEqual(self.store.harness_checkpoint(key)["lease"]["executor"], "local_session_writer")
        rebound = self.worktrees.binding_for(old["task_id"])
        self.assertEqual(rebound["path"], prior["path"])
        self.assertGreater(rebound["lease_version"], prior["lease_version"])
        self.assertNotEqual(self.worktrees.path_for(first), self.worktrees.path_for(second))

        for key in (first, second):
            await self.run_agent(respond, direct=("team_review_respond", {"task_id": key, "accept": True}))
            self.assertEqual(self.worktrees.binding_for(key)["disposition"]["action"], "keep")
        self.assertEqual([task["id"] for task in self.plan.ready()], [dependent])

    async def test_expired_lease_without_host_proof_blocks_before_poll(self):
        task = self.plan.create("interrupted")["id"]
        self.team.spawn("worker", "Developer", require_plan=False)
        self.team.clock = lambda: 0
        self.team.claim_ready("worker")

        def reply(request):
            self.assertEqual(self.plan.get(task)["status"], "blocked")
            return stream_reply({"content": "已发现阻塞"})

        self.assertEqual(await self.run_agent(reply), "已完成")
        self.assertEqual(self.plan.get(task)["recovery_blocked_reason"], "execution_not_ended")

    async def test_unexpired_preexisting_claim_does_not_start_another_executor(self):
        task = self.plan.create("previous claim")["id"]
        self.team.spawn("worker", "Developer", require_plan=False)
        claim = self.team.claim_ready("worker")

        def reply(request):
            messages = json.loads(request.content)["messages"]
            self.assertFalse(messages[0]["content"].startswith("队友 "))
            return stream_reply({"content": "等待已有租约"})

        self.assertEqual(await self.run_agent(reply), "已完成")
        self.assertEqual(self.plan.get(task)["status"], "claimed")
        self.assertIsNone(self.worktrees.binding_for(task))
        self.assertEqual(self.team.list()[0]["version"], claim["lease_version"])

    async def test_write_approval_cannot_revive_expired_lease(self):
        task = self.plan.create("expire during approval")["id"]
        self.team.spawn("worker", "Developer", require_plan=False)
        denied = []

        async def approve(description):
            if "worker.txt" in description:
                with self.team.records.change() as data:
                    data["claims"][task]["expires_at"] = 0
            return True

        def reply(request):
            messages = json.loads(request.content)["messages"]
            if not messages[0]["content"].startswith("队友 "):
                return stream_reply({"content": "查看"})
            if messages[-1]["role"] == "tool":
                denied.append(messages[-1]["content"])
                return stream_reply({"content": "无法写入"})
            return calls(("write_file", {"path": "worker.txt", "text": "stale"}))

        self.assertEqual(await self.run_agent(reply, approve=approve), "已完成")
        self.assertIn("写入租约", denied[0])
        self.assertFalse((self.worktrees.path_for(task) / "worker.txt").exists())
        self.assertEqual(self.plan.get(task)["status"], "blocked")

    async def test_heartbeat_renews_while_worker_model_is_waiting(self):
        task = self.plan.create("heartbeat")["id"]
        self.team.spawn("worker", "Developer", require_plan=False)
        original = Teams.heartbeat
        renewed = asyncio.Event()
        waiting = asyncio.Event()

        def heartbeat(team, name, task_id, version):
            ok = original(team, name, task_id, version)
            if ok and waiting.is_set():
                renewed.set()
            return ok

        async def reply(request):
            messages = json.loads(request.content)["messages"]
            if not messages[0]["content"].startswith("队友 ") or messages[-1]["role"] == "tool":
                return stream_reply({"content": "完成"})
            waiting.set()
            await asyncio.wait_for(renewed.wait(), 2)
            return calls(("team_finish", {"success": True, "detail": "可验收"}))

        with patch("liancode.agent.capabilities.HEARTBEAT_SECONDS", 0.05), patch.object(Teams, "heartbeat", heartbeat):
            self.assertEqual(await self.run_agent(reply), "已完成")
        self.assertTrue(renewed.is_set())
        self.assertEqual(self.plan.get(task)["status"], "review")
        self.assertNotIn("executor", self.store.harness_checkpoint(task)["lease"])

    async def test_approved_plan_resumes_same_claim_before_creating_worktree(self):
        task = self.plan.create("requires an approved plan")["id"]
        self.team.spawn("worker", "Developer")
        versions = []

        def reply(request):
            messages = json.loads(request.content)["messages"]
            if messages[-1]["content"].startswith("为该任务提交"):
                self.assertIsNone(self.worktrees.binding_for(task))
                versions.append(self.team.list()[0]["version"])
                return stream_reply({"content": "检出后核对基线"})
            if messages[0]["content"].startswith("队友 "):
                if messages[-1]["role"] == "tool":
                    return stream_reply({"content": "完成"})
                versions.append(self.worktrees.binding_for(task)["lease_version"])
                return calls(("team_finish", {"success": True, "detail": "已核对基线"}))
            if pending := self.team.pending_requests():
                self.assertIsNone(self.worktrees.binding_for(task))
                return calls(("team_plan_respond", {"key": pending[0]["id"], "accept": True}))
            return stream_reply({"content": "查看计划"})

        self.assertEqual(await self.run_agent(reply), "已完成")
        self.assertEqual(len(versions), 2)
        self.assertEqual(versions[0], versions[1])
        self.assertEqual(self.plan.get(task)["status"], "review")
