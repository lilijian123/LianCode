import asyncio
import os
import shutil
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

from liancode.collaboration import BackgroundJobs, Collaboration, CronScheduler, Teams, Worktrees
from liancode.orchestration import Planning
from liancode.storage import Store
from liancode.tools import Tools


class CollaborationTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.workspace = tempfile.TemporaryDirectory()
        self.addCleanup(self.workspace.cleanup)
        self.root = Path(self.workspace.name)
        self.store = Store(self.root / "app" / "state.sqlite")

    async def test_background_result_is_delivered_once_and_can_cancel_immediately(self):
        jobs = BackgroundJobs(self.store, "task")
        command_started = asyncio.Event()
        ready = asyncio.Event()

        async def runner():
            command_started.set()
            await ready.wait()
            return "test output"

        first = jobs.start("test", runner)
        await command_started.wait()
        self.assertEqual(jobs.list()[0]["status"], "running")
        ready.set()
        await jobs.workers[first["id"]]
        self.assertEqual(jobs.drain()[0]["result"], "test output")
        self.assertEqual(BackgroundJobs(self.store, "task").drain(), [])
        second = jobs.start("other", runner)
        self.assertTrue(await jobs.cancel(second["id"]))
        self.assertEqual(jobs.drain()[0]["status"], "cancelled")

    async def test_background_replays_results_in_finish_order_after_reopening(self):
        jobs = BackgroundJobs(self.store, "task")
        first_started = asyncio.Event()
        second_started = asyncio.Event()
        finish_first = asyncio.Event()

        async def first_runner():
            first_started.set()
            await finish_first.wait()
            return "first output"

        async def second_runner():
            second_started.set()
            await asyncio.Event().wait()

        first = jobs.start("first", first_runner)
        second = jobs.start("second", second_runner)
        await asyncio.gather(first_started.wait(), second_started.wait())
        self.assertTrue(await jobs.cancel(second["id"]))
        finish_first.set()
        await jobs.workers[first["id"]]
        self.assertEqual(len(jobs.drain()), 2)

        reopened = BackgroundJobs(Store(self.store.path), "task")
        self.assertTrue(hasattr(reopened, "replay"), "BackgroundJobs must expose result replay")
        results = reopened.replay()
        self.assertEqual([(job["id"], job["status"], job["result"]) for job in results], [
            (second["id"], "cancelled", "已取消"),
            (first["id"], "completed", "first output"),
        ])
        self.assertEqual(reopened.replay(after=results[0]["result_sequence"]), results[1:])
        self.assertEqual(reopened.replay(after=results[-1]["result_sequence"]), [])
        self.assertEqual(reopened.drain(), [])

    async def test_background_legacy_cursor_remains_valid_after_recovery(self):
        jobs = BackgroundJobs(self.store, "task")
        with jobs.records.change() as records:
            records["legacy"] = {"id": "legacy", "label": "old", "status": "completed", "result": "saved",
                                 "created": "2026-07-04T09:00:00+00:00", "notified": True,
                                 "finished": "2026-07-04T09:01:00+00:00"}
            records["pending"] = {"id": "pending", "label": "pending", "status": "running", "result": "",
                                  "created": "2026-07-04T09:00:00+00:00", "notified": False}

        self.assertTrue(hasattr(jobs, "replay"), "BackgroundJobs must expose result replay")
        original = jobs.replay()
        self.assertEqual([job["id"] for job in original], ["legacy"])
        reopened = BackgroundJobs(self.store, "task")
        reopened.recover()
        results = reopened.replay(after=original[0]["result_sequence"])
        self.assertEqual([(job["id"], job["status"]) for job in results], [("pending", "interrupted")])
        self.assertEqual(reopened.replay()[:1], original)

    async def test_cron_persists_pending_and_tracks_failure_and_missed_slots(self):
        now = datetime(2026, 7, 4, 9, tzinfo=timezone.utc)
        first = CronScheduler(self.store, "task")
        row = first.add("测试", "*/5 * * * *", "执行测试", now=now)
        self.assertEqual(first.enqueue(now)[0]["id"], row["id"])
        recovered = CronScheduler(self.store, "task")
        self.assertEqual(recovered.enqueue(now)[0]["status"], "pending")

        async def fail(prompt):
            self.assertEqual(prompt, "执行测试")
            raise RuntimeError("fixture")

        later = now + timedelta(minutes=11)
        self.assertEqual((await recovered.tick(fail, later))[0]["status"], "failed")
        self.assertEqual(recovered.list()[0]["missed"], 2)
        self.assertEqual((await recovered.tick(lambda prompt: asyncio.sleep(0, result=prompt), later))[0]["status"],
                         "completed")
        self.assertEqual(recovered.enqueue(later), [])

    async def test_cron_enqueue_preserves_occurrence_when_another_scheduler_finishes_it(self):
        now = datetime(2026, 7, 4, 9, tzinfo=timezone.utc)
        first = CronScheduler(self.store, "task")
        second = CronScheduler(self.store, "task")
        row = first.add("测试", "* * * * *", "执行测试", now=now)
        load = first.records.load
        runs = []

        async def run(prompt):
            runs.append(prompt)
            return "done"

        def load_while_other_scheduler_finishes():
            records = load()
            asyncio.run(second.tick(run, now))
            return records

        with patch.object(first.records, "load", load_while_other_scheduler_finishes):
            jobs = await asyncio.to_thread(first.enqueue, now)
        await second.tick(run, now)

        self.assertEqual(runs, ["执行测试"])
        [saved] = CronScheduler(Store(self.store.path), "task").list()
        self.assertEqual(saved["status"], "completed")
        self.assertEqual(saved["occurrence_key"], f"{row['id']}:2026-07-04T09:00:00+00:00")
        self.assertEqual(jobs[0]["occurrence_key"], saved["occurrence_key"])

    async def test_cron_skips_claimed_occurrence_and_same_label_until_runner_finishes(self):
        now = datetime(2026, 7, 4, 9, tzinfo=timezone.utc)
        first = CronScheduler(self.store, "task")
        first.add("Build", "* * * * *", "first", one_shot=True, now=now)
        first.add("Other", "* * * * *", "other", one_shot=True, now=now)
        started = asyncio.Event()
        finish = asyncio.Event()
        runs = []

        async def run(prompt):
            runs.append(prompt)
            if prompt == "first" and not started.is_set():
                started.set()
                await finish.wait()
            return "done"

        active = asyncio.create_task(first.tick(run, now))
        await started.wait()
        second = CronScheduler(Store(self.store.path), "task")
        second.add("  bUILD  ", "* * * * *", "same label", now=now)
        later = now + timedelta(minutes=2)
        try:
            self.assertEqual([row["payload"] for row in await second.tick(run, later)], ["other"])
            self.assertEqual([row["status"] for row in await second.tick(now=later)], ["running", "pending"])
        finally:
            finish.set()
            await active

        self.assertEqual(runs, ["first", "other"])
        self.assertEqual(second.list()[0]["checked"], later.isoformat())
        await second.tick(run, later)
        self.assertEqual(runs, ["first", "other", "same label"])

    async def test_cron_leaves_persisted_running_occurrence_unclaimed_after_restart(self):
        now = datetime(2026, 7, 4, 9, tzinfo=timezone.utc)
        first = CronScheduler(self.store, "task")
        first.add("Build", "* * * * *", "uncertain", now=now)

        async def interrupt(_):
            raise asyncio.CancelledError

        with self.assertRaises(asyncio.CancelledError):
            await first.tick(interrupt, now)

        reopened = CronScheduler(Store(self.store.path), "task")
        reopened.add("build", "* * * * *", "blocked", now=now)
        runs = []

        async def run(prompt):
            runs.append(prompt)

        self.assertEqual(await reopened.tick(run, now), [])
        self.assertEqual(runs, [])
        self.assertEqual([row["status"] for row in reopened.list()], ["running", "pending"])

    async def test_team_scope_claim_and_plan_controls(self):
        team = Teams(self.store, "project1")
        team.spawn("reviewer", "review")
        team.spawn("builder", "build")
        tasks = [{"id": "1", "status": "pending"}, {"id": "2", "status": "pending", "depends_on": ["1"]}]
        self.assertEqual(team.claim("builder", tasks)["id"], "1")
        self.assertIsNone(team.claim("reviewer", tasks))
        old = team.request("builder", "lead", "plan", "编辑文件")
        self.assertFalse(team.may_mutate("builder"))
        self.assertEqual(team.respond("lead", old["id"], True)["status"], "approved")
        self.assertTrue(team.may_mutate("builder"))
        team.finish("builder", "结果")
        self.assertEqual(team.claim("reviewer", tasks)["id"], "2")
        self.assertFalse(team.may_mutate("reviewer"))
        self.assertEqual(Teams(self.store, "project2").list(), [])
        self.assertEqual([row["kind"] for row in team.inbox("lead")],
                         ["plan_request", "result", "idle_notification"])
        self.assertEqual(team.inbox("lead"), [])

    async def test_team_processes_inbox_and_shutdown_request(self):
        team = Teams(self.store, "s")
        team.spawn("reader", "read")
        request = team.request("lead", "reader", "shutdown", "finish")

        async def runner(member, assignment, mailbox):
            self.assertEqual(member["status"], "working")
            self.assertIsNone(assignment)
            self.assertEqual(mailbox[0]["kind"], "shutdown_request")
            team.respond("reader", request["id"], True)

        await team.run_idle("reader", [], runner)
        self.assertEqual(team.list()[0]["status"], "stopped")
        self.assertEqual(team.inbox("lead")[0]["kind"], "shutdown_response")

    async def test_planning_graph_retains_assignment_through_plan_approval(self):
        planning = Planning(self.store, self.root, 1)
        first = planning.create("准备")
        second = planning.create("改代码")
        planning.update(second["id"], [first["id"]])
        team = Teams(self.store, "s", planning)
        team.spawn("builder", "build")
        team.spawn("reader", "review")

        async def propose(member, assignment, _mail):
            self.assertEqual(assignment["id"], first["id"])
            team.request(member["name"], "lead", "plan", "先检查项目")
            return "等待审核"

        self.assertEqual((await team.run_idle("builder", planning.list(), propose))["status"], "waiting_plan")
        self.assertEqual(planning.get(first["id"])["status"], "in_progress")
        self.assertIsNone(team.claim("reader", planning.list()))
        request = next(mail for mail in team.inbox("lead") if mail["kind"] == "plan_request")
        team.respond("lead", request["request_id"], True)

        async def build(member, assignment, _mail):
            self.assertEqual(assignment["id"], first["id"])
            self.assertTrue(team.may_mutate(member["name"]))
            return "已执行"

        self.assertTrue((await team.run_idle("builder", planning.list(), build))["success"])
        self.assertEqual(planning.get(first["id"])["status"], "completed")
        self.assertEqual(team.claim("reader", planning.list())["id"], second["id"])

    async def test_registered_background_checks_approval_before_runner(self):
        approved = False
        outputs = []

        async def approve(_):
            return approved

        async def run(command, path):
            outputs.append((command, path))
            return "done"

        runtime = Collaboration(self.store, "s", self.root, Planning(self.store, self.root, 1))
        registry = Tools(self.root.resolve(), approve, lambda *_: None)
        runtime.register(registry, approve, run_command=run)
        arguments = {"label": "tests", "command": "run tests", "path": "."}
        self.assertIn("未获批准", await registry.invoke("background_start", arguments))
        self.assertEqual(outputs, [])
        approved = True
        self.assertIn("queued", await registry.invoke("background_start", arguments))
        await asyncio.gather(*runtime.jobs.workers.values())
        self.assertEqual(outputs, [("run tests", str(self.root.resolve()))])

    async def test_full_runs_background_commands_unless_project_rules_intervene(self):
        project = self.root.resolve()
        approve = AsyncMock(return_value=False)
        run = AsyncMock(return_value="done")
        runtime = Collaboration(self.store, "s", project, Planning(self.store, project, 1))
        tools = Tools(project, approve, lambda *_: None, self.store, permission_mode="full")
        runtime.register(tools, approve, run_command=run)
        args = {"label": "tests", "command": "npm test", "path": "."}
        self.assertIn("queued", await tools.invoke("background_start", args))
        await asyncio.gather(*runtime.jobs.workers.values())
        approve.assert_not_awaited()
        self.assertIn("磁盘级", await tools.invoke("background_start", dict(args, command="diskpart")))
        for name in ("run_command", "background_start"):
            for rule in ("ask", "deny"):
                self.store.save(f"permissions:{project}", name, rule)
                result = await tools.invoke("background_start", args, return_outcome=True)
                self.assertEqual(result.status, "denied")
            self.store.save(f"permissions:{project}", name, "allow")
        self.assertEqual(approve.await_count, 2)
        run.assert_awaited_once_with("npm test", str(project))

    async def test_worktree_binding_persists_one_task_for_canonical_path(self):
        worktrees = Worktrees(self.store, "scope", self.root)
        target = worktrees.directory / "Shared"
        target.mkdir(parents=True)
        reopened = Worktrees(self.store, "scope", self.root)
        alias = Path("spare") / ".." / ("shared" if os.name == "nt" else "Shared")
        details = {"owner": "builder", "lease_version": 2, "base_commit": "a" * 40, "branch": "feature"}
        outcomes = await asyncio.gather(
            asyncio.to_thread(worktrees.bind, "one", target, **details),
            asyncio.to_thread(reopened.bind, "two", alias, **details),
            return_exceptions=True,
        )
        self.assertEqual(sum(isinstance(outcome, ValueError) for outcome in outcomes), 1)
        rows = reopened.list()
        self.assertEqual(len(rows), 1)
        row = reopened.binding_for(rows[0]["task"])
        self.assertEqual(row, rows[0])
        self.assertEqual(Path(row["path"]), target)
        self.assertEqual(reopened.path_for(row["task"]), target)
        self.assertEqual(row["repo"], str(self.root.resolve()))
        self.assertEqual({key: row[key] for key in details}, details)

    async def test_worktree_binding_rejects_targets_outside_scope(self):
        worktrees = Worktrees(self.store, "scope", self.root)
        for path in (".", "../outside"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                worktrees.bind("item", path, owner="builder", lease_version=2, base_commit="a" * 40,
                               branch="feature")
        self.assertEqual(worktrees.list(), [])

    @unittest.skipUnless(shutil.which("git"), "requires Git")
    async def test_claim_requires_populated_linked_worktree_to_start_and_mutate(self):
        now = 1000
        project = self.root / "project"
        project.mkdir()
        planning = Planning(self.store, project, 1)
        task_id = planning.create("build")["id"]
        team = Teams(self.store, "scope", planning, clock=lambda: now)
        team.spawn("builder", "build", require_plan=False)
        lease = team.claim_ready("builder")["lease_version"]
        worktrees = Worktrees(self.store, "scope", project)
        target = worktrees.directory / "build"
        target.mkdir(parents=True)
        await worktrees._git(project, "init")
        (project / "source.txt").write_text("source", encoding="utf-8")
        await worktrees._git(project, "add", "source.txt")
        await worktrees._git(project, "-c", "user.name=Test", "-c", "user.email=test@example.com",
                             "commit", "-m", "initial")
        base = await worktrees._git(project, "rev-parse", "HEAD")
        worktrees.bind(task_id, target, owner="builder", lease_version=lease, base_commit=base, branch="build")

        self.assertTrue(hasattr(team, "start_claimed"), "Teams must verify the worktree before starting a claim")
        with self.assertRaises(ValueError):
            await team.start_claimed("builder", task_id, lease, worktrees)
        self.assertEqual(planning.get(task_id)["status"], "claimed")
        self.assertFalse(team.may_mutate("builder"))

        (target / ".git").write_text("gitdir: missing", encoding="utf-8")
        with self.assertRaises(ValueError):
            await team.start_claimed("builder", task_id, lease, worktrees)
        (target / ".git").unlink()

        await worktrees._git(project, "worktree", "add", "--no-checkout", "-b", "build", str(target), base)
        with self.assertRaises(ValueError):
            await team.start_claimed("builder", task_id, lease, worktrees)
        self.assertEqual(planning.get(task_id)["status"], "claimed")
        self.assertFalse(team.may_mutate("builder"))

        await worktrees._git(target, "restore", "--source=HEAD", "--staged", "--worktree", "--", ":/")
        (target / "source.txt").unlink()
        with self.assertRaisesRegex(ValueError, "尚未完整检出"):
            await team.start_claimed("builder", task_id, lease, worktrees)
        await worktrees._git(target, "add", "-u")
        with self.assertRaisesRegex(ValueError, "尚未完整检出"):
            await team.start_claimed("builder", task_id, lease, worktrees)
        self.assertEqual(planning.get(task_id)["status"], "claimed")
        self.assertFalse(team.may_mutate("builder"))

        await worktrees._git(target, "restore", "--source=HEAD", "--staged", "--worktree", "--", ":/")
        with self.assertRaises(ValueError):
            await team.start_claimed("builder", task_id, lease + 1, worktrees)
        self.assertFalse(team.may_mutate("builder"))

        (target / "source.txt").write_text("modified", encoding="utf-8")
        (target / "added.txt").write_text("new", encoding="utf-8")
        await worktrees._git(target, "add", "added.txt")
        await team.start_claimed("builder", task_id, lease, worktrees)
        saved = planning.get(task_id)
        self.assertEqual(saved["status"], "in_progress")
        self.assertEqual(Path(saved["assigned_worktree"]), target)
        self.assertTrue(team.may_mutate("builder"))
        now = 1030
        self.assertTrue(team.heartbeat("builder", task_id, lease))
        now = 1330
        self.assertFalse(team.may_mutate("builder"))
        self.assertEqual(team.expired_claims()[0]["task_id"], task_id)

    @unittest.skipUnless(shutil.which("git"), "requires Git")
    async def test_real_worktree_create_and_cleanup(self):
        project = self.root / "project"
        project.mkdir()
        for args in [("init",), ("-c", "user.name=Test", "-c", "user.email=test@example.com",
                                 "commit", "--allow-empty", "-m", "initial")]:
            subprocess.run(["git", "-C", str(project), *args], check=True, capture_output=True)
        worktrees = Worktrees(self.store, "scope", project)
        self.assertIsNone(await worktrees.create("item", lambda _: asyncio.sleep(0, result=False)))
        result = await worktrees.create("item", lambda _: asyncio.sleep(0, result=True), owner="builder", lease_version=2)
        path = Path(result["path"])
        self.assertTrue((path / ".git").is_file())
        self.assertEqual(worktrees.path_for("item"), path)
        base_commit = subprocess.check_output(["git", "-C", str(project), "rev-parse", "HEAD"], text=True).strip()
        self.assertEqual(result["base_commit"], base_commit)
        self.assertEqual((result["owner"], result["lease_version"]), ("builder", 2))
        marker = path / "untracked"
        marker.touch()
        with self.assertRaises(ValueError):
            await worktrees.remove("item", lambda _: asyncio.sleep(0, result=True))
        marker.unlink()
        self.assertTrue(await worktrees.remove("item", lambda _: asyncio.sleep(0, result=True)))
        self.assertFalse(path.exists())

    async def _worktree_in_review(self):
        project = self.root / "project"
        project.mkdir()
        planner = Planning(self.store, project, "scope")
        worktrees = Worktrees(self.store, "scope", project, planner)
        await worktrees._git(project, "init")
        (project / "source.txt").write_text("original", encoding="utf-8")
        (project / ".gitignore").write_text("ignored.txt\n", encoding="utf-8")
        await worktrees._git(project, "add", ".")
        await worktrees._git(project, "-c", "user.name=Test", "-c", "user.email=test@example.com",
                             "commit", "-m", "initial")
        task_id = planner.create("验收工作树")["id"]
        planner.claim_ready(task_id)
        binding = await worktrees.create(task_id, lambda _: asyncio.sleep(0, result=True))
        planner.start_claim(task_id, binding["path"])
        planner.submit_review(task_id, "已通过测试")
        return worktrees, planner, binding

    @unittest.skipUnless(shutil.which("git"), "requires Git")
    async def test_worktree_disposition_plans_after_accepted_review(self):
        worktrees, planner, binding = await self._worktree_in_review()
        task_id = binding["task"]
        self.assertTrue(hasattr(worktrees, "plan_disposition"), "Worktrees must expose disposition planning")
        with self.assertRaises(ValueError):
            await worktrees.plan_disposition(task_id)
        self.assertEqual(worktrees.binding_for(task_id), binding)
        planner.finish_review(task_id, accepted=True)
        with self.assertRaises(ValueError):
            await worktrees.plan_disposition(task_id, "rebase")

        refs = await worktrees._git(worktrees.project, "show-ref")
        entries = await worktrees._git(worktrees.project, "worktree", "list", "--porcelain")
        reopened = Worktrees(Store(self.store.path), "scope", worktrees.project, planner)
        for args, expected in [((), "keep"), (("merge",), "merge"), (("pr",), "pr"),
                               (("keep",), "keep"), (("discard",), "discard")]:
            with self.subTest(action=expected):
                plan = await worktrees.plan_disposition(task_id, *args)
                self.assertEqual(plan["action"], expected)
                self.assertEqual(plan["task"], task_id)
                self.assertEqual(plan["path"], binding["path"])
                self.assertEqual(plan["branch"], binding["branch"])
                self.assertEqual(plan["base_commit"], binding["base_commit"])
                self.assertTrue(datetime.fromisoformat(plan["planned_at"]).tzinfo)
                self.assertEqual(reopened.binding_for(task_id), dict(binding, disposition=plan))
        self.assertEqual(await worktrees._git(worktrees.project, "show-ref"), refs)
        self.assertEqual(await worktrees._git(worktrees.project, "worktree", "list", "--porcelain"), entries)
        self.assertEqual((Path(binding["path"]) / "source.txt").read_text(encoding="utf-8"), "original")

    @unittest.skipUnless(shutil.which("git"), "requires Git")
    async def test_worktree_discard_plan_rejects_dirty_untracked_and_ignored_files(self):
        worktrees, planner, binding = await self._worktree_in_review()
        task_id = binding["task"]
        planner.finish_review(task_id, accepted=True)
        target = Path(binding["path"])
        keep = await worktrees.plan_disposition(task_id)

        for name in ("source.txt", "untracked.txt", "ignored.txt"):
            with self.subTest(name=name):
                path = target / name
                path.write_text("keep this", encoding="utf-8")
                with self.assertRaises(ValueError):
                    await worktrees.plan_disposition(task_id, "discard")
                self.assertEqual(path.read_text(encoding="utf-8"), "keep this")
                self.assertEqual(worktrees.binding_for(task_id)["disposition"], keep)
                if name == "source.txt":
                    path.write_text("original", encoding="utf-8")
                else:
                    path.unlink()
        self.assertTrue((target / ".git").is_file())
