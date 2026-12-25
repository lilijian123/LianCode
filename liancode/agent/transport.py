"""Authenticated JSON Lines session requests on the IPv4 loopback interface."""

import asyncio
import errno
import json
import os
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager, suppress
from contextvars import Context
from hashlib import sha256
from pathlib import Path
from secrets import compare_digest, token_urlsafe
from time import monotonic
from typing import NotRequired, TypedDict

from ..storage import Store
from ..tools.permissions import ApprovalChoice, ApprovalFeedback, ReusableApprovalPrompt

Dispatch = Callable[
    [int, str, Callable[[str, object], None], Callable[[str], Awaitable[bool | ApprovalChoice | ApprovalFeedback]]],
    Awaitable[str]
]


class SessionWriterActive(RuntimeError):
    """The store already has a session writer."""


@contextmanager
def exclusive_session_writer(store_path: Path) -> Iterator[None]:
    store_path = store_path.resolve()
    lock_path = store_path.with_name(store_path.name + ".session.lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+b") as lock:
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            if error.errno not in (errno.EACCES, errno.EAGAIN):
                raise
            raise SessionWriterActive("another session writer is active") from error
        try:
            yield
        finally:
            if os.name == "nt":
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


class Approval(TypedDict):
    approval_id: str
    description: str
    can_reuse: NotRequired[bool]
    reuse_label: NotRequired[str]
    preview: NotRequired[dict]


