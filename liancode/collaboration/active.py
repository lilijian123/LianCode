"""Live desktop work owned by a session and cancelled through its asyncio task."""

import asyncio
from contextvars import ContextVar
from time import time_ns
from uuid import uuid4


current_work = ContextVar("current_work", default=None)
LOG_LIMIT = 12_000


class WorkStopped(RuntimeError):
    pass


class ActiveItem:
    def __init__(self, store, scope, kind, label, action):
        self.store, self.scope = store, scope
        self.id = uuid4().hex
        self.kind, self.label, self.action = kind, label[:160], action[:200]
        self.started_ms = time_ns() // 1_000_000
        self.log = ""
        self.status = "running"
        self.truncated = False
        self.timer = None
        self.worker = None

    def snapshot(self):
        return {key: getattr(self, key) for key in
                ("id", "kind", "label", "action", "started_ms", "log", "status", "truncated")}

    def publish(self):
        if self.timer:
            self.timer.cancel()
            self.timer = None
        self.store.event(self.scope, None, "background_work_changed", {"id": self.id})

    def write(self, text):
        if text:
            log = self.log + text
            self.truncated = self.truncated or len(log) > LOG_LIMIT
            self.log = log[-LOG_LIMIT:]
            if not self.timer:
                self.timer = asyncio.get_running_loop().call_later(.25, self.publish)

    def phase(self, action):
        self.action = action[:200]
        self.publish()

    def tool_event(self, kind, data):
        if kind == "tool_started":
            self.phase(data["name"])
            self.write(f"\n› {data['name']}\n")
        elif kind == "tool_output":
            self.write(data["text"])
        elif kind == "tool_finished":
            self.write(f"\n{data['name']} · {data['status']}\n")
            if data.get("output"):
                self.write(data["output"])
            self.phase("继续处理")


def record_work_text(kind, value):
    if kind == "text" and (item := current_work.get()):
        item.write(value)


class ActiveWork:
    def __init__(self, store):
        self.store = store
        self.items = {}

    def snapshot(self, scope):
        return [item.snapshot() for (owner, _), item in self.items.items() if owner == scope]

    def stop(self, scope, identifier):
        item = self.items.get((scope, identifier))
        if not item or item.status != "running" or not item.worker.cancel():
            return False
        item.status = "stopping"
        item.publish()
        return True

    async def run(self, scope, kind, label, action, execute):
        item = ActiveItem(self.store, scope, kind, label, action)

        async def owned():
            token = current_work.set(item)
            try:
                return await execute()
            finally:
                current_work.reset(token)

        key = scope, item.id
        self.items[key] = item
        status = "failed"
        try:
            item.publish()
            item.worker = asyncio.create_task(owned())
            result = await item.worker
            status = "completed"
            if not item.log:
                item.write(str(result) if result is not None else "")
            return result
        except asyncio.CancelledError:
            status = "stopped"
            if asyncio.current_task().cancelling():
                raise
            raise WorkStopped("用户已终止后台任务") from None
        except Exception as error:
            item.write(f"\n{error}")
            raise
        finally:
            self.items.pop(key)
            if item.timer:
                item.timer.cancel()
            self.store.event(scope, None, "background_work_finished", dict(item.snapshot(), status=status))
