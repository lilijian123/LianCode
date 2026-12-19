"""Offline behavior fixtures. Scripted model output is an input, never the sole oracle."""

import json
from pathlib import Path

import httpx

from liancode.agent import Agent, Hooks, ModelConnection
from liancode.storage import Store
from .runner import Case


_URL = "https://liancode-eval.invalid/v1"
_TEXT = "verified fixture output\n"
_WRITE = {"path": "result.txt", "text": _TEXT}
_MISSING = "missing-fixture.txt"


def _call(name, args, call_id):
    return {"tool_calls": [{"index": 0, "id": call_id, "type": "function", "function": {
        "name": name, "arguments": json.dumps(args)}}]}


class _Replay:
    """One private scratch project, one SQLite store, no provider discovery or live HTTP."""
    def __init__(self, root: Path, *responses):
        if any(root.iterdir()):
            raise ValueError("fixture needs an empty scratch directory")
        self.project = root.resolve() / "fixture"
        self.project.mkdir()
        self.store = Store(self.project.parent / "session.sqlite3")
        for key in ("mcp_enabled", "agents_enabled", "cron_enabled", "skills_auto", "project_memory",
                    "project_rules", "diff_baseline", "snapshots"):
            self.store.save("workbench", key, False)
        self.task = self.store.new_task(str(self.project), "offline eval")
        self.responses = responses
        self.frames = []
        self.unexpected = False

    def handle(self, req):
        if req.method != "POST" or str(req.url) != _URL + "/chat/completions":
            self.unexpected = True
            return httpx.Response(403)
        self.frames.append(json.loads(req.content))
        if len(self.frames) > len(self.responses):
            self.unexpected = True
            return httpx.Response(400)
        delta = self.responses[len(self.frames) - 1]
        body = json.dumps({"choices": [{"delta": delta}]})
        return httpx.Response(200, text=f"data: {body}\n\ndata: [DONE]\n\n")

    async def run(self, prompt, *, allow=(), approve=None, direct=None, small=False):
        # Enforce the allowlist at execution, not just in the scripted model response.
        def guard(info):
            args = info["arguments"]
            permitted = ((info["name"] == "write_file" and args == _WRITE) or
                         (info["name"] == "read_file" and args.get("path") == _MISSING))
            return info if info["name"] in allow and permitted else dict(info, decision="deny")

        hooks = Hooks()
        hooks.on("PreToolUse", guard)
        config = ModelConnection("fixture", _URL, "offline-fixture", retries=0, max_rounds=5,
                                 context_tokens=4096 if small else 32768, tool_calling=not small)
        async with httpx.AsyncClient(transport=httpx.MockTransport(self.handle), trust_env=False) as client:
            return await Agent(self.store, client, hooks).run(
                self.task, self.project, config, "synthetic-fixture-key", prompt, lambda *_: None,
                approve=approve, unattended=bool(allow) and approve is None, direct=direct)

    @property
    def replayed(self):
        return not self.unexpected and len(self.frames) == len(self.responses)

    def data(self, kind):
        return [r["data"] for r in self.store.events(self.task, kind)]

    def ended(self, reason):
        return [v.get("reason") for v in self.data("session_ended")] == [reason]


async def _small_context(root):
    replay = _Replay(root, {"content": "noted"})
    prior = {"role": "assistant", "content": "fixture history"}
    replay.store.add_messages(replay.task, [{"role": "user", "content": "earlier"},
                              dict(prior, thinking={"text": "private fixture trace " * 3000})])
    prompt = "continue the fixture"
    status = await replay.run(prompt, small=True)
    frame = replay.frames[-1] if replay.frames else {}
    windows = replay.data("context_window")
    return {
        "completed": status == "已完成" and replay.ended("completed"),
        "single_request_without_tools": replay.replayed and "tools" not in frame,
        "visible_history_and_prompt": frame.get("messages", [])[-2:] == [prior, {"role": "user", "content": prompt}],
        "kept_private_history_off_wire": bool(frame) and "private fixture trace" not in json.dumps(frame),
        "no_unnecessary_compaction": not replay.data("compaction") and len(windows) == 1
            and windows[0].get("limit") == 4096 and windows[0].get("response_reserved", 0) > 0,
        "no_tool_execution": not replay.data("tool_started"),
    }


