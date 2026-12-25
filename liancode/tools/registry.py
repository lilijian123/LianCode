import asyncio
import difflib
import hashlib
import os
import re
from contextlib import suppress
from copy import deepcopy
from dataclasses import dataclass, field
from fnmatch import fnmatch
from functools import partial
from io import StringIO
from itertools import islice
from pathlib import PureWindowsPath
from threading import Event
from time import monotonic
from typing import Awaitable, Callable, Literal
from uuid import uuid4

from jsonschema import Draft202012Validator, ValidationError

from ..memory.project import MEMORY_KINDS, memory_excerpt, prepare_project_memory, read_project_memories, save_project_memory
from .classifier import classify_action
from .coding import NoTestRunner, detect_tests, fetch_url, run_probe, web_search
from .git import GIT_TOOLS, inspect_git
from .office import OFFICE_SUFFIXES, OFFICE_TOOLS, create_office, office_amount, office_outline, office_path, office_text
from .permissions import (
    ApprovalChoice, ApprovalFeedback, ApprovalPrompt, PermissionDenied, PermissionMode, PermissionPolicy,
    PermissionRule, ReusableApprovalPrompt,
    TestApprovalPrompt,
)
from .shell import command
from .workspace import EXCLUDED, project_files


BUILTINS = {
    "list_files": ("列出项目内目录", {"path": "目录相对路径"}, False),
    "find_files": ("按 glob 查找项目文件", {"path": "目录相对路径", "pattern": "glob，例如 **/*.py"}, False),
    "search": ("在目录下查找包含关键词的行", {"path": "目录相对路径", "query": "搜索词",
                                           "pattern": {"type": "string", "default": "*"}}, False),
    "read_file": ("分页读取 UTF-8 文件或 .docx/.pptx 正文，输出含行号和续读位置", {
        "path": "文件相对路径", "start_line": {"type": "integer", "minimum": 1, "default": 1},
        "max_lines": {"type": "integer", "minimum": 1, "maximum": 500, "default": 200},
    }, False),
    "edit_file": ("精确替换文件内唯一匹配的文本，修改前先读取目标", {
        "path": "文件相对路径", "old_text": {"type": "string", "minLength": 1},
        "new_text": "替换后的内容，可为空",
    }, True),
    "write_file": ("创建或替换 UTF-8 文本文件", {"path": "文件相对路径", "text": "完整文件内容"}, True),
    "run_command": ("运行命令，可用于构建和测试", {"command": "完整命令", "path": "工作目录相对路径"}, True),
    "run_tests": ("path 为目录时运行项目测试。无测试时 path 指向文件，probe 用临时 Python 检验实际行为。", {
        "path": {"type": "string", "default": "."},
        "probe": {"type": ["object", "null"], "default": None, "required": ["code", "expected"],
                  "properties": {
                      "code": {"type": "string", "minLength": 1,
                               "description": "在文件所在目录执行，target 为文件名。调用程序或函数并打印实际值。"},
                      "expected": {"type": "string", "minLength": 1, "description": "预期输出，忽略末尾换行"},
                  }, "additionalProperties": False},
    }, True),
    "web_search": ("通过配置的 SearXNG 搜索公开网页", {
        "query": {"type": "string", "minLength": 1}, "limit": {"type": "integer", "minimum": 1, "maximum": 15, "default": 5},
    }, False),
    "fetch_url": ("读取 HTTP(S) 网页并转换为 Markdown", {"url": "网页 URL"}, False),
    "suggest_memory": ("提交一条供用户审批的项目决策、坑点或偏好", {
        "kind": {"type": "string", "enum": list(MEMORY_KINDS), "default": "preference"},
        "title": {"type": "string", "maxLength": 100, "default": ""},
        "text": {"type": "string", "maxLength": 4000, "description": "已确认的约定摘要"},
    }, True),
    "search_memory": ("在当前项目的长期记忆中检索约定与经验", {"query": "搜索词"}, False),
    **GIT_TOOLS,
    **OFFICE_TOOLS,
}

