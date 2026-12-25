import inspect
import json

from ..tools import ApprovalDenied, schema
from ..tools.permissions import ApprovalPrompt, PermissionDenied
from .background import BackgroundJobs
from .schedule import CronScheduler
from .teams import Teams
from .worktrees import Worktrees


class Collaboration:
    def __init__(self, store, scope, project, planning, active_work=None):
        self.jobs = BackgroundJobs(store, scope)
        self.cron = CronScheduler(store, scope)
        self.team = Teams(store, scope, planning)
        self.worktrees = Worktrees(store, scope, project, planning)
        self.planning = planning
        self.active_work = active_work

    def register(self, registry, approve, run_command=None, run_scheduled=None, run_team=None, *, poll_team=None):
        async def require_approval(description, reason):
            answer = await approve(description) if approve is not None else False
            if not answer:
                raise ApprovalDenied(reason, answer)
            return answer

        def definition(name, label, fields, handler, requires_approval=False):
            async def invoke(arguments):
                result = handler(**arguments)
                if inspect.isawaitable(result):
                    result = await result
                return result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)

            registry.add(schema(name, label, fields), "协作", requires_approval, invoke)

        async def start_background(label, command, path):
            if "run_command" in registry.disabled:
                raise PermissionDenied("项目已停用命令执行")
            registry.policy.check("run_command", {"command": command}, True)
            target = registry.path(path)
            if not command.strip():
                raise ValueError("后台命令不能为空")
            if (registry.permission_mode != "full" or approve is None
                    or registry.policy.asks_each_time("background_start") or registry.policy.asks_each_time("run_command")):
                risk = "子进程使用当前账户权限，可访问项目外资源。"
                await require_approval(ApprovalPrompt(f"启动后台命令\n{target}\n命令：{command}\n{risk}",
                    {"kind": "command", "target": str(target), "command": command, "risk": risk}), "后台命令未获批准")
            async def execute():
                return await run_command(command, str(target))

            async def tracked():
                return await self.active_work.run(int(self.jobs.records.scope), "command", label, command, execute)

            return self.jobs.start(label, tracked if self.active_work else execute)

        async def schedule(label, expression, payload, one_shot, durable):
            await require_approval(f"新建计划 {label}\nCron：{expression}\n任务：{payload}", "计划未获批准")
            return self.cron.add(label, expression, payload, one_shot, durable)

        async def check_schedule():
            return await self.cron.tick(run_scheduled)

        async def spawn(name, role, require_plan):
            await require_approval(f"创建队友 {name}\n角色：{role}\n要求计划审批：{require_plan}", "队友未获批准")
            return self.team.spawn(name, role, require_plan)

        async def assign(name):
            member = next((item for item in self.team.list() if item["name"] == name), None)
            if member and member["status"] == "interrupted":
                await require_approval(
                    f"恢复中断的队友 · {name}\n任务 · {member['task'] or '信箱处理'}\n"
                    "请先核对之前已落盘的文件和结果。", "队友恢复未获批准")
            return await self.team.run_idle(name, self.planning.list(), run_team)

        async def respond_to_plan(key, accept, reason):
            request = next((item for item in self.team.pending_requests() if item["id"] == key), None)
            if request is None:
                raise ValueError("找不到待审批的计划")
            if accept:
                await require_approval(f"批准队友计划 · {request['sender']}\n{request['text']}", "队友计划未获批准")
            return self.team.respond("lead", key, accept, reason)

        async def bind(task_id):
            task = self.planning.get(task_id)
            if task["status"] != "pending" or task.get("owner"):
                raise ValueError("工作树只能绑定到待领取且没有负责人的任务")
            return await self.worktrees.create(task_id, lambda description:
                                               require_approval(description, "工作树未获批准"))

        async def remove(task_id):
            removed = await self.worktrees.remove(task_id, lambda description:
                                                  require_approval(description, "工作树清理未获批准"))
            if not removed:
                raise ApprovalDenied("工作树清理未获批准")
            return removed

        fields_id = {"key": "记录 ID"}
        if run_command is not None:
            definition("background_start", "将耗时命令交给后台任务", {
                "label": "任务名称", "command": "Shell 命令", "path": "项目内相对工作目录",
            }, start_background, True)
        definition("background_list", "查看当前会话后台任务的状态", {}, self.jobs.list)
        definition("background_cancel", "取消仍运行的当前会话后台任务", fields_id, self.jobs.cancel)
        definition("cron_create", "审批后新增 Cron 计划", {
            "label": "计划名称", "expression": "本地时间的五字段 Cron", "payload": "到点交给 Agent 的要求",
            "one_shot": {"type": "boolean", "default": False}, "durable": {"type": "boolean", "default": True},
        }, schedule, True)
        definition("cron_list", "查看当前会话的计划、等待投递、失败和错过次数", {}, self.cron.list)
        definition("cron_remove", "移除一项计划", fields_id, self.cron.remove)
        definition("cron_poll", "将到期项目加入待投递队列并尝试投递", {}, check_schedule)
        definition("team_spawn", "审批后创建持久队友", {
            "name": "队友名称", "role": "职责说明", "require_plan": {"type": "boolean", "default": True},
        }, spawn, True)
        definition("team_list", "查看队友和当前任务", {}, self.team.list)
        definition("team_inbox", "读取主代理的收件箱", {}, lambda: self.team.inbox("lead"))
        definition("team_send", "发送消息给队友", {"recipient": "队友名称", "text": "消息内容"},
                   lambda recipient, text: self.team.send("lead", recipient, text))
        definition("team_shutdown", "请求队友优雅退出", {"recipient": "队友名称", "text": "退出说明"},
                   lambda recipient, text: self.team.request("lead", recipient, "shutdown", text))
        definition("team_plan_respond", "审批队友提交的任务计划", {
            **fields_id, "accept": {"type": "boolean"}, "reason": {"type": "string", "default": ""},
        }, respond_to_plan, True)
        if run_team is not None or poll_team is not None:
            definition("team_poll", "让空闲队友处理消息或领用一项准备就绪的任务", {"name": "队友名称"},
                       poll_team or assign)
        if poll_team is None:
            definition("worktree_create", "审批后为一项待领取任务创建 Git 工作树", {"task_id": "任务 ID"}, bind, True)
        definition("worktree_remove", "审批后清理干净的任务工作树", {"task_id": "任务 ID"},
                   remove, True)
        definition("worktree_list", "查看当前会话的任务工作树", {}, self.worktrees.list)
