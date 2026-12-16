import asyncio
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from liancode.agent.desktop_tools import desktop_tools_operation
from liancode.collaboration import CronScheduler, schedule
from liancode.storage import Store


class SchedulePreviewTests(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.store = Store(Path(workspace.name) / "app.db")
        self.task = self.store.new_task(workspace.name, "例行汇总")
        self.scheduler = CronScheduler(self.store, self.task)
        self.now = datetime(2026, 12, 18, 8, 0, 32, tzinfo=timezone(timedelta(hours=8)))

    def request(self, **values):
        op = "automation_action" if "action" in values else "automation"
        return desktop_tools_operation(self.store, op, {"task": self.task, **values})

    def test_preview_uses_local_time_and_strictly_future_minute(self):
        friday = self.now
        for expression, expected in [
            ("0 8 * * *", "2026-12-19T08:00:00+08:00"),
            ("0 8 * * 1-5", "2026-12-21T08:00:00+08:00"),
            ("0 8 * * 7", "2026-12-20T08:00:00+08:00"),
            ("*/5 8-9 * * *", "2026-12-18T08:05:00+08:00"),
            ("0 8 29 2 *", "2028-02-29T08:00:00+08:00"),
            ("0 8 31 2 1", "2027-02-01T08:00:00+08:00"),
        ]:
            with self.subTest(expression=expression):
                self.assertEqual(schedule.next_run(expression, friday), expected)
                self.assertTrue(schedule.matches(schedule.parse_cron(expression), datetime.fromisoformat(expected)))
        nepal = friday.astimezone(timezone(timedelta(hours=5, minutes=45)))
        self.assertEqual(schedule.next_run("0 8 * * *", nepal), "2026-12-18T08:00:00+05:45")
        self.assertIsNone(schedule.next_run("0 8 31 2 *", friday))

    def test_read_only_preview_reports_paused_settings_and_rejects_unusable_dates(self):
        self.store.save("workbench", "cron_enabled", False)
        with patch.object(CronScheduler, "enqueue", side_effect=AssertionError("must not run")):
            preview = self.request(preview_expression="0 8 * * *")
            self.assertTrue(preview["ok"])
            self.assertFalse(preview["cron_enabled"])
            self.assertEqual(datetime.fromisoformat(preview["next_run"]).hour, 8)
            for invalid in ["0 25 * * *", "0 8 31 2 *", "a b c d e", None]:
                with self.subTest(invalid=invalid):
                    self.assertFalse(self.request(preview_expression=invalid)["ok"])
            self.assertFalse(self.request()["cron_enabled"])
        self.assertEqual(self.scheduler.list(), [])
        self.assertEqual(self.store.settings("cron_connections"), {})

    def test_create_checks_the_previously_displayed_date_before_writing_any_settings(self):
        self.store.save("models", "示例", {"name": "示例"})
        values = dict(action="cron_create", label="汇总", expression="0 8 * * *",
                      payload="列出待办", model="示例", one_shot=True)
        result = self.request(**values, expected_next_run="2000-01-01T08:00:00+08:00")
        self.assertFalse(result["ok"])
        self.assertIn("预览", result["error"])
        self.assertEqual(self.store.settings("cron_connections"), {})
        self.assertEqual(self.scheduler.list(), [])
        expected = self.request(preview_expression=values["expression"])["next_run"]
        row = self.request(**values, expected_next_run=expected)["record"]
        self.assertEqual(row["next_run"], expected)
        self.assertEqual(self.request()["schedules"], [row])

    def test_missed_previewed_once_expires_instead_of_firing_a_day_late(self):
        now = self.now
        due = now.replace(second=0) + timedelta(minutes=1)
        self.scheduler.add("一次", "1 8 * * *", "提醒", one_shot=True, now=now,
                           expected_next_run=due.isoformat())
        later = due + timedelta(days=1)
        shown, = self.scheduler.describe(now=later)
        self.assertIsNone(shown["next_run"])
        self.assertEqual(shown["status"], "expired")
        self.assertEqual(self.scheduler.list()[0]["status"], "waiting")
        self.assertEqual(self.scheduler.enqueue(later), [])
        self.assertEqual(self.scheduler.enqueue(later + timedelta(days=1)), [])
        row, = self.scheduler.list()
        self.assertEqual((row["status"], row["missed"]), ("expired", 1))

    def test_changing_time_zone_keeps_the_confirmed_one_shot_instant(self):
        target = schedule.next_run("0 8 * * *", self.now)
        self.scheduler.add("一次", "0 8 * * *", "提醒", one_shot=True, now=self.now, expected_next_run=target)
        due = datetime.fromisoformat(target).astimezone(timezone.utc)
        self.assertEqual(self.scheduler.enqueue(due - timedelta(minutes=1)), [])
        self.assertEqual(self.scheduler.enqueue(due)[0]["status"], "pending")
        with self.assertRaisesRegex(ValueError, "预览"):
            self.scheduler.add("过期", "0 8 * * *", "提醒", one_shot=True, now=datetime.fromisoformat(target),
                               expected_next_run=target)

    def test_skipped_local_hour_is_not_counted_as_a_missed_slot(self):
        before = datetime(2026, 3, 8, 1, 59, tzinfo=timezone(timedelta(hours=-5)))
        after = datetime(2026, 3, 8, 3, 40, tzinfo=timezone(timedelta(hours=-4)))
        self.scheduler.add("不存在的时刻", "30 2 * * *", "提醒", now=before)
        self.scheduler.add("实际已错过", "30 3 * * *", "提醒", now=before)
        self.scheduler.enqueue(after)
        skipped, missed = self.scheduler.list()
        self.assertEqual(skipped["missed"], 0)
        self.assertEqual(missed["last_missed"], "2026-03-08T03:30:00-04:00")

    def test_claimed_one_shot_and_repeat_keep_completed_result_separate_from_next_run(self):
        now = self.now
        due = now.replace(second=0) + timedelta(minutes=1)
        for once in [True, False]:
            self.scheduler.add(str(once), "* * * * *", "汇总", one_shot=once, now=now,
                               expected_next_run=due.isoformat())
        self.assertEqual(self.scheduler.enqueue(now), [])
        self.assertEqual(len(self.scheduler.enqueue(due)), 2)
        self.assertIsNone(self.scheduler.describe(now=due)[0]["next_run"])
        self.assertEqual(len(asyncio.run(self.scheduler.tick(lambda _: asyncio.sleep(0, "已完成"),
                                                             due, retry_failed=False))), 2)
        once, repeat = self.scheduler.describe(now=due)
        self.assertIsNone(once["next_run"])
        self.assertEqual(once["last_status"], "completed")
        next_minute = due + timedelta(minutes=1)
        self.assertEqual(repeat["next_run"], next_minute.isoformat())
        self.scheduler.enqueue(next_minute)
        _, repeat = self.scheduler.describe(now=next_minute)
        self.assertEqual((repeat["last_status"], repeat["status"]), ("completed", "pending"))

        async def fail(_):
            raise RuntimeError("执行中断")

        asyncio.run(self.scheduler.tick(fail, next_minute, retry_failed=False))
        self.assertEqual(self.scheduler.list()[1]["last_status"], "failed")

    def test_existing_consumers_and_legacy_records_still_work(self):
        old = self.scheduler.add("旧计划", "* * * * *", "汇总", one_shot=True, now=self.now)
        self.assertEqual(self.scheduler.enqueue(self.now)[0]["id"], old["id"])
        with self.scheduler.records.change() as rows:
            rows[old["id"]].update(status="failed", detail="连接失败")
        row, = self.scheduler.describe(now=self.now)
        self.assertEqual(row["last_status"], "failed")
        self.assertIsNone(row["next_run"])
        with self.scheduler.records.change() as rows:
            rows[old["id"]].update(status="waiting", expression="bad")
        self.assertIsNone(self.scheduler.describe(now=self.now)[0]["next_run"])

    def test_invalid_legacy_record_does_not_block_a_valid_schedule(self):
        old = self.scheduler.add("旧计划", "* * * * *", "汇总", now=self.now)
        incomplete = self.scheduler.add("缺失状态", "* * * * *", "汇总", now=self.now)
        new = self.scheduler.add("新计划", "* * * * *", "汇总", now=self.now)
        with self.scheduler.records.change() as rows:
            rows[old["id"]]["expression"] = None
            del rows[incomplete["id"]]["status"]
        self.assertEqual([row["status"] for row in self.scheduler.describe(now=self.now)],
                         ["invalid", "invalid", "waiting"])
        self.assertEqual([item["id"] for item in self.scheduler.enqueue(self.now)], [new["id"]])
        self.assertTrue(self.scheduler.has_runnable_pending(self.now))
