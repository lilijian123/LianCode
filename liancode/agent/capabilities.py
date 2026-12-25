import asyncio
import json
from dataclasses import asdict
from functools import partial
from pathlib import Path

from ..collaboration import Collaboration
from ..collaboration.active import WorkStopped, current_work, record_work_text
from ..orchestration import GoalController, GoalDecision, Planning, WorkflowRuntime, register_planning, register_workflow
from ..tools import ApprovalDenied, BUILTINS, Tools, WorkspaceReview, schema
from ..tools.permissions import ApprovalFeedback, PermissionDenied
from ..tools.shell import command


HEARTBEAT_SECONDS = 30


class Capabilities:
    def __init__(self, agent, task, project, config, secret, tools, event, approve, recover=True, *, coordinator=False,
                 cooperating_writer=False, active_work=None, mcp=None):
        self.mcp = mcp
        self.agent, self.project, self.config = agent, project, config
        self.secret, self.tools, self.event, self.approve = secret, tools, event, approve
        self.planning = Planning(agent.store, project, task)
        self.failed_teammates = set()
        self.coordinator = coordinator
        self.cooperating_writer = cooperating_writer
        self.task, self.active_work = task, active_work
        self.goal = GoalController(agent.store, task, event)
        self.verification_retries = 0
        self.collaboration = Collaboration(agent.store, str(task), project, self.planning, active_work)
        if recover:
            self.collaboration.jobs.recover()
            if not coordinator:
                self.collaboration.team.recover()
        self.workflow = WorkflowRuntime(agent.store, project, self.workflow_agent, event)
        for path in sorted((project / ".liancode" / "workflows").glob("*.json")):
            if not path.resolve().is_relative_to(project):
                continue
            try:
                with path.open(encoding="utf-8-sig") as source:
                    data = json.loads(source.read(100_000))
                steps = {}
                for name, definition in data["steps"].items():
                    prompt = definition["prompt"]
                    if not isinstance(prompt, str) or not prompt.strip():
                        raise ValueError("步骤需要有效提示词")
                    tools = definition.get("tools")
                    if tools is not None and (not isinstance(tools, list) or any(not isinstance(tool, str) for tool in tools)):
                        raise ValueError("步骤的 tools 必须是工具名称列表")

                    async def step(ctx, args, dependencies, name=name, prompt=prompt, definition=definition, tools=tools):
                        inputs = json.dumps({"arguments": args, "dependencies": dependencies}, ensure_ascii=False)
                        return await ctx.agent(prompt + "\n" + inputs, schema=definition.get("schema"), label=name, tools=tools)

                    steps[name] = (definition.get("depends_on", []), step)
                self.workflow.register_graph(data["name"], data["description"], steps)
            except (OSError, ValueError, TypeError, KeyError) as error:
                event("workflow_config", {"file": path.name, "error": str(error)})

    def register(self):
        register_planning(self.tools, self.planning)
        register_workflow(self.tools, self.workflow)
        self.collaboration.register(self.tools, self.approve, self.background_command, self.scheduled, self.tracked_teammate,
                                    poll_team=self.run_ready_worker if self.coordinator else None)
        if self.coordinator:
            for name in ("task_claim", "task_complete", "task_release"):
                self.tools.entries.pop(name)

            async def review(arguments):
                team, worktrees = self.collaboration.team, self.collaboration.worktrees
                key, accept = arguments["task_id"], arguments["accept"]
                task = self.planning.get(key)
                if task["status"] != "review":
                    raise ValueError("只有待验收任务可以裁定")
                binding = worktrees.binding_for(key)
                decision = "接受" if accept else "拒绝"
                answer = await self.approve(f"{decision}任务验收 · {task['subject']}\n{task['review_evidence']}\n{binding['path']}")
                if not answer:
                    raise ApprovalDenied("任务验收裁定未获批准", answer)
                result = team.resolve_review(key, binding["lease_version"], accept)
                if accept:
                    result["disposition"] = await worktrees.plan_disposition(key)
                self.event("team_review_resolved", result)
                return json.dumps(result, ensure_ascii=False)

            self.tools.add(schema("team_review_respond", "提交验收结论，接受后默认保留工作树", {
                "task_id": "待验收任务 ID", "accept": {"type": "boolean"},
            }), "协作", True, review)

    async def model(self, prompt, schema_value=None, label="worker"):
        system = "你是一个独立的编程工作单元。仅依据提供的证据回答。"
        if schema_value is not None:
            system += "只返回符合此 JSON Schema 的 JSON：" + json.dumps(schema_value, ensure_ascii=False)
        message, usage = await self.agent.request(self.config, self.secret, [
            {"role": "system", "content": system}, {"role": "user", "content": prompt},
        ], [], self.event, record_work_text)
        self.event("usage", dict(usage, purpose=label))
        return self.output(message["content"], schema_value)

    @staticmethod
    def output(content, schema_value):
        content = content.strip()
        if schema_value is None:
            return content
        fence = chr(96) * 3
        if content.startswith(fence):
            content = content.partition("\n")[2].removesuffix(fence).strip()
        return json.loads(content)

    async def workflow_agent(self, prompt, schema_value, label, *, tools=None):
        if tools is None:
            allowed = {"find_files", "list_files", "search", "read_file", "search_memory", "load_skill",
                       "git_status", "git_diff", "git_log"}
        else:
            available = set(BUILTINS) | {"load_skill"}
            available.update(name for name, item in self.tools.entries.items() if item.source.startswith("MCP/"))
            allowed = set(tools)
            if self.mcp:
                available.update(self.mcp.declared(allowed))
            unavailable = allowed - available
            if unavailable:
                raise ValueError("工作流节点工具不可用：" + "、".join(sorted(unavailable)))
        rules = f"工作流节点 {label}。结合提供的材料和项目文件完成任务。项目目录 {self.project}。"
        if schema_value is not None:
            rules += "最终输出符合此 JSON Schema 的 JSON：" + json.dumps(schema_value, ensure_ascii=False)
        content = await self.agent.loop(
            self.config, self.secret, rules, [{"role": "user", "content": prompt}],
            partial(self.mcp.schemas, allowed) if self.mcp else self.tools.schemas(allowed),
            partial(self.tools.invoke, allowed=allowed, actor=f"workflow/{label}", return_outcome=True),
            self.event, lambda *_: None, lambda _: None,
        )
        return self.output(content, schema_value)

    async def background_command(self, text, relative):
        path = Path(relative)
        if self.tools.before_change:
            await self.tools.before_change(None)
        item = current_work.get()
        output, code = await command(path, text, self.event, item.write if item else None)
        if code:
            raise RuntimeError(output)
        return output

    async def scheduled(self, payload):
        return await self.model(payload, label="cron")

    async def tracked_teammate(self, member, assignment, mailbox):
        async def execute():
            return await self.teammate(member, assignment, mailbox)

        if not self.active_work:
            return await execute()
        return await self.active_work.run(self.task, "subagent", member["name"],
                                          assignment["subject"] if assignment else "处理队友消息", execute)

    async def teammate(self, member, assignment, mailbox, *, journal=None):
        team = self.collaboration.team
        name = member["name"]
        for mail in mailbox:
            if mail["kind"] == "shutdown_request":
                team.respond(name, mail["request_id"], True, "已完成本轮清理")
                return "队友已关闭"
        request = json.dumps({"role": member["role"], "assignment": assignment, "mail": mailbox}, ensure_ascii=False)
        if assignment is None:
            return await self.model(request, label="team-mail")
        if member["require_plan"] and member["plan"] != "approved":
            if member["plan"] == "pending":
                return "等待主代理审批"
            plan = await self.model("为该任务提交一份可验证的计划。\n" + request, label="team-plan")
            team.request(name, "lead", "plan", plan)
            return plan
        root = self.collaboration.worktrees.path_for(assignment["id"]) or self.project
        isolated_review = WorkspaceReview(root) if root != self.project else None
        review = isolated_review.capture if isolated_review else self.tools.before_change
        version = member.get("version")

        async def before_change(path):
            if review:
                await review(path)
            if version is not None and not team.may_mutate(name, lease_version=version):
                raise PermissionDenied("当前队友已失去任务写入租约")

        worker = Tools(root, self.approve, self.event, self.agent.store, self.tools.disabled, before_change,
                       permission_mode=self.tools.permission_mode, http_client=self.tools.http_client)
        worker.policy = self.tools.policy

        async def send(arguments):
            if journal and not team.may_mutate(name, lease_version=version):
                raise PermissionDenied("当前队友已失去任务租约")
            team.send(name, "lead", arguments["text"])
            return "已发送给主代理"

        worker.add(schema("team_report", "向主代理报告阶段结果", {"text": "结果"}), "协作", False, send)
        outcome = {}

        async def finish(arguments):
            if journal and not team.may_mutate(name, lease_version=version):
                raise PermissionDenied("当前队友已失去任务租约")
            outcome.update(arguments)
            return "已登记任务结果，可以结束本轮"

        worker.add(schema("team_finish", "结束任务前提交完成状态与证据", {
            "success": {"type": "boolean"}, "detail": "已完成的工作、验证结果或阻塞原因",
        }), "协作", False, finish)
        allowed = team.task_tools(name, worker.entries, lease_version=version)
        def event(kind, data):
            if journal:
                self.agent.store.event(*journal, kind, data)
            self.event(kind, data)

        def save(messages):
            if journal:
                self.agent.store.add_messages(journal[0], messages)

        try:
            result = await self.agent.loop(
                self.config, self.secret, f"队友 {name}。工作目录 {root}。结束前必须用 team_finish 报告真实结果。",
                [{"role": "user", "content": request}], worker.schemas(allowed),
                lambda tool, args, call_id=None: worker.invoke(tool, args, allowed, call_id,
                                                               actor=f"team/{name}" if journal else "agent",
                                                               return_outcome=call_id is not None),
                event, record_work_text, save, **({"journal": self.agent.tool_journal(*journal)} if journal else {}),
            )
        finally:
            if isolated_review:
                event("team_review", {"name": name, "path": str(root), "diff": await isolated_review.result()})
        return outcome or {"success": False, "detail": result or "队友未提交完成证据"}

    async def run_ready_worker(self, name):
        team, worktrees = self.collaboration.team, self.collaboration.worktrees
        records = team.records.load()
        member = team._member(records, name)
        if name in team.runners or member["status"] in ("stopped", "interrupted"):
            return None
        mailbox = team.inbox(name, mark_read=False)
        key = member["task"]
        if key is None and mailbox:
            return await team.run_idle(name, [], self.tracked_teammate)
        if key is None:
            lease = team.claim_ready(name)
            if lease is None:
                return None
            key, version = lease["task_id"], lease["lease_version"]
            member = team._member(team.records.load(), name)
        else:
            claim = records.get("claims", {}).get(key, {})
            if claim.get("version") != member["version"] or not claim.get("awaiting_plan"):
                return None
            version = member["version"]
            if shutdown := next((mail for mail in mailbox if mail["kind"] == "shutdown_request"), None):
                team.respond(name, shutdown["request_id"], True, "已完成本轮清理")
                team.inbox(name)
                return {"task": key, "status": "stopped", "detail": "队友已按协议关闭"}
            if not team.resume_plan(name, key, version):
                return None

        def renew():
            if not team.heartbeat(name, key, version):
                raise ValueError("队友任务租约已失效")

        async def create_approval(description):
            accepted = await self.approve(description)
            renew()
            return accepted

        async def work():
            assignment = self.planning.get(key)
            active_item = current_work.get()
            if member["plan"] == "rejected":
                raise ValueError("队友计划已拒绝")
            if member["require_plan"] and member["plan"] != "approved":
                plan = await self.teammate(member, assignment, [])
                return {"task": key, "status": "waiting_plan", "detail": plan}
            if worktrees.binding_for(key) is None:
                if active_item:
                    active_item.phase("等待工作树审批")
                if "worktree_create" in self.tools.disabled:
                    raise PermissionDenied("项目已停用任务工作树创建")
                self.tools.policy.check("worktree_create", {"task_id": key}, True)
                if not await worktrees.create(key, create_approval, owner=name, lease_version=version):
                    raise PermissionDenied("任务工作树未获批准")
            assignment = await team.start_claimed(name, key, version, worktrees)
            if active_item:
                active_item.phase(assignment["subject"])
            store = self.agent.store
            binding = worktrees.binding_for(key)
            lease = {"task_id": key, "owner": name, "lease_version": version}
            if self.cooperating_writer is True:
                lease["executor"] = "local_session_writer"
            store.save_harness_checkpoint(key, self.project, planning=self.planning, worktree=binding, lease=lease)
            run = store.start(key, asdict(self.config))
            terminal = "失败"
            try:
                result = await self.teammate(member, assignment, team.inbox(name), journal=(key, run))
                renew()
                outcome = team.report_claim(name, key, version, result["detail"], success=result["success"])
                terminal = "已完成" if result["success"] else "失败"
                return outcome
            except asyncio.CancelledError:
                terminal = "已停止"
                raise
            finally:
                store.state(key, run, terminal)

        team.runners.add(name)
        kind = "subagent" if member["require_plan"] and member["plan"] != "approved" else "worktree"
        action = "生成执行计划" if kind == "subagent" else self.planning.get(key)["subject"]
        worker = asyncio.create_task(self.active_work.run(self.task, kind, name, action, work) if self.active_work else work())
        try:
            renew()
            while not (await asyncio.wait({worker}, timeout=HEARTBEAT_SECONDS))[0]:
                renew()
            result = worker.result()
        except (Exception, asyncio.CancelledError) as error:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
            cancelled = isinstance(error, asyncio.CancelledError)
            stopped = cancelled or isinstance(error, WorkStopped)
            result = team.report_claim(name, key, version, "队友执行已取消" if stopped else str(error), success=False)
            if cancelled:
                self.event("team_result", dict(result, name=name))
                raise
        finally:
            team.runners.discard(name)
        self.event("team_result", dict(result, name=name))
        return result

    async def advance_teams(self):
        team = self.collaboration.team
        updates = []
        if "team_poll" in self.tools.disabled:
            return ""
        try:
            asks = self.tools.policy.check("team_poll", {}, False)
        except PermissionDenied:
            return ""
        if self.coordinator:
            names = [member["name"] for member in team.list() if member["status"] not in ("stopped", "interrupted")]

            async def poll(name):
                answer = await self.approve(f"推进队友 · {name}\n项目 · {self.project}") if asks else True
                if answer:
                    return await self.run_ready_worker(name)
                if isinstance(answer, ApprovalFeedback):
                    return {"status": "用户拒绝", "detail": f"用户的修改意见：{answer.text}"}

            results = await asyncio.gather(*(poll(name) for name in names))
            return "\n".join(f"{name} · {result.get('status', '已返回')} · {result['detail'][:2500]}"
                             for name, result in zip(names, results) if result)
        for member in team.list():
            tasks = self.planning.list()
            name = member["name"]
            if name in self.failed_teammates or not team.has_work(member, tasks):
                continue
            answer = await self.approve(f"推进队友 · {name}\n项目 · {self.project}") if asks else True
            if not answer:
                self.failed_teammates.add(name)
                if isinstance(answer, ApprovalFeedback):
                    updates.append(f"{name} · 用户拒绝 · 用户的修改意见：{answer.text}")
                continue
            result = await team.run_idle(name, tasks, self.tracked_teammate)
            if result is None:
                continue
            if result.get("success") is False:
                self.failed_teammates.add(name)
            self.event("team_result", dict(result, name=name))
            updates.append(f"{name} · {result.get('status', '已返回')} · {result.get('detail', '')[:2500]}")
        return "\n".join(updates)

    def todo_reminder(self):
        todos = self.planning.todo_items()
        return "\n当前待办\n" + self.planning.render_todo(todos) if todos else ""

    def drain(self):
        notes = self.collaboration.jobs.drain()
        for item in notes:
            self.event("background_result", item)
        return "\n".join(f"{row['label']} · {row['status']} · {row['result'][:3000]}" for row in notes)

    async def before_stop(self, history):
        await self.wait_background()
        notes = "\n".join(filter(None, (self.drain(), await self.advance_teams())))
        if notes:
            return GoalDecision("block", "后台或团队工作已返回，请结合实际记录继续。\n" + notes)
        issue = self.tools.completion_issue()
        if self.tools.pending_checks and (not issue or issue.test_failed):
            files = sorted(p.relative_to(self.project).as_posix() for p in self.tools.pending_checks)
            targets = "、".join(files)
            if self.verification_retries >= 2:
                if issue:
                    return GoalDecision("failed", issue.output)
                return GoalDecision("pause", f"最新修改仍未验证。{targets}")
            self.verification_retries += 1
            self.event("verification_requested", {"files": files, "attempt": self.verification_retries})
            detail = issue.output + "请根据实际输出修复并复测。" if issue else "最后一次修改后缺少行为验证。"
            return GoalDecision("block", f"{detail}待验证文件 {targets}。请运行相关 run_tests，无测试入口时"
                                "用 run_tests(path=目标文件, probe={code, expected}) 对比实际与预期输出。"
                                "遵守执行限制，无法验证时说明原因。")
        if issue:
            return GoalDecision(issue.status, issue.output)
        if self.collaboration.team.pending_requests():
            return GoalDecision("allow")

        async def evaluate(condition, messages):
            prompt = "作为独立评估器，根据工作记录判断完成条件。缺少证据时应返回未完成。\n"
            prompt += json.dumps({"condition": condition, "messages": messages}, ensure_ascii=False)
            schema_value = {"type": "object", "required": ["ok", "reason", "impossible"], "properties": {
                "ok": {"type": "boolean"}, "reason": {"type": "string"}, "impossible": {"type": "boolean"},
            }}
            return await self.model(prompt, schema_value, "goal-evaluator")

        decision = await self.goal.after_turn(history, evaluate)
        if decision.action == "block":
            return GoalDecision("block", f"目标校验未通过，请继续完成当前目标。\n{decision.reason}")
        return decision

    async def wait_background(self):
        workers = tuple(self.collaboration.jobs.workers.values())
        if workers:
            self.event("background_wait", {"count": len(workers)})
            await asyncio.gather(*workers, return_exceptions=True)
