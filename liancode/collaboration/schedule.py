import asyncio
from datetime import datetime, timedelta
from uuid import uuid4

from .records import Records


def parse_cron(expression):
    parts = expression.split()
    if len(parts) != 5:
        raise ValueError("Cron 表达式需要分钟、小时、日、月、星期五列")
    result = []
    for part, (minimum, maximum) in zip(parts, ((0, 59), (0, 23), (1, 31), (1, 12), (0, 7))):
        values = set()
        for item in part.split(","):
            base, sep, step_text = item.partition("/")
            step = int(step_text) if sep else 1
            if base == "*":
                first, last = minimum, maximum
            elif "-" in base:
                first, last = map(int, base.split("-", 1))
            else:
                first = int(base)
                last = maximum if sep else first
            if step <= 0 or not minimum <= first <= last <= maximum:
                raise ValueError(f"无效的 Cron 字段 {part}")
            values.update(range(first, last + 1, step))
        result.append(values)
    days = {0 if day == 7 else day for day in result[-1]}
    return [*result[:-1], days], (parts[2].startswith("*"), parts[4].startswith("*"))


def matches(schedule, now):
    fields, unrestricted = schedule
    minute, hour, day, month, weekday = fields
    day_match = now.day in day
    weekday_match = (now.weekday() + 1) % 7 in weekday
    calendar_match = day_match and weekday_match if any(unrestricted) else day_match or weekday_match
    return now.minute in minute and now.hour in hour and now.month in month and calendar_match


def minute(now):
    return (now or datetime.now().astimezone()).replace(second=0, microsecond=0)


class ScheduledRunStopped(Exception):
    pass


class CronScheduler:
    """Enqueue time and idle delivery are separate and both are durable by default."""

    def __init__(self, store, scope):
        self.records = Records(store, scope, "cron")
        self.temporary = {}

    def add(self, label, expression, payload, one_shot=False, durable=True, now=None):
        parse_cron(expression)
        if not label.strip() or not isinstance(payload, str) or not payload.strip():
            raise ValueError("计划需要名称和任务内容")
        key = uuid4().hex
        row = {"id": key, "label": label, "expression": expression, "payload": payload,
               "one_shot": one_shot, "durable": durable, "status": "waiting", "last_fired": None,
               "checked": (minute(now) - timedelta(minutes=1)).isoformat(), "missed": 0}
        if durable:
            with self.records.change() as records:
                records[key] = row
        else:
            self.temporary[key] = row
        return row.copy()

    def list(self):
        return [*self.records.load().values(), *[item.copy() for item in self.temporary.values()]]

    def remove(self, key):
        if key in self.temporary:
            self.temporary.pop(key)
            return True
        with self.records.change() as records:
            return records.pop(key, None) is not None

    def _save_result(self, row):
        key = row["id"]
        if row["durable"]:
            with self.records.change() as records:
                if key in records:
                    records[key].update(status=row["status"], detail=row["detail"])
        elif key in self.temporary:
            self.temporary[key].update(status=row["status"], detail=row["detail"])

    def enqueue(self, now=None):
        current = minute(now)
        due = current.isoformat()
        delivered = []
        with self.records.change() as records:
            for row in (*records.values(), *self.temporary.values()):
                if row["status"] in ("completed", "cancelled") and row["one_shot"]:
                    continue
                previous = datetime.fromisoformat(row["checked"])
                if current > previous:
                    schedule = parse_cron(row["expression"])
                    start = max(previous + timedelta(minutes=1), current - timedelta(days=7))
                    while start < current:
                        if matches(schedule, start):
                            row["missed"] += 1
                            row["last_missed"] = start.isoformat()
                        start += timedelta(minutes=1)
                    row["checked"] = due
                    held = row["status"] in ("pending", "running") or (row["status"] == "failed" and row["one_shot"])
                    occurrence_key = f"{row['id']}:{due}"
                    last_occurrence = row.get("occurrence_key", f"{row['id']}:{row['last_fired']}")
                    if matches(schedule, current) and last_occurrence != occurrence_key and not held:
                        row.update(status="pending", last_fired=due, occurrence_key=occurrence_key)
                if row["status"] in ("pending", "failed", "running"):
                    delivered.append(row.copy())
        return delivered

    @staticmethod
    def _label_is_running(label, rows):
        label = label.strip().casefold()
        return any(row["status"] == "running" and row["label"].strip().casefold() == label for row in rows)

    def has_runnable_pending(self, now=None):
        jobs = self.enqueue(now)
        return any(job["status"] == "pending" and not self._label_is_running(job["label"], jobs)
                   for job in jobs)

    async def tick(self, runner=None, now=None, retry_failed=True):
        jobs = self.enqueue(now)
        if runner is None:
            return jobs if retry_failed else [job for job in jobs if job["status"] != "failed"]
        claimable = ("pending", "failed") if retry_failed else ("pending",)
        executed = []
        for candidate in jobs:
            if candidate["status"] not in claimable:
                continue
            with self.records.change() as records:
                source = records if candidate["durable"] else self.temporary
                row = source.get(candidate["id"])
                if (row is None or row["status"] not in claimable
                        or row["last_fired"] != candidate["last_fired"]):
                    continue
                if self._label_is_running(row["label"], (*records.values(), *self.temporary.values())):
                    continue
                row["status"] = "running"
                job = row.copy()
            try:
                output = await runner(job["payload"])
            except ScheduledRunStopped:
                job.update(status="cancelled", detail="用户已停止本次计划执行")
            except asyncio.CancelledError:
                # A durable runner may already have produced side effects.
                if not job["durable"]:
                    row["status"] = "pending"
                raise
            except Exception as error:
                job.update(status="failed", detail=str(error))
            else:
                job.update(status="completed", detail=str(output))
            self._save_result(job)
            executed.append(job)
        return executed
