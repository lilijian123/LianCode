import asyncio
import hashlib
import json
import re
from dataclasses import dataclass
from graphlib import CycleError, TopologicalSorter
from uuid import uuid4

from jsonschema import Draft202012Validator

from ..tools import schema


@dataclass(frozen=True)
class Workflow:
    description: str
    script: object
    phases: tuple


class WorkflowRuntime:
    def __init__(self, store, project, runner, emit=lambda *_: None):
        self.store = store
        self.category = f"workflows:{project}"
        self.runner = runner
        self.emit = emit
        self.workflows = {}
        self.register("review-changes", "并行检查正确性、可维护性与测试，再逐条复核", review_changes,
                      phases=("检查", "复核"))

    def register(self, name, description, script, phases=()):
        if not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", name) or not description.strip():
            raise ValueError("工作流需要有效名称和说明")
        if not callable(script) or not all(isinstance(item, str) and item.strip() for item in phases):
            raise ValueError("工作流脚本或阶段无效")
        self.workflows[name] = Workflow(description, script, tuple(phases))

    def register_graph(self, name, description, steps):
        steps = dict(steps)
        graph = {step: tuple(dependencies) for step, (dependencies, _) in steps.items()}
        if any(dependency not in graph for dependencies in graph.values() for dependency in dependencies):
            raise ValueError("工作流引用了未登记的依赖")
        try:
            TopologicalSorter(graph).prepare()
        except CycleError as error:
            raise ValueError("工作流依赖形成环") from error

        async def script(ctx, args):
            sorter = TopologicalSorter(graph)
            sorter.prepare()
            results = {}
            while sorter.is_active():
                ready = sorter.get_ready()
                values = await ctx.parallel([
                    lambda step=step: steps[step][1](ctx, args, {key: results[key] for key in graph[step]})
                    for step in ready
                ])
                results.update(zip(ready, values))
                sorter.done(*ready)
            return results

        self.register(name, description, script)

    async def run(self, name, args=None, resume_from_run_id=None):
        if name not in self.workflows:
            raise ValueError(f"未知工作流：{name}")
        if args is not None and not isinstance(args, dict):
            raise ValueError("工作流参数必须是对象")
        run_id = resume_from_run_id or uuid4().hex
        if resume_from_run_id:
            previous = self.store.settings(self.category).get(run_id)
            if previous is None or previous["workflow"] != name:
                raise ValueError("找不到此项目内对应的工作流运行记录")
            if args is None:
                args = previous.get("args")
        state = {"run_id": run_id, "workflow": name, "status": "running", "args": args or {}}
        self.store.save(self.category, run_id, state)
        self.emit("workflow_started", state.copy())
        context = Execution(self, run_id, name)
        try:
            result = await self.workflows[name].script(context, args or {})
            json.dumps(result, allow_nan=False)
        except asyncio.CancelledError:
            state.update(status="cancelled")
            raise
        except Exception as error:
            state.update(status="failed", error=str(error))
            raise
        else:
            state.update(status="completed", result=result)
            return state.copy()
        finally:
            self.store.save(self.category, run_id, state)
            self.emit("workflow_finished", state.copy())


