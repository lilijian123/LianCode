import asyncio
from calendar import monthrange
from datetime import datetime, time, timedelta
from uuid import uuid4

from .records import Records


def parse_cron(expression):
    parts = expression.split() if isinstance(expression, str) else []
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


def _matches_date(schedule, now):
    fields, unrestricted = schedule
    _, _, day, month, weekday = fields
    day_match = now.day in day
    weekday_match = (now.weekday() + 1) % 7 in weekday
    calendar_match = day_match and weekday_match if any(unrestricted) else day_match or weekday_match
    return now.month in month and calendar_match


def matches(schedule, now):
    minute, hour, *_ = schedule[0]
    return now.minute in minute and now.hour in hour and _matches_date(schedule, now)


def minute(now):
    return (now or datetime.now().astimezone()).replace(second=0, microsecond=0)


def _matching_slots(schedule, start, zone, stop=None):
    """Yield matching local timestamps in the absolute interval [start, stop)."""
    (_, _, days, months, _), unrestricted = schedule
    if any(unrestricted) and all(min(days) > monthrange(2000, month)[1] for month in months):
        return
    day = datetime.fromtimestamp(start, zone).date()
    end = datetime.fromtimestamp(stop, zone).date() if stop is not None else None
    # Calendar dates repeat every 400 years. Skip entire non-matching days, then walk
    # real minutes, not wall-clock labels: DST can remove or repeat a local hour.
    for _ in range(146097):
        if end and day > end:
            return
        if _matches_date(schedule, day):
            stamp = max(start, datetime.combine(day, time.min, zone).timestamp())
            while stop is None or stamp < stop:
                slot = datetime.fromtimestamp(stamp, zone)
                if slot.date() != day:
                    break
                if matches(schedule, slot):
                    yield (slot if zone else slot.astimezone()).isoformat()
                stamp += 60
        day += timedelta(days=1)


def _next_match(schedule, current, zone, checked=None):
    # Creation starts after the current minute; an existing unchecked slot may be due now.
    start = max(current.timestamp(), checked.timestamp() + 60) if checked else current.timestamp() + 60
    return next(_matching_slots(schedule, start, zone), None)


def next_run(expression, now=None):
    return _next_match(parse_cron(expression), minute(now), now.tzinfo if now else None)


_FINISHED = ("completed", "failed", "cancelled")
_RUNNABLE = ("waiting", "pending", "running", *_FINISHED)


def describe_schedule(row, now=None):
    """Compute display fields without polling, claiming or changing the stored schedule."""
    status = row.get("status", "invalid")
    result = dict(row, status=status, next_run=None, last_status=status if status in _FINISHED else row.get("last_status"))
    if status != "waiting" and (status not in _FINISHED or row.get("one_shot")):
        return result
    current = minute(now)
    try:
        if target := row.get("scheduled_for"):
            if current.timestamp() > datetime.fromisoformat(target).timestamp():
                result.update(status="expired", missed=1, last_missed=target)
            else:
                result["next_run"] = target
        else:
            result["next_run"] = _next_match(parse_cron(row["expression"]), current, now.tzinfo if now else None,
                                             datetime.fromisoformat(row["checked"]))
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        # One unreadable legacy entry should not hide all the other plans.
        result["status"] = "invalid"
    return result


class ScheduledRunStopped(Exception):
    pass


class CronScheduler:
    """Enqueue time and idle delivery are separate and both are durable by default."""

    def __init__(self, store, scope):
        self.records = Records(store, scope, "cron")
        self.temporary = {}

    def add(self, label, expression, payload, one_shot=False, durable=True, now=None, *, expected_next_run=None):
        schedule = parse_cron(expression)
        if not label.strip() or not isinstance(payload, str) or not payload.strip():
            raise ValueError("计划需要名称和任务内容")
        current = minute(now)
        if expected_next_run is not None:
            if expected_next_run != _next_match(schedule, current, now.tzinfo if now else None):
                raise ValueError("预览时间已变化，请核对新的执行时间后再保存。")
            checked = current
        else:
            checked = current - timedelta(minutes=1)
        key = uuid4().hex
        row = {"id": key, "label": label, "expression": expression, "payload": payload,
               "one_shot": one_shot, "durable": durable, "status": "waiting", "last_fired": None,
               "checked": checked.isoformat(), "missed": 0}
        if one_shot and expected_next_run is not None:
            row["scheduled_for"] = expected_next_run
        if durable:
            with self.records.change() as records:
                records[key] = row
        else:
            self.temporary[key] = row
        return row.copy()

    def list(self):
        return [*self.records.load().values(), *[item.copy() for item in self.temporary.values()]]

    def describe(self, now=None):
        return [describe_schedule(row, now) for row in self.list()]

    def remove(self, key):
        if key in self.temporary:
            self.temporary.pop(key)
            return True
        with self.records.change() as records:
            return records.pop(key, None) is not None

    def _save_result(self, row):
        key = row["id"]
        row["last_status"] = row["status"]
        result = {name: row[name] for name in ("status", "last_status", "detail")}
        if row["durable"]:
            with self.records.change() as records:
                if key in records:
                    records[key].update(result)
        elif key in self.temporary:
            self.temporary[key].update(result)

    @staticmethod
    def _check_slot(row, current, zone):
        due = current.isoformat()
        if target := row.get("scheduled_for"):
            # Keep the confirmed instant even after a time zone change. Never
            # silently roll a missed one-shot into tomorrow.
            if row["status"] != "waiting":
                return
            delta = current.timestamp() - datetime.fromisoformat(target).timestamp()
            if delta < 0:
                return
            row["checked"] = due
            if delta > 0:
                row.update(status="expired", missed=1, last_missed=target)
                return
        else:
            previous = datetime.fromisoformat(row["checked"]).timestamp()
            end = current.timestamp()
            if end <= previous:
                return
            schedule = parse_cron(row["expression"])
            start = max(previous + 60, end - 7 * 86400)
            if start < end:
                for slot in _matching_slots(schedule, start, zone, end):
                    row["missed"] += 1
                    row["last_missed"] = slot
            row["checked"] = due
            if not matches(schedule, current):
                return
        held = row["status"] in ("pending", "running") or (row["status"] == "failed" and row.get("one_shot"))
        occurrence_key = f"{row['id']}:{due}"
        last_occurrence = row.get("occurrence_key", f"{row['id']}:{row['last_fired']}")
        if last_occurrence != occurrence_key and not held:
            if row["status"] in _FINISHED:
                row["last_status"] = row["status"]
            row.update(status="pending", last_fired=due, occurrence_key=occurrence_key)

    def enqueue(self, now=None):
        current = minute(now)
        delivered = []
        with self.records.change() as records:
            for row in (*records.values(), *self.temporary.values()):
                if row.get("status") not in _RUNNABLE:
                    continue
                if row["status"] in ("completed", "cancelled") and row.get("one_shot"):
                    continue
                try:
                    self._check_slot(row, current, now.tzinfo if now else None)
                except (KeyError, TypeError, ValueError, OverflowError, OSError):
                    # A corrupt legacy timestamp or expression must not stop the poller.
                    continue
                if row["status"] in ("pending", "failed", "running"):
                    delivered.append(row.copy())
        return delivered

    @staticmethod
    def _label_is_running(label, rows):
        label = label.strip().casefold()
        return any(row.get("status") == "running" and row["label"].strip().casefold() == label for row in rows)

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