BUILTIN_ACTIONS = {
    "list_files": "read",
    "find_files": "read",
    "search": "read",
    "read_file": "read",
    "edit_file": "write",
    "write_file": "write",
    "run_command": "command",
    "run_tests": "command",
    "web_search": "read",
    "fetch_url": "read",
    "suggest_memory": "write",
    "search_memory": "read",
    **dict.fromkeys(GIT_TOOLS, "read"),
    **dict.fromkeys(OFFICE_TOOLS, "write"),
}

FILE_WRITES = frozenset({"edit_file", "write_file", *OFFICE_TOOLS})
CODE_SUFFIXES = frozenset(".py .pyw .js .mjs .cjs .ts .tsx .jsx .vue .html .css .java .kt .go .rs .c .cc .cpp .h .hpp "
                          ".cs .swift .rb .php .lua .sh .ps1 .bat .cmd .sql .jl".split())

ASSIST_EXCLUDED_PATHS = EXCLUDED | {".harness", ".liancode"}


def _file_diff(name, old, new, *, create=False):
    previous = "/dev/null" if create else f"a/{name}"
    lines = difflib.unified_diff(old[:65536].splitlines(), new[:65536].splitlines(),
                                 fromfile=previous, tofile=f"b/{name}", lineterm="")
    result = "\n".join(lines)
    if max(len(old), len(new), len(result)) > 8000:
        return result[:8000] + "\n[仅显示预览片段]"
    return result or ("内容相同" if old == new else "行尾或换行符发生变化")


def schema(name, title, fields):
    properties = {key: {"type": "string", "description": label} if isinstance(label, str) else label
                  for key, label in fields.items()}
    return {"type": "function", "function": {
        "name": name, "description": title,
        "parameters": {"type": "object",
                       "properties": properties,
                       "required": [key for key, prop in properties.items() if "default" not in prop],
                       "additionalProperties": False},
    }}


def _same_arguments(original, updated):
    # Python considers True and 1 equal, but JSON Schema checks their types.
    if type(original) is not type(updated):
        return False
    if isinstance(original, dict):
        return original.keys() == updated.keys() and all(
            _same_arguments(value, updated[key]) for key, value in original.items())
    if isinstance(original, list):
        return len(original) == len(updated) and all(
            _same_arguments(left, right) for left, right in zip(original, updated))
    return original == updated


@dataclass
class CompletionIssue:
    status: str
    output: str
    test_failed: bool = False


@dataclass
class ToolOutcome:
    output: str
    status: Literal["completed", "failed", "denied", "cancelled", "paused"]
    error_digest: bytes | None = None
    resource: str | None = None
    exit_code: int | None = None


class ApprovalDenied(Exception):
    def __init__(self, reason="用户拒绝了本次操作", answer=None):
        if isinstance(answer, ApprovalFeedback):
            reason += f"。用户的修改意见：{answer.text}"
        super().__init__(reason)


@dataclass
class RegisteredTool:
    spec: dict
    source: str
    approval: bool
    execute: Callable[[dict], Awaitable[str | ToolOutcome]] | None
    validate: bool | Callable[[dict], None] = True
    action: Literal["read", "write", "command", "remote"] | None = None
    approval_preview: Callable[[dict], str] | None = None
    name: str = field(init=False)

    def __post_init__(self):
        self.name = self.spec["function"]["name"]


