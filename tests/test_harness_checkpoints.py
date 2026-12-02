import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from liancode.collaboration import Teams, Worktrees
from liancode.orchestration import Planning
from liancode.storage import Store


class HarnessCheckpointsTest(unittest.TestCase):
    def setUp(self):
        self.project = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.db = self.project / "app.db"
        self.store = Store(self.db)
        self.task = self.store.new_task(str(self.project), "检查点")
        self.mirror = self.project / ".harness" / "checkpoints" / f"{self.task}.json"

    def test_reopen_preserves_snapshot_and_mirror_sequence(self):
        planning = Planning(self.store, self.project, self.task)
        node = planning.create("执行任务", acceptance_criteria=["验证结果"])
        planning.claim_ready(node["id"])
        planning.start_claim(node["id"], "worker-tree")
        worktree = {"path": "worker-tree", "head": "abc123"}
        lease = {"owner": "worker", "version": 2}
        decisions = [{"id": "approval-1", "question": "确认执行"}]

        first = self.store.save_harness_checkpoint(
            self.task, self.project, planning=planning, decisions=decisions, worktree=worktree, lease=lease,
        )
        run = self.store.start(self.task, {})
        self.store.event(self.task, run, "tool_finished", {
            "id": "trace-1", "call_id": "call-1", "name": "list_files", "status": "completed",
            "output": "完整工具输出",
        })
        other = self.store.new_task(str(self.project), "其他任务")
        self.store.event(other, self.store.start(other, {}), "tool_finished", {"name": "other"})
        reopened = Store(self.db)
        second = reopened.save_harness_checkpoint(
            self.task, self.project, planning=planning, decisions=decisions, worktree=worktree, lease=lease,
        )

        self.assertEqual((first["commit_seq"], first["event_seq"]), (1, 0))
        self.assertEqual((second["commit_seq"], second["event_seq"]), (2, 1))
        self.assertEqual(second["dag"], [{
            "id": node["id"], "title": "执行任务", "dependencies": [], "acceptance_criteria": ["验证结果"],
            "assigned_worktree": "worker-tree", "status": "in_progress",
        }])
        self.assertEqual(second["decisions"], decisions)
        self.assertEqual(second["worktree"], worktree)
        self.assertEqual(second["lease"], lease)
        recent, = second["recent_tools"]
        self.assertEqual((recent["run"], recent["call_id"], recent["status"]), (run, "call-1", "completed"))
        self.assertNotIn("output", recent)
        self.assertEqual(Store(self.db).harness_checkpoint(self.task), second)
        self.assertEqual(json.loads(self.mirror.read_text(encoding="utf-8")), second)

    def test_read_uses_sqlite_with_stale_or_torn_mirror(self):
        self.store.save_checkpoint(self.task, 1, "会话摘要")
        older = self.store.save_harness_checkpoint(self.task, self.project)
        newer = self.store.save_harness_checkpoint(self.task, self.project, decisions=[{"id": "new"}])
        for body in (json.dumps(older), '{"commit_seq":'):
            with self.subTest(body=body):
                self.mirror.write_text(body, encoding="utf-8")
                reopened = Store(self.db)
                self.assertEqual(reopened.harness_checkpoint(self.task), newer)
                self.assertEqual(reopened.checkpoint(self.task), (1, "会话摘要"))

    def test_checkpoint_captures_uncertain_call_and_unstarted_calls(self):
        run = self.store.start(self.task, {})
        self.store.start_tool_batch(self.task, run, {"role": "assistant", "tool_calls": [
            {"id": key, "function": {"name": "write_file", "arguments": "{}"}}
            for key in ("recorded", "uncertain", "unstarted")
        ]})
        self.store.record_tool_result(run, {"role": "tool", "tool_call_id": "recorded", "content": "已完成"})
        expected = [{"run": run, "unknown_call_id": "uncertain", "unstarted_call_ids": ["unstarted"]}]

        self.store.save_harness_checkpoint(self.task, self.project)
        reopened = Store(self.db)
        self.assertEqual(reopened.harness_checkpoint(self.task)["unknown_batches"], expected)
        self.assertEqual(reopened.messages(self.task), [])

    def test_replace_failure_keeps_committed_snapshot(self):
        self.mirror.mkdir(parents=True)
        with self.assertRaises(OSError):
            self.store.save_harness_checkpoint(self.task, self.project, decisions=[{"id": "pending"}])

        self.assertEqual(Store(self.db).harness_checkpoint(self.task)["decisions"], [{"id": "pending"}])
        self.assertEqual(list(self.mirror.parent.iterdir()), [self.mirror])


class HarnessCheckoutRecoveryTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.project = root / "repo"
        self.project.mkdir()
        self.store = Store(root / "state" / "app.db")
        self.planning = Planning(self.store, self.project, "scope")
        self.task = self.planning.create("检查工作树")["id"]
        self.now = 0
        self.team = Teams(self.store, "scope", self.planning, clock=lambda: self.now)
        self.team.spawn("worker", "执行任务", require_plan=False)
        self.lease = dict(self.team.claim_ready("worker"), owner="worker")
        self.worktrees = Worktrees(self.store, "scope", self.project, self.planning)
        await self.worktrees._git(self.project, "init")
        (self.project / "source.txt").write_text("original", encoding="utf-8")
        await self.worktrees._git(self.project, "add", "source.txt")
        await self.worktrees._git(self.project, "-c", "user.name=Test", "-c", "user.email=test@example.com",
                                  "commit", "-m", "initial")
        self.binding = await self.worktrees.create(self.task, lambda _: asyncio.sleep(0, result=True),
                                                   owner="worker", lease_version=self.lease["lease_version"])
        self.checkout = Path(self.binding["path"])
        await self.team.start_claimed("worker", self.task, self.lease["lease_version"], self.worktrees)
        self.now = self.lease["expires_at"]

    def save_checkout(self, lease=None):
        self.store.save_harness_checkpoint(self.task, self.project, planning=self.planning,
                                           worktree=self.binding, lease=lease or self.lease)

    async def recover(self, executor_exited=True):
        from liancode.agent.recovery import recover_expired_leases

        reopened = Store(self.store.path)
        planning = Planning(reopened, self.project, "scope")
        team = Teams(reopened, "scope", planning, clock=lambda: self.now)
        worktrees = Worktrees(reopened, "scope", self.project, planning)
        proof = (lambda lease: lease == self.lease) if executor_exited else None
        result, = await recover_expired_leases(team, worktrees, execution_has_ended=proof)
        self.assertEqual(planning.get_dag_node(self.task)["status"],
                         "ready" if result["status"] == "pending" else "blocked")
        return result

    async def test_clean_checkout_recovers_to_ready(self):
        self.save_checkout()
        self.assertEqual((await self.recover())["status"], "pending")

    async def test_missing_sqlite_checkpoint_blocks_recovery(self):
        self.assertEqual((await self.recover())["recovery_blocked_reason"], "checkpoint_missing")

    async def test_wrong_checkpoint_lease_blocks_recovery(self):
        self.save_checkout(dict(self.lease, lease_version=self.lease["lease_version"] + 1))
        self.assertEqual((await self.recover())["recovery_blocked_reason"], "checkpoint_mismatch")

    async def test_executor_exit_requires_proof(self):
        self.save_checkout()
        self.assertEqual((await self.recover(executor_exited=False))["recovery_blocked_reason"], "execution_not_ended")

    async def test_dirty_checkout_stays_blocked(self):
        self.save_checkout()
        (self.checkout / "source.txt").write_text("modified", encoding="utf-8")
        self.assertEqual((await self.recover())["recovery_blocked_reason"], "worktree_unsafe")
        self.assertEqual((self.checkout / "source.txt").read_text(encoding="utf-8"), "modified")

    async def test_new_commit_after_checkpoint_stays_blocked(self):
        self.save_checkout()
        await self.worktrees._git(self.checkout, "-c", "user.name=Test", "-c", "user.email=test@example.com",
                                  "commit", "--allow-empty", "-m", "advance HEAD")
        self.assertEqual((await self.recover())["recovery_blocked_reason"], "worktree_unsafe")

    async def test_missing_linked_worktree_stays_blocked(self):
        self.save_checkout()
        await self.worktrees._git(self.project, "worktree", "remove", str(self.checkout))
        self.assertEqual((await self.recover())["recovery_blocked_reason"], "worktree_unsafe")

    async def test_uncertain_tool_after_checkpoint_stays_blocked_after_startup_cleanup(self):
        from liancode.agent.recovery import interrupt_for_recovery, recovery_activity_reason

        run = self.store.start(self.task, {})
        self.save_checkout()
        self.store.start_tool_batch(self.task, run, {"role": "assistant", "tool_calls": [
            {"id": "external", "function": {"name": "write_file", "arguments": "{}"}},
        ]})
        self.assertEqual(recovery_activity_reason(self.store, self.task, self.store.harness_checkpoint(self.task)),
                         "unknown_tool_effects")
        interrupt_for_recovery(Store(self.store.path))
        uncertain, = self.store.events(self.task, "recovery_uncertain_tool")
        self.assertEqual(uncertain["data"]["call_id"], "external")
        self.assertEqual(self.store._query("SELECT 1 FROM tool_batches"), [])
        self.assertEqual((await self.recover())["recovery_blocked_reason"], "unknown_tool_effects")

    async def test_interrupting_run_without_pending_tool_preserves_safe_checkpoint(self):
        from liancode.agent.recovery import interrupt_for_recovery

        self.store.start(self.task, {})
        self.save_checkout()
        interrupt_for_recovery(Store(self.store.path))
        self.assertEqual((await self.recover())["status"], "pending")

    async def test_legacy_startup_cleanup_leaves_evidence_of_unknown_tool(self):
        run = self.store.start(self.task, {})
        self.save_checkout()
        self.store.start_tool_batch(self.task, run, {"role": "assistant", "tool_calls": [
            {"id": "external", "function": {"name": "write_file", "arguments": "{}"}},
        ]})
        self.store.interrupt_unfinished()
        self.assertEqual((await self.recover())["recovery_blocked_reason"], "unknown_tool_effects")

    async def test_events_after_checkpoint_require_reconciliation(self):
        run = self.store.start(self.task, {})
        self.save_checkout()
        self.store.event(self.task, run, "tool_finished", {"name": "run_command", "status": "completed"})
        self.assertEqual((await self.recover())["recovery_blocked_reason"], "checkpoint_stale")