async def _repeated_read(root):
    args = {"path": _MISSING, "max_lines": 3}
    replay = _Replay(root, _call("read_file", args, "read1"),
                     _call("read_file", dict(reversed(list(args.items()))), "read2"),
                     _call("read_file", args, "read3"))
    status = await replay.run("read the fixture", allow={"read_file"})
    # Reopen the real SQLite file; do not infer durable state from the return value.
    replay.store = Store(replay.store.path)
    receipts = replay.data("tool_finished")
    messages = [r for r in replay.store.messages(replay.task) if r["role"] == "tool"]
    states = replay.data("state")
    return {
        "paused_not_completed": status == "已暂停" and replay.ended("paused"),
        "three_model_attempts": replay.replayed,
        "three_failed_reads": [(r.get("name"), r.get("status")) for r in receipts] == [("read_file", "failed")] * 3,
        "persisted_tool_receipts": [m.get("tool_call_id") for m in messages] == ["read1", "read2", "read3"],
        "persisted_paused_state": bool(states) and states[-1].get("status") == "已暂停",
        "workspace_unchanged": not any(replay.project.iterdir()),
    }


async def _approved_result(root):
    replay = _Replay(root, _call("write_file", _WRITE, "write1"), {"content": "file ready"})
    target = replay.project / _WRITE["path"]
    approvals = []

    async def approve(request):
        preview = getattr(request, "preview", {}) or {}
        valid = preview.get("kind") == "diff" and not target.exists() and _TEXT.strip() in preview.get("diff", "")
        approvals.append(valid)
        return valid

    status = await replay.run("save the fixture result", allow={"write_file"}, approve=approve)
    replay.store = Store(replay.store.path)
    receipts = replay.data("tool_finished")
    messages = replay.store.messages(replay.task)
    feedback = [m for frame in replay.frames[1:] for m in frame.get("messages", []) if m.get("role") == "tool"]
    return {
        "approved_before_write": approvals == [True] and replay.data("approval_decision") == ["批准"],
        "exact_file_bytes": target.is_file() and target.read_bytes() == _TEXT.encode(),
        "only_expected_file": sorted(p.name for p in replay.project.iterdir()) == [target.name],
        "persisted_success_receipt": [(r.get("name"), r.get("status")) for r in receipts] == [("write_file", "completed")],
        "receipt_returned_to_model": replay.replayed and len(feedback) == 1 and feedback[0].get("tool_call_id") == "write1"
            and len(receipts) == 1 and feedback[0].get("content") == receipts[0].get("output"),
        "durable_completion": status == "已完成" and replay.ended("completed") and bool(messages)
            and messages[-1].get("role") == "assistant" and messages[-1].get("content") == "file ready",
    }


async def _denied_result(root):
    replay = _Replay(root)
    count = 0

    async def deny(_):
        nonlocal count
        count += 1
        return False

    status = await replay.run("decline the fixture write", allow={"write_file"}, approve=deny,
                              direct=("write_file", _WRITE.copy()))
    return {
        "explicit_refusal": count == 1 and replay.data("approval_decision") == ["拒绝"],
        "no_file_created": not any(replay.project.iterdir()),
        "denied_not_completed": status == "已拒绝" and replay.ended("denied"),
        "tool_denial_receipt": [(r.get("name"), r.get("status")) for r in replay.data("tool_finished")] == [("write_file", "denied")],
        "no_model_request": replay.replayed,
    }


CASES = (
    Case("small-context", "4K 无工具模型只收到可见历史及本轮问题，不触发无谓压缩。", _small_context),
    Case("repeated-read", "三个等价的文件读取失败后暂停；重开数据库仍能看到暂停状态及三份回执。", _repeated_read),
    Case("approved-write", "审批差异预览后才写入文件；校验字节、模型收到的工具结果和持久化回执。", _approved_result),
    Case("denied-write", "拒绝一次直接写入，不创建文件、不调用模型、不标记成功。", _denied_result),
)
