"""Tool catalog and automation actions for the desktop bridge."""

import json
from pathlib import Path

from ..collaboration.schedule import describe_schedule, next_run
from ..extensions.mcp import register_mcp
from ..extensions.skills import Skills
from ..memory.maintenance import register_memory_tools
from ..orchestration.planning import STATES
from ..preferences import workbench_settings
from ..tools import Tools, schema
from ..tools.registry import FILE_WRITES
from .capabilities import Capabilities
from .runtime import Agent


DESKTOP_TOOLS_OPS = ("tool_catalog", "tool_setting", "automation", "automation_action")


def direct_tool(value):
    if (not isinstance(value, dict) or not isinstance(name := value.get("name"), str)
            or not name.strip() or not isinstance(arguments := value.get("arguments"), dict)):
        raise ValueError("工具名称和 JSON 参数对象无效")
    json.dumps(value, ensure_ascii=False, allow_nan=False).encode()
    return name, arguments


def desktop_tools_operation(store, operation, request, *, providers=None):
    task, project = request.get("task"), request.get("project", "")
    if not isinstance(project, str) or task is not None and (type(task) is not int or not 0 < task < 2**53):
        return {"ok": False, "error": "invalid_request"}
    if task is not None:
        details = store.task_details(task)
        if not details:
            return {"ok": False, "error": "task_not_found"}
        if project and project != details["project"]:
            return {"ok": False, "error": "invalid_request"}
        project = details["project"]
    elif project and project not in (*store.projects(), *store.settings("ui").get("projects", [])):
        return {"ok": False, "error": "project_not_found"}
    automation = operation in ("automation", "automation_action")
    if automation and task is None:
        return {"ok": False, "error": "task_not_found"}
    if operation == "automation" and "preview_expression" in request:
        try:
            target = next_run(_string(request, "preview_expression"))
        except ValueError:
            return {"ok": False, "error": "请检查 Cron 表达式的字段和取值范围。"}
        if not target:
            return {"ok": False, "error": "该计划没有可执行的日期。"}
        return {"ok": True, "next_run": target, "cron_enabled": workbench_settings(store)["cron_enabled"]}

    root = Path(project)
    quiet = lambda *_: None
    registry = Tools(root, None, quiet, store)
    caps = (Capabilities(Agent(store, None), task, root, None, "", registry, quiet, None,
                         recover=False, coordinator=True) if task is not None else None)
    try:
        if automation:
            if operation == "automation_action":
                return _automation_action(store, task, caps, request, providers=providers)
            collab = caps.collaboration
            return {"ok": True, "todos": caps.planning.todo_items(), "tasks": caps.planning.list(),
                    "schedules": collab.cron.describe(), "cron_enabled": workbench_settings(store)["cron_enabled"],
                    "jobs": collab.jobs.list(), "goal": caps.goal.status(),
                    "teams": collab.team.list(), "approvals": collab.team.pending_requests(),
                    "worktrees": collab.worktrees.list(), "workflows": list(caps.workflow.workflows),
                    "workflow_runs": list(reversed(list(store.settings(caps.workflow.category).values())))}

        register_mcp(registry, store)
        if caps:
            register_memory_tools(registry, store, root, "")
            caps.register()
            agents = [name for name, item in store.settings("agents").items() if item["enabled"]]
            if agents:
                registry.add(schema("delegate", f"委派给可用子代理：{', '.join(agents)}",
                                    {"name": "子代理名称", "request": "任务和必要材料"}), "子代理", False, None)
            Skills(store, root, tool_names=set(registry.entries) | {"load_skill"}).register(registry)
        category = f"permissions:{project}"
        if operation == "tool_catalog":
            disabled = store.settings("disabled_tools")
            permissions = store.settings(category) if project else {}
            return {"ok": True, "tools": [dict(tool, enabled=tool["name"] not in disabled,
                                               permission=permissions.get(tool["name"], ""))
                                         for tool in registry.catalog()]}

        name = _string(request, "name")
        entry = registry.entries.get(name)
        if not entry:
            return {"ok": False, "error": "找不到工具"}
        if "enabled" in request:
            if type(request["enabled"]) is not bool or "permission" in request:
                raise ValueError("工具启用状态无效")
            if request["enabled"]:
                store.delete("disabled_tools", name)
            else:
                store.save("disabled_tools", name, True)
        else:
            permission = request.get("permission")
            ask = "allow" if entry.source.startswith("MCP/") else "ask"
            options = ("", ask, "deny", "assist") if name in FILE_WRITES else ("", ask, "deny")
            if not project or permission not in options:
                raise ValueError("项目工具权限无效")
            if permission:
                store.save(category, name, permission)
            else:
                store.delete(category, name)
        return {"ok": True}
    except ValueError as error:
        return {"ok": False, "error": str(error)}


def _string(request, name, default=None):
    value = request.get(name, default)
    if not isinstance(value, str):
        raise ValueError(f"字段 {name} 无效")
    value.encode()
    return value


def _automation_action(store, task, caps, request, *, providers=None):
    action = request.get("action")
    planning, cron = caps.planning, caps.collaboration.cron
    record = None
    if action in ("todo_add", "todo_status"):
        items = planning.todo_items()
        content = _string(request, "content")
        if action == "todo_add":
            items.append({"content": content, "status": "pending"})
        else:
            index, status = request.get("index"), request.get("status")
            if (type(index) is not int or not 0 <= index < len(items) or items[index]["content"] != content
                    or status not in (*STATES, None)):
                raise ValueError("待办记录已变化或状态无效")
            if status is None:
                items.pop(index)
            else:
                if status == "in_progress":
                    for item in items:
                        if item["status"] == "in_progress":
                            item["status"] = "pending"
                items[index]["status"] = status
        planning.todo_write(items)
    elif action == "task_create":
        record = planning.create(_string(request, "subject"), _string(request, "description", ""))
    elif action == "task_dependency":
        record = planning.update(_string(request, "key"), [_string(request, "dependency")])
    elif action == "task_claim":
        record = planning.claim(_string(request, "key"))
    elif action == "task_complete":
        record = planning.complete(_string(request, "key"))
    elif action == "cron_create":
        model, one_shot = _string(request, "model"), request.get("one_shot", True)
        models = store.settings("models")
        if providers:
            models = providers.connections(models)
        if model not in models or type(one_shot) is not bool:
            raise ValueError("请选择用于执行计划的模型连接")
        expected = _string(request, "expected_next_run") if "expected_next_run" in request else None
        record = describe_schedule(cron.add(_string(request, "label"), _string(request, "expression"),
                                            _string(request, "payload"), one_shot=one_shot,
                                            expected_next_run=expected))
        store.save("cron_connections", str(task), model)
    elif action == "cron_remove":
        if not cron.remove(_string(request, "key")):
            raise ValueError("找不到计划")
    elif action == "goal_clear":
        record = caps.goal.clear()
        store.event(task, None, "goal_status", record)
    else:
        raise ValueError("自动化操作无效")
    return {"ok": True, "record": record}