class Tools:
    def __init__(self, project, approve, event, store=None, disabled=(), before_change=None, hooks=None, *,
                 permission_mode: PermissionMode = "ask", http_client=None):
        self.project = project
        self.approve = approve
        self.event = event
        self.store = store
        self.disabled = set(disabled)
        self.before_change = before_change
        self.hooks = hooks
        self.permission_mode = permission_mode
        self.http_client = http_client
        self.policy = PermissionPolicy(lambda: store.settings(f"permissions:{project}")) if store else PermissionPolicy()
        self._request_approvals: set[tuple[str, str, str, str]] = set()
        self._completion_results = {}
        self.pending_checks = set()
        self.entries = {}
        for name, (title, fields, approval) in BUILTINS.items():
            self.entries[name] = RegisteredTool(schema(name, title, fields), "内置", approval, None,
                                                action=BUILTIN_ACTIONS[name])
        self._builtins = self.entries.copy()

    def add(self, spec, source, approval, execute, validate=True, *, action=None, approval_preview=None):
        entry = RegisteredTool(spec, source, approval, execute, validate, action, approval_preview)
        self.entries[entry.name] = entry

    def schemas(self, allowed=None):
        return [entry.spec for name, entry in self.entries.items()
                if name not in self.disabled and (allowed is None or name in allowed)]

    def catalog(self):
        return [dict(entry.spec["function"], source=entry.source, approval=entry.approval)
                for entry in self.entries.values()]

    def path(self, value):
        path = (self.project / value).resolve()
        if not path.is_relative_to(self.project):
            raise ValueError("路径位于项目目录外")
        return path

    def completion_issue(self):
        failed_test = None
        for (kind, path), (name, status) in self._completion_results.items():
            if kind == "unavailable":
                if not self.pending_checks:
                    failed_test = CompletionIssue("failed", "run_tests 没有找到测试入口。")
                continue
            if name == "run_tests" and status == "failed":
                failed_test = CompletionIssue(status, f"run_tests 验证失败，目标 {path.relative_to(self.project)}。", True)
                continue
            if status != "completed":
                return CompletionIssue(status, f"{name} 未完成，请查看工具详情。")
            if kind == "file" and not path.is_file():
                return CompletionIssue("failed", f"{name} 的输出文件不存在：{path.relative_to(self.project)}")
        return failed_test

    async def invoke(self, name, arguments, allowed=None, call_id=None, *, actor="agent", return_outcome=False):
        reference = uuid4().hex
        started = monotonic()
        entry = self.entries.get(name)
        name = entry.name if entry else name
        info = {"id": reference, "call_id": call_id, "name": name, "source": entry.source if entry else "未知"}
        self.event("tool_started", dict(info, arguments=arguments))
        status = "completed"
        result = ""
        verify = False
        missing_runner = False
        exit_code = None
        try:
            if not entry or name in self.disabled or (allowed is not None and name not in allowed):
                raise ValueError("工具不可用或未授权")
            validate = entry.validate
            defaults = {}
            if validate is True:
                parameters = entry.spec["function"]["parameters"]
                validate = Draft202012Validator(parameters).validate
                defaults = {key: prop["default"] for key, prop in parameters["properties"].items()
                            if "default" in prop}
            if validate:
                validate(arguments)
            if entry.validate is True:
                arguments = {**defaults, **arguments}
            verify = self._builtins.get(name) is entry and (name in FILE_WRITES or name == "run_tests")
            if self.hooks:
                arguments = deepcopy(arguments)
                updated = await self.hooks.dispatch("PreToolUse", dict(info, arguments=deepcopy(arguments)))
                if isinstance(updated, dict) and updated.get("decision") == "deny":
                    raise PermissionDenied("PreToolUse 已拒绝本次操作")
                if not isinstance(updated, dict) or not isinstance(updated.get("arguments"), dict):
                    raise ValidationError("PreToolUse 应返回包含参数对象的记录")
                replacement = updated["arguments"]
                if not _same_arguments(arguments, replacement):
                    if validate:
                        validate(replacement)
                    arguments = deepcopy({**defaults, **replacement})
            if entry.action is None:
                # Legacy registrations with their own approval continue through the existing policy.
                self.policy.refresh()
                needs_approval = self.policy.check(name, arguments, entry.approval) and not entry.approval
                if needs_approval:
                    path = self.path(arguments["path"]) if "path" in arguments else self.project
                    answer = await self.approve(f"运行工具 {name}\n{path}") if self.approve is not None else False
                    if not answer:
                        raise ApprovalDenied(answer=answer)
                run = partial(entry.execute, arguments)
            else:
                run = await self._authorize(entry, arguments, actor, info)
            outcome = await run()
            if isinstance(outcome, ToolOutcome):
                status, result = outcome.status, outcome.output
                exit_code = outcome.exit_code
            else:
                result = outcome
        except NoTestRunner as error:
            status, result = "failed", str(error)
            missing_runner = True
        except (ApprovalDenied, PermissionDenied) as error:
            status, result = "denied", str(error)
        except asyncio.CancelledError:
            status = "cancelled"
            raise
        except ValidationError as error:
            status, result = "failed", f"工具参数无效：{error.message}"
        except Exception as error:
            status, result = "failed", f"工具失败：{error}"
        finally:
            report = dict(info, status=status, output=result, duration_ms=round((monotonic() - started) * 1000))
            try:
                if self.hooks:
                    updated = await self.hooks.dispatch("PostToolUse", report.copy())
                    if not isinstance(updated, dict) or not isinstance(updated.get("output"), str):
                        raise TypeError("PostToolUse 应返回包含文本输出的记录")
                    report["output"] = updated["output"]
            except Exception as error:
                self.event("hook_error", {"hook": "PostToolUse", "name": name, "error": type(error).__name__})
            finally:
                self.event("tool_finished", dict(report, arguments=arguments))
        if verify:
            resource = info.get("resource", arguments["path"])
            target = self.project / resource
            if name in FILE_WRITES:
                kind = "file"
                if status == "completed" and target.suffix.lower() in CODE_SUFFIXES:
                    self.pending_checks.add(target)
            else:
                kind = "behavior" if arguments.get("probe") else "project"
                covered = (self.pending_checks & {target} if kind == "behavior" else
                           {p for p in self.pending_checks if p.is_relative_to(target)})
                if status == "completed":
                    self.pending_checks.difference_update(covered)
                    # Discovery without a test entry is not a failed suite. Only clear that discovery.
                    for directory in (target, *target.parents):
                        self._completion_results.pop(("unavailable", directory), None)
                self.event("verification", {"tool_id": reference, "kind": kind, "target": resource,
                                            "status": "unavailable" if missing_runner else status, "exit_code": exit_code,
                                            "files": sorted(p.relative_to(self.project).as_posix() for p in covered)})
                if missing_runner:
                    kind = "unavailable"
            self._completion_results[kind, target] = name, status
        result = report["output"]
        error_digest = None
        if len(result) > 12_000:
            # Each truncated result gets a unique receipt link even when the underlying error repeats.
            if return_outcome and status != "completed":
                error_digest = hashlib.sha256(result.encode("utf-8", errors="surrogatepass")).digest()
            result = result[:9_000] + f"\n[输出过长，完整工具结果 {reference}]\n" + result[-3_000:]
        return ToolOutcome(result, status, error_digest, info.get("resource"), exit_code) if return_outcome else result

    async def _authorize(self, entry, arguments, actor, info):
        # Keep the approved arguments private to this invocation across the await.
        arguments = deepcopy(arguments)
        name = entry.name
        classification = classify_action(entry.action, command=arguments.get("command", ""))
        permission = dict(info, actor=actor, action=entry.action, classification=classification,
                          decision="blocked", reason="invalid_resource")
        try:
            builtin = self._builtins.get(name) is entry
            if builtin and name in OFFICE_TOOLS:
                path = office_path(self.project, arguments["path"], create=name)
            elif builtin and name == "read_file" and PureWindowsPath(arguments["path"]).suffix.lower() in OFFICE_SUFFIXES:
                path = office_path(self.project, arguments["path"])
            elif entry.action == "remote":
                path = None
            else:
                path = self.path(arguments["path"]) if "path" in arguments else self.project
            grants = ()
            if builtin or (name == "todo_write" and entry.source == "任务规划"):
                grants = (PermissionRule("allow", tool=name, action=entry.action, resource=self.project),)
            scope = None
            tests = builtin and name == "run_tests"
            if builtin and (name in FILE_WRITES or name in ("read_file", "run_tests", "run_command")):
                info["resource"] = str(path.relative_to(self.project))
            file_approval = builtin and name in FILE_WRITES and classification == "require-approval"
            if file_approval:
                permission["resource"] = info["resource"]
                scope = (actor, name, classification, str(path))
            if tests or file_approval or entry.action == "remote" or self.permission_mode != "ask":
                self.policy.refresh()
            decision = self.policy.decide(actor=actor, tool=name, action=entry.action, resource=path,
                                          classification=classification, grants=grants)
            permission["decision"] = decision
            ask_each_time = self.policy.asks_each_time(name)
            if scope is not None and (decision == "blocked" or ask_each_time):
                self._request_approvals.discard(scope)
                scope = None
            if decision == "blocked":
                if self.policy.rules.get(name) == "deny":
                    permission["reason"] = "policy_denied"
                    raise PermissionDenied("项目权限规则已拒绝此工具")
                if classification == "never":
                    permission["reason"] = "never"
                    raise PermissionDenied("磁盘级操作超出项目工具权限")
                permission["reason"] = "policy_blocked"
                raise PermissionDenied("工具动作不可用或未授权")

            permission["reason"] = "preparation_failed"
            if tests:
                probe = arguments.get("probe")
                if probe:
                    if not path.is_file():
                        raise ValueError("probe 的 path 必须指向项目文件")
                    risk = "临时 Python 脚本以当前账户运行，30 秒超时。"
                    command_text = f"python -B -X utf8 · target = {path.name!r}\n{probe['code']}"
                    scripts = f"预期输出 {probe['expected']!r}"
                    known = None
                else:
                    try:
                        plan = detect_tests(path)
                    except PermissionDenied:
                        permission.update(decision="blocked", classification="never", reason="never")
                        raise
                    runner, command_text, scripts, fingerprint = plan
                    test_scope = "shared" if scripts else str(path)
                    known = f"{runner}:{test_scope}:{command_text}:{fingerprint}"
                    risk = "测试脚本使用当前账户权限运行，可能执行项目配置中的命令。"

                async def run_tests():
                    if self.before_change:
                        await self.before_change(None)
                    def output_chunk(text):
                        self.event("tool_output", {"id": info["id"], "text": text})

                    if probe:
                        output, code, passed = await run_probe(path, probe, self.event, output_chunk)
                        return ToolOutcome(output, "completed" if passed else "failed", exit_code=code)
                    if detect_tests(path) != plan:
                        raise ValueError("检测到测试命令已变更，请重新申请执行")
                    outcome = await self.execute("run_command", path, {"command": command_text}, output_chunk=output_chunk)
                    if runner == "unittest" and "Ran 0 tests" in outcome.output:
                        raise NoTestRunner("未发现可执行的测试。请用 run_tests 的 probe 验证行为。")
                    return outcome

                run = run_tests
            elif builtin:
                prompt, run = self._prepare_builtin(name, path, arguments, info["id"])
            else:
                prompt = entry.approval_preview(arguments) if entry.approval_preview else f"运行工具 {name}\n{path}"
                run = partial(entry.execute, arguments)
            if decision == "allowed":
                permission["reason"] = "policy_allowed"
                return run

            mode = self.permission_mode
            if mode == "ask" and file_approval and self.policy.rules.get(name) == "assist":
                mode = "assist"
            if mode != "ask" and self.approve is not None and not ask_each_time and entry.action != "remote":
                relative = path.relative_to(self.project) if path is not None else None
                if mode == "full" or (scope is not None and relative.parts
                                      and all(part.lower() not in ASSIST_EXCLUDED_PATHS for part in relative.parts)
                                      and (path.is_file() or not path.exists())):
                    permission.update(reason="permission_mode", approval="approved_mode",
                                      permission_mode=mode, project=str(self.project),
                                      resource=relative.as_posix() if relative is not None else None)
                    return run

            if tests:
                save_approval = known is not None and not ask_each_time and self.store is not None
                if save_approval and self.store.settings("test_approvals").get(known):
                    permission.update(reason="remembered_test", approval="reused_test")
                else:
                    permission["reason"] = "prompted" if self.approve is not None else "approval_unavailable"
                    description = f"运行项目测试\n{path}\n命令：{command_text}\n{risk}"
                    if scripts:
                        description += "\n" + scripts
                    if save_approval:
                        description += ("\n记住后，将用于其他项目中相同的测试脚本和依赖配置。" if scripts
                                        else "\n记住后，将用于当前目录中相同的测试配置。")
                    prompt_type = TestApprovalPrompt if save_approval else ApprovalPrompt
                    description = prompt_type(description, {
                        "kind": "command", "target": str(path), "command": command_text, "risk": risk,
                        "detail": scripts,
                    })
                    answer = await self.approve(description) if self.approve is not None else False
                    if answer is not True and not (save_approval and answer is ApprovalChoice.REUSE):
                        permission["approval"] = "denied"
                        raise ApprovalDenied(answer=answer)
                    self.policy.refresh()
                    if self.policy.rules.get(name) == "deny":
                        permission.update(decision="blocked", reason="policy_denied")
                        raise PermissionDenied("项目权限规则已拒绝此工具")
                    if answer is ApprovalChoice.REUSE and save_approval and not self.policy.asks_each_time(name):
                        self.store.save("test_approvals", known, True)
                        permission["approval"] = "approved_test"
                    else:
                        permission["approval"] = "approved"
                return run

            # A create-only file has no second write to the same path worth pre-authorizing.
            if name in OFFICE_TOOLS:
                scope = None
            if scope is not None:
                if scope in self._request_approvals:
                    permission.update(reason="request_approval", approval="reused")
                    return run
                prompt = ReusableApprovalPrompt(prompt, getattr(prompt, "preview", None))

            permission["reason"] = "prompted" if self.approve is not None else "approval_unavailable"
            answer = await self.approve(prompt) if self.approve is not None else False
            if entry.action == "remote" and answer is True:
                self.policy.refresh()
                if self.policy.rules.get(name) != "allow":
                    permission.update(decision="blocked", reason="policy_denied")
                    raise PermissionDenied("项目权限已变更，未发送 MCP 请求")
            if file_approval and (answer is True or answer is ApprovalChoice.REUSE):
                self.policy.refresh()
                if self.policy.rules.get(name) == "deny":
                    permission.update(decision="blocked", reason="policy_denied")
                    raise PermissionDenied("项目权限规则已拒绝此工具")
                if scope is not None and self.policy.asks_each_time(name):
                    self._request_approvals.discard(scope)
                    scope = None
                    answer = True
            if answer is ApprovalChoice.REUSE and scope is not None:
                self._request_approvals.add(scope)
                permission["approval"] = "approved_request"
            elif answer is True:
                permission["approval"] = "approved"
            else:
                permission["approval"] = "denied"
                raise ApprovalDenied(answer=answer)
            return run
        finally:
            self.event("tool_permission", permission)

    def _prepare_builtin(self, name, path, arguments, reference):
        title = BUILTINS[name][0]
        target = str(path)
        original = changed = None
        metadata = None
        if name == "edit_file":
            original = path.read_bytes()
            text = original.decode("utf-8")
            old = arguments["old_text"].replace("\r\n", "\n")
            new = arguments["new_text"].replace("\r\n", "\n")
            expression = re.compile(r"\r?\n".join(re.escape(line) for line in old.split("\n")))
            match = expression.search(text)
            if match is None or expression.search(text, match.start() + 1):
                raise ValueError("原文必须唯一匹配，请重新读取并提供准确且足够长的上下文")
            matched = match.group()
            line_style = matched if "\n" in matched else text
            replacement = new.replace("\n", "\r\n") if "\r\n" in line_style and "\n" not in line_style.replace("\r\n", "") else new
            changed = text[:match.start()] + replacement + text[match.end():]
            lines = _file_diff(path.name, old, new)
            metadata = {"kind": "diff", "target": target, "diff": lines}
            target += "\n" + lines
        elif name == "run_command":
            if not arguments["command"].strip():
                raise ValueError("命令不能为空")
            risk = "子进程使用当前账户权限，可访问项目外资源。"
            metadata = {"kind": "command", "target": target, "command": arguments["command"], "risk": risk}
            target += f"\n命令：{arguments['command']}\n{risk}"
        elif name == "suggest_memory":
            record = prepare_project_memory(arguments["kind"], arguments["title"], arguments["text"])
            target += f"\n[{record['kind']}] {record['title']}\n{record['body']}"
        elif name in OFFICE_TOOLS:
            content = office_outline(name, arguments)
            format_name = "Word 文档" if name == "create_docx" else "PowerPoint 演示文稿"
            title = f"新建 {format_name} · {office_amount(name, arguments)}"
            metadata = {"kind": "office", "target": target, "content": content}
            target += f"\n{content}"
        elif name == "write_file":
            with suppress(FileNotFoundError):
                with path.open("rb") as source:
                    original = source.read(64 * 1024 + 1)
                    observed = os.fstat(source.fileno())
            previous = original[:64 * 1024].decode("utf-8", errors="replace") if original is not None else ""
            lines = _file_diff(path.name, previous, arguments["text"], create=original is None)
            metadata = {"kind": "diff", "target": target, "diff": lines}
            target += f"\n写入 {len(arguments['text'])} 字符\n{lines}"

        async def run():
            if name in OFFICE_TOOLS:
                office_path(self.project, arguments["path"], create=name)
            if self.before_change and (name in FILE_WRITES or name == "run_command"):
                await self.before_change(None if name == "run_command" else path)
            if name == "edit_file":
                if path.read_bytes() != original:
                    raise ValueError("文件在等待审批期间已变更，请重新读取后再编辑")
                path.write_bytes(changed.encode("utf-8"))
                return f"已编辑 {path.relative_to(self.project)}"
            if name == "write_file":
                present = path.stat() if path.exists() else None
                if ((original is None and present is not None)
                        or (original is not None and (present is None or
                            (observed.st_size, observed.st_mtime_ns) != (present.st_size, present.st_mtime_ns)))):
                    raise ValueError("文件在等待审批期间已变更，请重新预览")
            if name == "suggest_memory":
                key = save_project_memory(self.project, record)
                return f"已保存项目记忆 #{key}"
            if name == "run_command":
                # A later command can move or clean up a file that was successfully edited.
                tracked = [p for (_, p), (tool, status) in self._completion_results.items()
                           if tool in ("edit_file", "write_file") and status == "completed" and p.is_file()]
                outcome = await self.execute(
                    name, path, arguments,
                    output_chunk=lambda text: self.event("tool_output", {"id": reference, "text": text}))
                if outcome.status == "completed":
                    for file in tracked:
                        if not file.exists():
                            del self._completion_results["file", file]
                            self.pending_checks.discard(file)
                            outcome.output += f"\n命令执行后原路径已不存在：{file.relative_to(self.project)}。如需交付，请核对新路径或恢复文件。"
                return outcome
            return await self.execute(name, path, arguments)

        return ApprovalPrompt(f"{title}\n{target}", metadata), run

    async def execute(self, name, path, arguments, *, output_chunk=None):
        if name in OFFICE_TOOLS:
            return await create_office(self.project, name, arguments)
        if name in GIT_TOOLS:
            output, success = await inspect_git(self.project, path, name, arguments)
            return ToolOutcome(output, "completed" if success else "failed")
        if name == "list_files":
            entries = list(islice((child.name + ("/" if child.is_dir() else "")
                                   for child in path.iterdir() if child.name not in EXCLUDED), 501))
            return "\n".join(sorted(entries[:500])) + ("\n[目录超过 500 项]" if len(entries) > 500 else "") or "目录为空"
        if name == "read_file":
            start, count = arguments["start_line"], arguments["max_lines"]
            lines = []
            characters = 0
            if path.suffix.lower() in OFFICE_SUFFIXES:
                source = StringIO(await asyncio.to_thread(office_text, path))
            else:
                source = path.open(encoding="utf-8")
            with source:
                for index, line in enumerate(islice(source, start - 1, start + count), start):
                    display = f"{index}: {line.rstrip(chr(10))[:4000]}"
                    if len(line) > 4000:
                        display += " [本行过长]"
                    if len(lines) == count or characters + len(display) > 10500:
                        lines.append(f"[下一页 start_line={index}]")
                        break
                    lines.append(display)
                    characters += len(display) + 1
            return "\n".join(lines) or "该行范围为空"
        if name == "find_files":
            if not path.is_dir():
                raise ValueError("查找路径应为目录")
            pattern = arguments["pattern"]
            results = await self.scan(lambda stop: list(islice(
                (file.relative_to(self.project).as_posix() for file in project_files(path, stop)
                 if self.matches(file.relative_to(path).as_posix(), pattern)), 101)))
            return "\n".join(results[:100]) + ("\n[仅显示前 100 项]" if len(results) > 100 else "") or "未找到文件"
        if name == "search":
            if not path.is_dir():
                raise ValueError("搜索路径应为目录")
            return await self.scan(lambda stop: self.search(path, arguments["query"], arguments["pattern"], stop))
        if name == "write_file":
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(arguments["text"], encoding="utf-8", newline="")
            return f"已写入 {path.relative_to(self.project)}"
        if name == "search_memory":
            rows = read_project_memories(self.store, self.project, arguments["query"])
            return "\n\n".join(map(memory_excerpt, rows)) or "未找到项目记忆"
        if name in ("web_search", "fetch_url"):
            if self.http_client is None:
                raise ValueError("当前运行未配置 HTTP 客户端")
            if name == "web_search":
                configured = self.store.settings("network").get("searxng_url", "") if self.store else ""
                return await web_search(self.http_client, **arguments, configured=configured, event=self.event)
            return await fetch_url(self.http_client, **arguments)
        output, code = await command(path, arguments["command"], self.event, output_chunk)
        return ToolOutcome(output, "completed" if code == 0 else "failed", exit_code=code)

    @staticmethod
    async def scan(operation):
        stop = Event()
        try:
            return await asyncio.to_thread(operation, stop)
        except asyncio.CancelledError:
            stop.set()
            raise

    @staticmethod
    def matches(relative, pattern):
        return fnmatch(relative, pattern) or (pattern.startswith("**/") and fnmatch(relative, pattern[3:]))

    def search(self, path, query, pattern, stop):
        if not query.strip():
            raise ValueError("搜索词不能为空")
        matches = []
        for file in project_files(path, stop):
            if not self.matches(file.relative_to(path).as_posix(), pattern):
                continue
            try:
                with file.open(encoding="utf-8") as source:
                    for number, line in enumerate(source, 1):
                        if stop.is_set():
                            return "搜索已停止"
                        if query in line:
                            matches.append(f"{file.relative_to(self.project)}:{number}: {line.rstrip()}")
                            if len(matches) == 100:
                                return "\n".join(matches) + "\n（最多显示 100 条）"
            except (UnicodeError, OSError):
                continue
        return "\n".join(matches) or "未找到匹配"