class Execution:
    def __init__(self, runtime, run_id, name, parent=None):
        self.runtime = runtime
        self.run_id = run_id
        self.name = name
        self.parent = parent
        self.category = f"{runtime.category}:journal:{run_id}"
        self.saved = parent.saved if parent else runtime.store.settings(self.category)
        self.in_flight = parent.in_flight if parent else {}

    async def agent(self, prompt, schema=None, label="", phase="", tools=None):
        scope = [self.parent.name, self.name] if self.parent else [self.name]
        identity = [scope, label, prompt, schema]
        if tools is not None:
            identity.append(tools)
        key = hashlib.sha256(json.dumps(identity, ensure_ascii=False,
                                        sort_keys=True, allow_nan=False).encode()).hexdigest()
        if key in self.saved:
            self.progress("cached", label=label, phase=phase)
            return self.saved[key]
        if key not in self.in_flight:
            self.in_flight[key] = asyncio.create_task(self.call(key, prompt, schema, label, phase, tools))
        pending = self.in_flight[key]
        try:
            return await pending
        finally:
            self.in_flight.pop(key, None)

    async def call(self, key, prompt, schema, label, phase, tools):
        self.progress("running", label=label, phase=phase)
        if schema is not None:
            Draft202012Validator.check_schema(schema)
        options = {"tools": tools} if tools is not None else {}
        result = await self.runtime.runner(prompt, schema, label, **options)
        if schema is not None:
            Draft202012Validator(schema).validate(result)
        json.dumps(result, allow_nan=False)
        self.runtime.store.save(self.category, key, result)
        self.saved[key] = result
        self.progress("completed", label=label, phase=phase)
        return result

    async def parallel(self, thunks):
        async def start(thunk):
            return await thunk()

        results = await asyncio.gather(*(start(thunk) for thunk in thunks), return_exceptions=True)
        for result in results:
            if isinstance(result, BaseException):
                raise result
        return results

    async def pipeline(self, items, *stages):
        async def process(item, index):
            result = None
            for stage in stages:
                result = await stage(result, item, index)
            return result

        return await self.parallel([lambda item=item, index=index: process(item, index)
                                    for index, item in enumerate(items)])

    def phase(self, title):
        if title not in self.runtime.workflows[self.name].phases:
            raise ValueError(f"未声明的工作流阶段：{title}")
        self.progress("phase", phase=title)

    def log(self, message):
        self.progress("log", message=message)

    async def workflow(self, name, args):
        if self.parent is not None or name == self.name or name not in self.runtime.workflows:
            raise ValueError("只能嵌套一层已注册且不同名的工作流")
        context = Execution(self.runtime, self.run_id, name, parent=self)
        return await self.runtime.workflows[name].script(context, args)

    def progress(self, status, **details):
        self.runtime.emit("workflow_progress", {"run_id": self.run_id, "workflow": self.name,
                                                "status": status, **details})


def register_workflow(registry, runtime):
    choices = tuple(runtime.workflows)
    description = "运行已登记工作流并逐步保存结果。 " + "；".join(
        f"{name}：{entry.description}" for name, entry in runtime.workflows.items()
    )
    spec = schema("workflow_run", description, {
        "name": {"type": "string", "enum": list(choices)},
        "args": {"type": ["object", "null"], "default": None},
        "resume_from_run_id": {"type": "string", "default": ""},
    })

    async def execute(arguments):
        return json.dumps(await runtime.run(**arguments), ensure_ascii=False)

    registry.add(spec, "工作流", False, execute)
    return {"workflow_run"}


async def review_changes(ctx, args):
    changes = args.get("changes")
    if not isinstance(changes, str) or not changes.strip():
        raise ValueError("请在 args.changes 中提供待审阅的改动")
    findings_schema = {"type": "object", "required": ["findings"], "additionalProperties": False, "properties": {
        "findings": {"type": "array", "maxItems": 6, "items": {"type": "object", "additionalProperties": False,
                     "required": ["issue", "evidence"],
                     "properties": {"issue": {"type": "string"}, "evidence": {"type": "string"}}}},
    }}
    verdict_schema = {"type": "object", "required": ["confirmed", "reason"], "additionalProperties": False,
                      "properties": {"confirmed": {"type": "boolean"}, "reason": {"type": "string"}}}

    async def audit(_, dimension, __):
        result = await ctx.agent(f"从{dimension}角度审阅以下改动，仅报告有证据的问题。\n{changes}",
                                 schema=findings_schema, label=f"检查:{dimension}", phase="检查")
        return result["findings"]

    async def verify(findings, dimension, _):
        rows = await ctx.parallel([
            lambda finding=finding, index=index: ctx.agent(
                f"根据以下改动独立复核问题。没有直接证据时不要确认。\n"
                f"问题：{json.dumps(finding, ensure_ascii=False)}\n改动：\n{changes}",
                schema=verdict_schema, label=f"复核:{dimension}:{index}", phase="复核",
            )
            for index, finding in enumerate(findings)
        ])
        return [dict(finding, verification=verdict["reason"]) for finding, verdict in zip(findings, rows)
                if verdict["confirmed"]]

    ctx.phase("检查")
    results = await ctx.pipeline(("正确性", "可维护性", "测试"), audit, verify)
    confirmed = {finding["issue"]: finding for findings in results for finding in findings}
    ctx.log(f"已复核 {len(confirmed)} 项问题")
    return {"findings": list(confirmed.values())}