class LocalSessionServer:
    """Dispatch returns the run status and emits values the Agent has yet to persist."""

    def __init__(self, store: Store, token: str, dispatch: Dispatch):
        if not token or not token.isascii():
            raise ValueError("session token must be nonempty ASCII")
        self.store = store
        self._token = token
        self._dispatch = dispatch
        self._runs: dict[int, asyncio.Task[str]] = {}
        self._approvals: dict[int, tuple[Approval, asyncio.Future[bool | ApprovalChoice | ApprovalFeedback]]] = {}
        self._subscribers: dict[int | None, set[asyncio.Event]] = {}
        self.on_branch = None
        store.event_changed = self._notify

    async def start(self, port: int = 0) -> asyncio.Server:
        return await asyncio.start_server(self._connection, "127.0.0.1", port, limit=8 * 1024 * 1024)

    async def _connection(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        authenticated = False
        try:
            while line := await reader.readline():
                try:
                    request = json.loads(line)
                except ValueError:
                    request = None
                if not authenticated:
                    token = request.get("token") if isinstance(request, dict) and request.get("op") == "auth" else None
                    authenticated = isinstance(token, str) and token.isascii() and compare_digest(self._token, token)
                    response = {"ok": True} if authenticated else {"ok": False, "error": "unauthorized"}
                elif isinstance(request, dict) and request.get("op") == "subscribe":
                    await self._subscribe(request, reader, writer)
                    break
                elif isinstance(request, dict):
                    response = await self._respond(request)
                else:
                    response = {"ok": False, "error": "invalid_request"}
                writer.write(json.dumps(response).encode() + b"\n")
                await writer.drain()
                if not authenticated:
                    break
        except (ConnectionError, ValueError):
            pass
        finally:
            writer.close()
            with suppress(ConnectionError):
                await writer.wait_closed()

    def _notify(self, task):
        for changed in self._subscribers.get(task, ()):
            changed.set()

    async def _subscribe(self, request, reader, writer):
        task, after = request.get("task"), request.get("last_seq", 0)
        if ((task is not None and (type(task) is not int or not 0 < task < 2**53))
                or type(after) is not int or not 0 <= after < 2**53):
            writer.write(b'{"ok":false,"error":"invalid_request"}\n')
            await writer.drain()
            return

        changed = asyncio.Event()
        subscribers = self._subscribers.setdefault(task, set())
        subscribers.add(changed)
        message_cursor = None
        try:
            while not reader.at_eof():
                changed.clear()
                if task is None:
                    frame = {"ok": True}
                else:
                    events = self.store.event_records(task, after)
                    frame = {"ok": True, "from_seq": after, "events": events}
                    if message_cursor is not None and events and all(
                        row["kind"] in ("text", "reasoning_delta", "tool_output") for row in events
                    ):
                        after = frame["event_seq"] = events[-1]["seq"]
                    else:
                        snapshot = await self._respond({"op": "snapshot", "task": task,
                                                        "messages_after": message_cursor or 0})
                        if snapshot["ok"]:
                            frame["snapshot"] = snapshot
                            if message_cursor is not None:
                                frame["messages_after"] = message_cursor
                            ids = snapshot["message_ids"]
                            message_cursor = ids[-1] if ids else message_cursor or 0
                            after = snapshot["event_seq"]
                        else:
                            frame = snapshot
                writer.write(json.dumps(frame).encode() + b"\n")
                await writer.drain()
                if not frame["ok"]:
                    return
                while not reader.at_eof():
                    try:
                        await asyncio.wait_for(changed.wait(), 4)
                        break
                    except TimeoutError:
                        writer.write(b'{"ok":true,"heartbeat":true}\n')
                        await writer.drain()
        finally:
            subscribers.remove(changed)
            if not subscribers:
                del self._subscribers[task]

    async def _respond(self, request):
        return self._request(request)

    def _submission_hash(self, prompt, request):
        return sha256(prompt.encode()).hexdigest()

    def _submission_busy(self, task, details):
        return task in self._runs

    def _branch(self, task, anchor, mode, prompt):
        branch, prompt = self.store.branch_task(task, anchor, mode, prompt)
        if self.on_branch:
            branch = self.on_branch(task, branch)
        self.store.event(branch["id"], None, "branch_created", {"source": task, "message": anchor, "mode": mode})
        return {"ok": True, "task": branch, "prompt": prompt}

    def steering(self, task):
        def read(consume=False):
            if not consume:
                return [item for item in self.store.session_inputs(task) if item["kind"] == "steer"]
            applied = self.store.apply_steering(task)
            for item, _ in applied:
                self.store.event(task, None, "session_input_applied", {"id": item["id"], "kind": "steer"})
            return [message for _, message in applied]
        return read

    def _submit_input(self, task, item):
        return self._request({"op": "submit", "task": task, "prompt": item["prompt"], "request_id": item["id"]})

    def _start_next(self, task):
        inputs = self.store.session_inputs(task)
        next_input = next((item for item in inputs if item["kind"] == "queue"), None)
        if next_input is None:
            return {"ok": True, "started": False}
        result = Context().run(self._submit_input, task, next_input)
        if not result["ok"]:
            return result
        self.store.save("session_inputs", str(task), [item for item in inputs if item["id"] != next_input["id"]])
        self.store.event(task, None, "session_input_applied", {"id": next_input["id"], "kind": "queue"})
        return {"ok": True, "started": True}

    def _request(self, request, *, input_permission=None):
        operation = request.get("op")
        if operation == "ping":
            return {"ok": True}
        if operation == "list_tasks":
            return {"ok": True, "tasks": self.store.task_catalog()}
        if operation not in ("submit", "snapshot", "events", "stop", "approve",
                             "branch", "queue", "steer", "queue_next", "read_project_file"):
            return {"ok": False, "error": "unknown_operation"}
        task = request.get("task")
        if type(task) is not int or not 0 < task < 2**53:
            return {"ok": False, "error": "invalid_request"}
        details = self.store.task_details(task)
        if details is None:
            return {"ok": False, "error": "task_not_found"}

        active = self._runs.get(task)
        pending = self._approvals.get(task)
        if operation == "snapshot":
            after = request.get("messages_after", 0)
            if type(after) is not int or not 0 <= after < 2**53:
                return {"ok": False, "error": "invalid_request"}
            records = self.store.message_records(task, after)
            messages = []
            for _, body in records:
                if "thinking" in body:
                    thinking = body["thinking"]
                    body = dict(body, thinking={key: thinking[key] for key in ("text", "elapsed_ms") if key in thinking})
                messages.append(body)
            return {"ok": True, "task": details, "active": active is not None,
                    "event_seq": self.store.event_cursor(task), "messages": messages,
                    "message_ids": [key for key, _ in records],
                    "inputs": self.store.session_inputs(task),
                    "approval": pending[0] if pending and not pending[1].done() else None}
        if operation == "branch":
            anchor, mode, prompt = request.get("message_id"), request.get("mode"), request.get("prompt")
            if (type(anchor) is not int or anchor <= 0 or mode not in ("fork", "regenerate", "edit")
                    or mode == "edit" and (not isinstance(prompt, str) or not prompt.strip())):
                return {"ok": False, "error": "invalid_request"}
            if active is not None:
                return {"ok": False, "error": "task_busy"}
            try:
                return self._branch(task, anchor, mode, prompt.strip() if mode == "edit" else None)
            except ValueError as error:
                return {"ok": False, "error": str(error)}
        if operation == "read_project_file":
            name = request.get("path")
            if not isinstance(name, str) or not name or Path(name).is_absolute():
                return {"ok": False, "error": "invalid_request"}
            root = Path(details["project"]).resolve()
            try:
                path = (root / name).resolve()
                if not path.is_relative_to(root) or {".git", ".harness"} & set(path.relative_to(root).parts):
                    return {"ok": False, "error": "文件超出工作区"}
                with path.open(encoding="utf-8") as source:
                    text = source.read(60001)
                return {"ok": True, "path": path.relative_to(root).as_posix(),
                        "content": text[:60000], "truncated": len(text) > 60000}
            except (OSError, ValueError):
                return {"ok": False, "error": "工作区文件不存在或无法作为 UTF-8 文本打开"}
        if operation in ("queue", "steer"):
            prompt = request.get("prompt")
            if not isinstance(prompt, str) or not prompt.strip():
                return {"ok": False, "error": "invalid_request"}
            item = {"id": token_urlsafe(), "kind": operation, "prompt": prompt}
            if "permission_mode" in request:
                if input_permission is None:
                    return {"ok": False, "error": "invalid_request"}
                item["permission_mode"] = input_permission
            if active is None:
                return Context().run(self._submit_input, task, item)
            item["prompt"] = prompt.strip()
            inputs = self.store.session_inputs(task)
            self.store.save("session_inputs", str(task), [*inputs, item])
            self.store.event(task, None, "session_input_pending", {"id": item["id"], "kind": operation})
            return {"ok": True}
        if operation == "queue_next":
            if active is not None:
                return {"ok": False, "error": "task_busy"}
            return self._start_next(task)
        if operation == "events":
            after = request.get("after", 0)
            if type(after) is not int or not 0 <= after < 2**53:
                return {"ok": False, "error": "invalid_request"}
            return {"ok": True, "events": self.store.event_records(task, after)}
        if operation == "stop":
            stopped = active is not None and not active.cancelling() and active.cancel()
            return {"ok": True, "stopped": stopped}
        if operation == "approve":
            approval_id, allow = request.get("approval_id"), request.get("allow")
            reuse = request.get("reuse", False)
            if not isinstance(approval_id, str) or type(allow) is not bool or type(reuse) is not bool:
                return {"ok": False, "error": "invalid_request"}
            feedback = request.get("feedback")
            if "feedback" in request and (not isinstance(feedback, str) or not feedback.strip()
                                          or len(feedback) > 500 or "\n" in feedback or "\r" in feedback
                                          or allow or reuse):
                return {"ok": False, "error": "invalid_request"}
            if pending is None or pending[0]["approval_id"] != approval_id or pending[1].done():
                return {"ok": False, "error": "approval_not_pending"}
            if reuse and (not allow or not pending[0].get("can_reuse")):
                return {"ok": False, "error": "invalid_request"}
            record = {"approval_id": approval_id, "allow": allow}
            if reuse:
                record["reuse"] = True
            if feedback:
                record["feedback"] = feedback.strip()
            self.store.event(task, None, "transport_approval_decided", record)
            answer = ApprovalFeedback(record["feedback"]) if feedback else ApprovalChoice.REUSE if reuse else allow
            pending[1].set_result(answer)
            return {"ok": True}

        prompt, request_id = request.get("prompt"), request.get("request_id")
        if not isinstance(prompt, str) or not prompt.strip() or not isinstance(request_id, str) or not request_id.strip():
            return {"ok": False, "error": "invalid_request"}
        try:
            prompt_hash = self._submission_hash(prompt, request)
            request_id.encode()
        except UnicodeEncodeError:
            return {"ok": False, "error": "invalid_request"}
        receipt = self.store.register_submission(task, request_id, prompt_hash, active=self._submission_busy(task, details))
        if receipt == "duplicate":
            return {"ok": True, "duplicate": True}
        if receipt != "accepted":
            return {"ok": False, "error": receipt}
        running = asyncio.create_task(self._run(task, prompt))
        self._runs[task] = running
        started = monotonic()
        running.add_done_callback(lambda completed: self._finish(task, request_id, completed, started))
        return {"ok": True, "duplicate": False}

    async def _run(self, task: int, prompt: str) -> str:
        def emit(kind: str, data: object):
            self.store.event(task, None, kind, data)

        async def approve(description: str) -> bool | ApprovalChoice | ApprovalFeedback:
            approval: Approval = {"approval_id": token_urlsafe(), "description": description}
            if preview := getattr(description, "preview", None):
                approval["preview"] = preview
            if isinstance(description, ReusableApprovalPrompt):
                approval["can_reuse"] = True
                if label := getattr(description, "reuse_label", ""):
                    approval["reuse_label"] = label
            answer = asyncio.get_running_loop().create_future()
            self.store.event(task, None, "transport_approval_requested", approval)
            self._approvals[task] = approval, answer
            try:
                return await answer
            finally:
                self._approvals.pop(task)

        return await self._dispatch(task, prompt, emit, approve)

    def _finish(self, task: int, request_id: str, completed: asyncio.Task[str], started: float):
        self._runs.pop(task)
        if completed.cancelled():
            status = "已停止"
        elif completed.exception() is not None:
            status = "失败"
        else:
            status = completed.result()
        self.store.event(task, None, "transport_finished", {"request_id": request_id, "status": status})
        self._finished_notice(task, status, monotonic() - started)
        self._finish_inputs(task, status)

    def _finished_notice(self, task, status, elapsed):
        pass

    def _finish_inputs(self, task, status):
        inputs = self.store.session_inputs(task)
        if any(item["kind"] == "steer" for item in inputs):
            self.store.save("session_inputs", str(task), [dict(item, kind="queue") for item in inputs])
            self.store.event(task, None, "session_input_waiting", {})
        if status == "已完成" and inputs:
            self._start_next(task)
