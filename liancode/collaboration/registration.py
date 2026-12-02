import inspect
import json

from ..tools import ApprovalDenied, schema
from ..tools.permissions import PermissionDenied
from .background import BackgroundJobs
from .schedule import CronScheduler
from .teams import Teams
from .worktrees import Worktrees


class Collaboration:
    def __init__(self, store, scope, project, planning):
        self.jobs = BackgroundJobs(store, scope)
        self.cron = CronScheduler(store, scope)
        self.team = Teams(store, scope, planning)
        self.worktrees = Worktrees(store, scope, project, planning)
        self.planning = planning

    def register(self, registry, approve, run_command=None, run_scheduled=None, run_team=None, *, poll_team=None):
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
            if approve is None or not await approve(f"启动后台命令\n工作目录：{target}\n命令：{command}"):
                raise ApprovalDenied("后台命令未获批准")
            return self.jobs.start(label, lambda: run_command(command, str(target)))

        async def schedule(label, expression, payload, one_shot, durable):
            if approve is None or not await approve(f"新建计划 {label}\nCron：{expression}\n任务：{payload}"):
                raise ApprovalDenied("计划未获批准")
            return self.cron.add(label, expression, payload, one_shot, durable)

        async def check_schedule():
            return await self.cron.tick(run_scheduled)

        async def spawn(name, role, require_plan):
            if approve is None or not await approve(f"创建队友 {name}\n角色：{role}\n要求计划审批：{require_plan}"):
                raise ApprovalDenied("队友未获批准")
            return self.team.spawn(name, role, require_plan)

        async def assign(name):
            member = next((item for item in self.team.list() if item["name"] == name), None)
            if member and member["status"] == "interrupted":
                if approve is None or not await approve(
                    f"恢复中断的队友 · {name}\n任务 · {member['task'] or '信箱处理'}\n"
                    "请先核对之前已落盘的文件和结果。"
                ):
                    raise ApprovalDenied("队友恢复未获批准")
            return await self.team.run_idle(name, self.planning.list(), run_team)

        async def respond_to_plan(key, accept, reason):
            request = next((item for item in self.team.pending_requests() if item["id"] == key), None)
            if request is None:
                raise ValueError("找不到待审批的计划")
            if accept and (approve is None or not await approve(
                f"批准队友计划 · {request['sender']}\n{request['text']}"
            )):
                raise ApprovalDenied("队友计划未获批准")
            return self.team.respond("lead", key, accept, reason)

        async def bind(task_id):
            task = self.planning.get(task_id)
            if task["status"] != "pending" or task.get("owner"):
                raise ValueError("工作树只能绑定到待领取且没有负责人的任务")
            if approve is None:
                raise ApprovalDenied("工作树未获批准")
            result = await self.worktrees.create(task_id, approve)
            if result is None:
                raise ApprovalDenied("工作树未获批准")
            return result

        async def remove(task_id):
            if approve is None:
                raise ApprovalDenied("工作树清理未获批准")
            result = await self.worktrees.remove(task_id, approve)
            if not result:
                raise ApprovalDenied("工作树清理未获批准")
            return result

        fields_id = {"key": "记录 ID"}
        if run_command is not None:
            definition("background_start", "审批后将慢命令交给后台任务", {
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
