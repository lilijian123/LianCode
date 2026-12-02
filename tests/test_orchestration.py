import asyncio
import json
import shutil
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Barrier

from liancode.collaboration.teams import Teams
from liancode.collaboration.worktrees import Worktrees
from liancode.orchestration import GoalController, Planning, WorkflowRuntime, register_planning
from liancode.orchestration import planning
from liancode.storage import Store
from liancode.tools import Tools


class OrchestrationTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.database = Path(self.directory.name) / "database"
        self.store = Store(self.database)

    def test_todo_keeps_last_valid_list(self):
        planner = Planning(self.store, "project", 1)
        planner.todo_write([{"content": "选定迁移", "status": "in_progress"}])
        with self.assertRaises(ValueError):
            planner.todo_write([
                {"content": "迁移", "status": "in_progress"},
                {"content": "验证", "status": "in_progress"},
            ])
        self.assertIn("[>] 选定迁移", Planning(Store(self.database), "project", 1).todo())
        self.assertNotIn("选定迁移", Planning(self.store, "project", 2).todo())

    def test_dependency_owner_and_reopen(self):
        planner = Planning(self.store, "project", 1)
        schema = planner.create("数据库")["id"]
        tests = planner.create("测试")["id"]
        planner.update(tests, [schema])
        with self.assertRaises(ValueError):
            planner.update(schema, [tests])
        with self.assertRaises(ValueError):
            planner.claim(tests, "QA")
        planner.claim(schema, "开发")
        with self.assertRaises(ValueError):
            planner.complete(schema, "QA")
        planner = Planning(Store(self.database), "project", 2)
        self.assertEqual(planner.complete(schema, "开发")["unblocked"], [tests])
        self.assertEqual(planner.claim(tests, "QA")["owner"], "QA")

    def test_dag_status_values_are_stable(self):
        self.assertTrue(hasattr(planning, "DagStatus"))
        self.assertEqual([status.value for status in planning.DagStatus], [
            "pending", "ready", "claimed", "in_progress", "review", "done", "blocked",
        ])

    def test_ready_follows_direct_dependencies_and_ownership(self):
        planner = Planning(self.store, "project", 1)
        root, other, child, leaf, independent = [planner.create(name)["id"] for name in "ABCDE"]
        planner.update(child, [root, other, root])
        planner.update(leaf, [child])
        self.assertEqual({task["id"] for task in planner.ready()}, {root, other, independent})
        self.assertEqual(planner.get_dag_node(child)["status"], "pending")

        planner.claim(root)
        self.assertEqual({task["id"] for task in planner.ready()}, {other, independent})
        planner.release(root)
        self.assertEqual({task["id"] for task in planner.ready()}, {root, other, independent})
        planner.claim(root)
        self.assertEqual(planner.complete(root)["unblocked"], [])
        planner.claim(other)
        self.assertEqual(planner.complete(other)["unblocked"], [child])

        reopened = Planning(Store(self.database), "project", 2)
        self.assertCountEqual(reopened.ready(), [reopened.get(child), reopened.get(independent)])
        self.assertEqual(reopened.get_dag_node(child)["status"], "ready")
        self.assertEqual(reopened.get(child)["status"], "pending")
        reopened.claim(child)
        self.assertEqual(reopened.complete(child)["unblocked"], [leaf])
        self.assertEqual({task["id"] for task in reopened.ready()}, {leaf, independent})

    def test_claim_ready_requires_ready_index(self):
        planner = Planning(self.store, "project", 1)
        root = planner.create("前置")["id"]
        child = planner.create("后续")["id"]
        planner.update(child, [root])
        self.assertTrue(hasattr(planner, "claim_ready"))
        with self.assertRaises(ValueError):
            planner.claim_ready(child)
        self.assertEqual(planner.claim_ready(root, "开发")["owner"], "开发")
        self.assertEqual(planner.get_dag_node(root)["status"], "claimed")
        self.assertEqual(planner.ready(), [])
        with self.assertRaises(ValueError):
            planner.claim_ready(root, "其他")

    def test_accepted_review_unlocks_direct_dependency(self):
        planner = Planning(self.store, "project", 1)
        root, child, leaf = [planner.create(title)["id"] for title in ("前置", "后续", "末尾")]
        planner.update(child, [root])
        planner.update(leaf, [child])
        for name in ("claim_ready", "start_claim", "submit_review", "finish_review"):
            self.assertTrue(hasattr(planner, name))
        planner.claim_ready(root)
        planner.start_claim(root, "worktrees/root")
        self.assertEqual(planner.get_dag_node(root)["status"], "in_progress")
        self.assertEqual(planner.get_dag_node(root)["assigned_worktree"], "worktrees/root")
        with self.assertRaises(ValueError):
            planner.finish_review(root, accepted=True)
        with self.assertRaises(ValueError):
            planner.complete(root)
        with self.assertRaises(ValueError):
            planner.release(root)
        self.assertEqual(planner.ready(), [])
        planner.submit_review(root, "运行测试通过")
        self.assertEqual(planner.get_dag_node(root)["status"], "review")
        self.assertEqual(planner.ready(), [])

        reopened = Planning(Store(self.database), "project", 2)
        self.assertEqual(reopened.get(root)["review_evidence"], "运行测试通过")
        self.assertEqual(reopened.finish_review(root, accepted=True)["unblocked"], [child])
        self.assertEqual(reopened.get_dag_node(root)["status"], "done")
        self.assertEqual(reopened.get(root)["status"], "completed")
        self.assertEqual([task["id"] for task in reopened.ready()], [child])

    def test_review_rejects_wrong_owner_or_blank_evidence(self):
        planner = Planning(self.store, "project", 1)
        task_id = planner.create("待验收")["id"]
        self.assertTrue(hasattr(planner, "claim_ready"))
        planner.claim_ready(task_id, "开发")
        with self.assertRaises(ValueError):
            planner.start_claim(task_id, "worktrees/task", "其他")
        with self.assertRaises(ValueError):
            planner.start_claim(task_id, "  ", "开发")
        planner.start_claim(task_id, "worktrees/task", "开发")
        with self.assertRaises(ValueError):
            planner.submit_review(task_id, "测试通过", "其他")
        with self.assertRaises(ValueError):
            planner.submit_review(task_id, "  ", "开发")
        self.assertEqual(planner.get_dag_node(task_id)["status"], "in_progress")
        planner.submit_review(task_id, "测试通过", "开发")
        with self.assertRaises(ValueError):
            planner.finish_review(task_id, accepted=True, owner="其他")
        self.assertEqual(planner.get_dag_node(task_id)["status"], "review")

    def test_rejected_review_stays_blocked(self):
        planner = Planning(self.store, "project", 1)
        root = planner.create("前置")["id"]
        child = planner.create("后续")["id"]
        planner.update(child, [root])
        self.assertTrue(hasattr(planner, "claim_ready"))
        planner.claim_ready(root)
        planner.start_claim(root, "worktrees/root")
        planner.submit_review(root, "测试失败")
        self.assertEqual(planner.finish_review(root, accepted=False)["unblocked"], [])
        self.assertEqual(planner.get_dag_node(root)["status"], "blocked")
        self.assertEqual(planner.get(child)["waiting_for"], [root])
        self.assertEqual(planner.ready(), [])

    def test_ready_backfills_existing_projects(self):
        for project in ("project", "other"):
            for task_id, status, owner, dependencies in (
                ("done", "completed", "worker", []),
                ("root", "pending", None, []),
                ("unblocked", "pending", None, ["done"]),
                ("blocked", "pending", None, ["root"]),
                ("claimed", "in_progress", "worker", []),
                ("owned", "pending", "worker", []),
            ):
                self.store.save(f"project_tasks:{project}", task_id, {
                    "id": task_id, "subject": task_id, "description": "", "status": status,
                    "owner": owner, "blocked_by": dependencies,
                })

        planner = Planning(self.store, "project", 1)
        self.assertEqual({task["id"] for task in planner.ready()}, {"root", "unblocked"})
        planner.claim("root")
        self.assertEqual(planner.complete("root")["unblocked"], ["blocked"])
        self.assertEqual({task["id"] for task in planner.ready()}, {"blocked", "unblocked"})
        other = Planning(Store(self.database), "other", 1)
        self.assertEqual({task["id"] for task in other.ready()}, {"root", "unblocked"})

    def test_ready_rolls_back_with_tasks(self):
        planner = Planning(self.store, "project", 1)
        root = planner.create("前置")["id"]
        child = planner.create("后续")["id"]
        planner.update(child, [root])
        with self.assertRaisesRegex(ValueError, "形成环"):
            planner.update(root, [child])
        with self.assertRaisesRegex(ValueError, "依赖任务不存在"):
            planner.update(root, ["missing"])
        self.assertEqual(planner.get(root)["blocked_by"], [])
        self.assertEqual([task["id"] for task in planner.ready()], [root])

        planner.claim(root)
        with closing(sqlite3.connect(self.database)) as db:
            db.execute("BEGIN IMMEDIATE")
            self.assertEqual(planner.complete(root, db=db)["unblocked"], [child])
            db.rollback()
        self.assertEqual(planner.get(root)["status"], "in_progress")
        self.assertEqual(planner.ready(), [])
        self.assertEqual(planner.complete(root)["unblocked"], [child])

    async def test_dag_node_persists_acceptance_criteria_from_task_create(self):
        planner = Planning(self.store, "project", 1)
        tools = Tools(Path(self.directory.name), None, lambda *_: None)
        register_planning(tools, planner)
        result = await tools.invoke("task_create", {
            "subject": "迁移数据库", "acceptance_criteria": ["迁移后数据条数一致"],
        })
        self.assertTrue(result.startswith("{"), result)
        task_id = json.loads(result)["id"]

        reopened = Planning(Store(self.database), "project", 2)
        self.assertEqual(reopened.get_dag_node(task_id), {
            "id": task_id,
            "title": "迁移数据库",
            "dependencies": [],
            "acceptance_criteria": ["迁移后数据条数一致"],
            "assigned_worktree": None,
            "status": "ready",
        })

    def test_dag_node_reads_legacy_task_and_keeps_old_status_for_existing_callers(self):
        planner = Planning(self.store, "project", 1)
        prerequisite = planner.create("备份数据库")["id"]
        planner.claim(prerequisite)
        planner.complete(prerequisite)
        self.store.save("project_tasks:project", "old", {
            "id": "old", "subject": "迁移数据库", "description": "", "status": "completed",
            "owner": "开发", "blocked_by": [prerequisite],
        })
        reopened = Planning(Store(self.database), "project", 2)
        self.assertEqual(reopened.get("old")["status"], "completed")
        self.assertEqual(reopened.get("old")["subject"], "迁移数据库")
        self.assertEqual(reopened.get("old")["blocked_by"], [prerequisite])
        self.assertTrue(hasattr(reopened, "get_dag_node"))
        self.assertEqual(reopened.get_dag_node("old"), {
            "id": "old", "title": "迁移数据库", "dependencies": [prerequisite],
            "acceptance_criteria": [], "assigned_worktree": None, "status": "done",
        })

    def test_two_workers_claim_only_once_and_owner_can_release(self):
        planner = Planning(self.store, "project", 1)
        task_id = planner.create("安排工作")["id"]
        barrier = Barrier(2)

        def claim(owner):
            other = Planning(Store(self.database), "project", 2, owner)
            barrier.wait(timeout=5)
            try:
                return other.claim(task_id)["owner"]
            except ValueError:
                return None

        with ThreadPoolExecutor(max_workers=2) as workers:
            owners = [owner for owner in workers.map(claim, ["a", "b"]) if owner]
        self.assertEqual(len(owners), 1)
        with self.assertRaises(ValueError):
            planner.release(task_id, "outsider")
        self.assertEqual(planner.release(task_id, owners[0])["status"], "pending")

    def test_two_teammates_race_for_the_only_ready_task(self):
        planner = Planning(self.store, "project", 1)
        task_id = planner.create("前置")["id"]
        blocked = planner.create("等待前置")["id"]
        planner.update(blocked, [task_id])
        team = Teams(self.store, 1, planner)
        team.spawn("a", "开发")
        team.spawn("b", "开发")
        self.assertTrue(hasattr(team, "claim_ready"))
        barrier = Barrier(2)

        def claim(name):
            store = Store(self.database)
            other = Teams(store, 1, Planning(store, "project", 1), clock=lambda: 1000)
            barrier.wait(timeout=5)
            return other.claim_ready(name)

        with ThreadPoolExecutor(max_workers=2) as workers:
            claims = dict(zip(("a", "b"), workers.map(claim, ("a", "b"))))
        winners = [(name, assignment) for name, assignment in claims.items() if assignment is not None]
        self.assertEqual(len(winners), 1)
        winner, assignment = winners[0]
        self.assertEqual(assignment, {"task_id": task_id, "lease_version": 1, "expires_at": 1300})
        self.assertEqual(planner.get(task_id)["owner"], winner)
        self.assertEqual(planner.get_dag_node(task_id)["status"], "claimed")
        self.assertEqual(planner.get(blocked)["waiting_for"], [task_id])
        for member in team.list():
            state = (member["task"], member["version"], member["status"])
            self.assertEqual(state, (task_id, 1, "working") if member["name"] == winner else (None, 0, "idle"))
        self.assertEqual(team.records.load()["claims"], {
            task_id: {"owner": winner, "status": "claimed", "version": 1, "expires_at": 1300},
        })

    def test_lease_expires_at_five_minutes_without_releasing_the_task(self):
        now = 1000
        planner = Planning(self.store, "project", 1)
        task_id = planner.create("待领取")["id"]
        team = Teams(self.store, 1, planner, clock=lambda: now)
        team.spawn("a", "开发")
        team.spawn("b", "开发")
        assignment = team.claim_ready("a")
        self.assertEqual(assignment["expires_at"], 1300)

        now = 1299
        self.assertEqual(team.expired_claims(), [])
        now = 1300
        self.assertEqual(team.expired_claims(), [{**assignment, "owner": "a"}])
        self.assertFalse(team.heartbeat("a", task_id, assignment["lease_version"]))
        self.assertIsNone(team.claim_ready("b"))
        self.assertEqual(planner.get(task_id)["owner"], "a")

    def test_heartbeat_renews_only_matching_owner_task_and_lease_version(self):
        now = 1000
        planner = Planning(self.store, "project", 1)
        task_id = planner.create("待领取")["id"]
        team = Teams(self.store, 1, planner, clock=lambda: now)
        team.spawn("a", "开发")
        team.spawn("b", "开发")
        version = team.claim_ready("a")["lease_version"]

        now = 1030
        self.assertTrue(team.heartbeat("a", task_id, version))
        now = 1300
        self.assertFalse(team.heartbeat("b", task_id, version))
        self.assertFalse(team.heartbeat("a", "other", version))
        self.assertFalse(team.heartbeat("a", task_id, version + 1))
        self.assertEqual(team.expired_claims(), [])
        now = 1330
        self.assertEqual(team.expired_claims()[0]["expires_at"], 1330)

    def test_reclaim_uses_a_new_lease_version_after_reopening(self):
        planner = Planning(self.store, "project", 1)
        task_id = planner.create("待领取")["id"]
        team = Teams(self.store, 1, planner, clock=lambda: 1000)
        team.spawn("a", "开发")
        team.spawn("b", "开发")
        version = team.claim_ready("a")["lease_version"]
        # Start from the ready state produced after the coordinator verifies recovery.
        with team.records.change(with_db=True) as (data, db):
            with planner.change(task_id, db) as (_, task):
                task.update(owner=None, status="pending")
            data["claims"].pop(task_id)
            data["members"]["a"].update(task=None, status="idle")

        team = Teams(Store(self.database), 1, planner, clock=lambda: 1030)
        new_version = team.claim_ready("b")["lease_version"]
        self.assertGreater(new_version, version)
        self.assertFalse(team.heartbeat("b", task_id, version))
        with self.assertRaises(ValueError):
            team.finish("b", "旧执行结果", success=False, lease_version=version)
        self.assertEqual(planner.get(task_id)["owner"], "b")

    def test_finish_rejects_missing_or_expired_lease_version(self):
        now = 1000
        planner = Planning(self.store, "project", 1)
        task_id = planner.create("待领取")["id"]
        team = Teams(self.store, 1, planner, clock=lambda: now)
        team.spawn("a", "开发", require_plan=False)
        version = team.claim_ready("a")["lease_version"]

        with self.assertRaises(ValueError):
            team.finish("a", "未携带版本")
        now = 1300
        with self.assertRaises(ValueError):
            team.finish("a", "迟到结果", lease_version=version)
        self.assertEqual(planner.get(task_id)["owner"], "a")

    def test_legacy_claims_without_expiry_remain_available_to_the_old_worker(self):
        planner = Planning(self.store, "project", 1)
        task_id = planner.create("待领取")["id"]
        team = Teams(self.store, 1, planner, clock=lambda: 1000)
        team.spawn("a", "开发", require_plan=False)
        team.claim("a", planner.list())

        self.assertEqual(team.expired_claims(), [])
        self.assertFalse(team.heartbeat("a", task_id, 1))
        with self.assertRaises(ValueError):
            team.finish("a", "旧执行结果", lease_version=1)
        self.assertTrue(team.may_mutate("a"))
        self.assertEqual(team.finish("a", "已完成")["task"], task_id)

    def test_team_claim_rolls_back_planning_when_roster_write_fails(self):
        planner = Planning(self.store, "project", 1)
        task_id = planner.create("待领取")["id"]
        team = Teams(self.store, 1, planner)
        team.spawn("worker", "开发")
        self.assertTrue(hasattr(team, "claim_ready"))
        with closing(sqlite3.connect(self.database)) as db:
            db.execute("""CREATE TRIGGER reject_team_write BEFORE INSERT ON settings
                WHEN NEW.category = 'collaboration:team'
                BEGIN SELECT RAISE(ABORT, 'team write rejected'); END
            """)

        with self.assertRaisesRegex(sqlite3.IntegrityError, "team write rejected"):
            team.claim_ready("worker")

        self.assertEqual([task["id"] for task in planner.ready()], [task_id])
        self.assertIsNone(planner.get(task_id)["owner"])
        member = team.list()[0]
        self.assertEqual((member["task"], member["version"], member["status"]), (None, 0, "idle"))

    def test_versioned_team_claim_cannot_mutate_before_worktree_start(self):
        planner = Planning(self.store, "project", 1)
        planner.create("待领取")
        team = Teams(self.store, 1, planner)
        team.spawn("worker", "开发", require_plan=False)

        team.claim_ready("worker")

        self.assertFalse(team.may_mutate("worker"))

    async def _expired_worktree(self, directory, store):
        project = Path(directory) / "project"
        project.mkdir()
        worktrees = Worktrees(store, 1, project)
        await worktrees._git(project, "init")
        await worktrees._git(project, "-c", "user.name=Test", "-c", "user.email=test@example.com",
                             "commit", "--allow-empty", "-m", "initial")
        planner = Planning(store, project, 1)
        task_id = planner.create("开发")["id"]
        now = [1000]
        team = Teams(store, 1, planner, clock=lambda: now[0])
        team.spawn("a", "开发", require_plan=False)
        team.spawn("b", "开发", require_plan=False)
        assignment = team.claim_ready("a")
        version = assignment["lease_version"]
        binding = await worktrees.create(task_id, lambda _: asyncio.sleep(0, result=True),
                                         owner="a", lease_version=version)
        await team.start_claimed("a", task_id, version, worktrees)
        now[0] = assignment["expires_at"]
        self.assertIsNone(team.claim_ready("b"))
        self.assertFalse(team.heartbeat("a", task_id, version))
        return team, planner, worktrees, binding, team.expired_claims()[0]

    @unittest.skipUnless(shutil.which("git"), "requires Git")
    async def test_expired_recovery_reuses_verified_binding_with_new_lease(self):
        team, planner, worktrees, binding, lease = await self._expired_worktree(self.directory.name, self.store)
        task_id, version = lease["task_id"], lease["lease_version"]
        self.store.save_harness_checkpoint(task_id, worktrees.project, planning=planner, worktree=binding, lease=lease)

        with self.assertRaises(ValueError):
            await team.recover_expired("a", task_id, version + 1, worktrees, execution_ended=True)
        self.assertEqual(planner.get_dag_node(task_id)["status"], "in_progress")
        await team.recover_expired("a", task_id, version, worktrees, execution_ended=True)
        self.assertEqual(planner.get_dag_node(task_id)["status"], "ready")
        self.assertIsNone(planner.get(task_id)["owner"])
        self.assertEqual(worktrees.binding_for(task_id), binding)
        self.assertIsNone(team.claim("b", planner.list()))

        new_version = team.claim_ready("a")["lease_version"]
        self.assertGreater(new_version, version)
        await team.start_claimed("a", task_id, new_version, worktrees)
        self.assertEqual(worktrees.binding_for(task_id)["lease_version"], new_version)
        self.assertEqual(worktrees.path_for(task_id), Path(binding["path"]))
        self.assertTrue(team.may_mutate("a", lease_version=new_version))
        self.assertFalse(team.may_mutate("a", lease_version=version))
        self.assertFalse(team.heartbeat("a", task_id, version))
        with self.assertRaises(ValueError):
            team.finish("a", "迟到结果", lease_version=version)

    @unittest.skipUnless(shutil.which("git"), "requires Git")
    async def test_expired_recovery_blocks_when_safety_proof_is_missing(self):
        for case, reason in (
            ("active_runner", "execution_not_ended"),
            ("exit_unconfirmed", "execution_not_ended"),
            ("checkpoint_missing", "checkpoint_missing"),
            ("checkpoint_mismatch", "checkpoint_mismatch"),
            ("unknown_batch", "unknown_tool_effects"),
            ("unknown_after_checkpoint", "unknown_tool_effects"),
            ("dirty_tree", "worktree_unsafe"),
            ("new_activity", "checkpoint_stale"),
        ):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as directory:
                store = Store(Path(directory) / "database")
                team, planner, worktrees, binding, lease = await self._expired_worktree(directory, store)
                task_id, version = lease["task_id"], lease["lease_version"]
                if case == "active_runner":
                    team.runners.add("a")
                if case == "unknown_batch":
                    store.start_tool_batch(task_id, store.start(task_id, {}), {
                        "tool_calls": [{"id": "pending", "function": {"name": "write_file"}}],
                    })
                if case != "checkpoint_missing":
                    evidence = {**lease, "lease_version": version - 1} if case == "checkpoint_mismatch" else lease
                    store.save_harness_checkpoint(task_id, worktrees.project, planning=planner,
                                                  worktree=binding, lease=evidence)
                if case == "dirty_tree":
                    (Path(binding["path"]) / "recovery-evidence.txt").touch()
                if case == "unknown_after_checkpoint":
                    store.start_tool_batch(task_id, store.start(task_id, {}), {
                        "tool_calls": [{"id": "added-later", "function": {"name": "write_file"}}],
                    })
                if case == "new_activity":
                    store.event(task_id, store.start(task_id, {}), "tool_started", {"name": "write_file"})

                await team.recover_expired("a", task_id, version, worktrees, execution_ended=case != "exit_unconfirmed")
                self.assertEqual(planner.get(task_id)["recovery_blocked_reason"], reason)
                self.assertEqual(planner.get_dag_node(task_id)["status"], "blocked")
                self.assertEqual(worktrees.binding_for(task_id), binding)
                self.assertIsNone(team.claim_ready("b"))
                self.assertFalse(team.may_mutate("a"))

    def test_teammate_tool_allowlist_excludes_leader_and_project_orchestration(self):
        worker = Tools(Path(self.directory.name), None, lambda *_: None)
        for key in ("team_report", "team_finish", "team_spawn", "team_send", "team_inbox", "task_create"):
            worker.add({"function": {"name": key}}, "test", False, None)
        team = Teams(self.store, 1)
        team.spawn("a", "开发", require_plan=False)
        team.claim("a", [{"id": "task", "status": "pending"}])

        allowed = team.task_tools("a", worker.entries)
        self.assertTrue({"read_file", "write_file", "team_report", "team_finish"} <= allowed)
        self.assertFalse({"team_spawn", "team_send", "team_inbox", "task_create"} & allowed)

    async def test_workflow_checkpoints_and_content_keys(self):
        seen = []
        both_entered = asyncio.Event()

        async def runner(prompt, schema, label):
            seen.append(label)
            if len(seen) == 2:
                both_entered.set()
            await asyncio.wait_for(both_entered.wait(), timeout=1)
            return {"answer": prompt}

        shape = {"type": "object", "required": ["answer"], "properties": {"answer": {"type": "string"}}}

        async def script(ctx, args):
            return await ctx.parallel([
                lambda: ctx.agent(args["left"], schema=shape, label="left"),
                lambda: ctx.agent(args["right"], schema=shape, label="right"),
            ])

        runtime = WorkflowRuntime(self.store, "project", runner)
        runtime.register("example", "并行检查", script)
        first = await runtime.run("example", {"left": "a", "right": "b"})

        runtime = WorkflowRuntime(Store(self.database), "project", runner)
        runtime.register("example", "并行检查", script)
        second = await runtime.run("example", {"left": "a", "right": "c"}, first["run_id"])
        self.assertEqual(seen, ["left", "right", "right"])
        self.assertEqual(second["result"], [{"answer": "a"}, {"answer": "c"}])

    async def test_workflow_dag_validates_and_passes_prerequisites(self):
        async def runner(text, *_):
            return text

        async def stage(ctx, arguments, sources):
            return await ctx.agent(arguments["value"] + "".join(sources.values()))

        runtime = WorkflowRuntime(self.store, "project", runner)
        with self.assertRaisesRegex(ValueError, "依赖"):
            runtime.register_graph("invalid", "互相等待", {"a": (("b",), stage), "b": (("a",), stage)})
        runtime.register_graph("valid", "先读取再分析", {
            "analyse": (("read",), stage),
            "read": ((), stage),
        })
        result = await runtime.run("valid", {"value": "A"})
        self.assertEqual(result["result"], {"read": "A", "analyse": "AA"})

    async def test_workflow_failure_leaves_successful_branches_resumable(self):
        calls = []
        events = []
        started = asyncio.Event()

        async def runner(prompt, schema, label):
            calls.append(label)
            if label == "bad" and calls.count("bad") == 1:
                started.set()
                raise ValueError("首轮失败")
            if label == "good":
                await started.wait()
            return prompt

        async def script(ctx, _):
            return await ctx.parallel([
                lambda: ctx.agent("success", label="good"),
                lambda: ctx.agent("retry", label="bad"),
            ])

        runtime = WorkflowRuntime(self.store, "project", runner, lambda _, data: events.append(data))
        runtime.register("resumable", "可恢复", script)
        with self.assertRaisesRegex(ValueError, "首轮失败"):
            await runtime.run("resumable")
        self.assertEqual(events[-1]["status"], "failed")
        result = await runtime.run("resumable", resume_from_run_id=events[-1]["run_id"])
        self.assertEqual(result["result"], ["success", "retry"])
        self.assertEqual(calls, ["good", "bad", "bad"])

    async def test_goal_waits_continues_and_completes(self):
        events = []
        goal = GoalController(self.store, 1, lambda _, state: events.append(state["status"]))
        goal.set("pytest 必须退出 0")

        async def evaluate(condition, messages):
            self.assertIn("pytest", condition)
            success = messages[-1]["content"] == "pytest 退出码 0"
            return {"ok": success, "reason": "有退出码" if success else "需要运行 pytest", "impossible": False}

        self.assertEqual((await goal.after_turn([], evaluate, background_pending=True)).action, "defer")
        self.assertEqual((await goal.after_turn([{"content": "看起来通过"}], evaluate)).action, "block")
        goal = GoalController(Store(self.database), 1, lambda _, state: events.append(state["status"]))
        self.assertEqual((await goal.after_turn([{"content": "pytest 退出码 0"}], evaluate)).action, "complete")
        self.assertEqual(events, ["active", "active", "completed"])
