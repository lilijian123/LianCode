"""Extension settings and project memory on the desktop session connection."""

import asyncio
import re

import httpx

from ..extensions import discover, failure_detail
from ..memory.project import prepare_project_memory, read_project_memories
from .desktop_tools import desktop_tools_operation


EXTENSION_FIELDS = {"skills": ("description", "body"), "agents": ("role",), "mcp": ("endpoint",)}
EXTENSION_OPERATIONS = (
    "list_extensions", "save_extension", "delete_extension", "test_mcp",
    "list_memory", "save_memory", "delete_memory",
)


async def respond_extensions(store, operation, request):
    invalid = {"ok": False, "error": "invalid_request"}
    project = request.get("project")
    if operation == "list_extensions":
        catalog = desktop_tools_operation(store, "tool_catalog", {
            "project": "" if project is None else project, "task": request.get("task"),
        })
        if not catalog["ok"]:
            return catalog
        return {"ok": True, "extensions": {key: store.settings(key) for key in EXTENSION_FIELDS},
                "tools": [entry["name"] for entry in catalog["tools"]]}
    if operation.endswith("_memory"):
        paths = [*store.settings("ui").get("projects", []), *store.projects()]
        if not isinstance(project, str) or project not in paths:
            return {"ok": False, "error": "project_not_found"}
        if operation == "list_memory":
            return await asyncio.to_thread(_memory, store, operation, project, request)
        return _memory(store, operation, project, request)

    category, name = request.get("category"), request.get("name")
    if not isinstance(category, str) or category not in EXTENSION_FIELDS or not isinstance(name, str):
        return invalid
    entries = store.settings(category)
    previous = entries.get(name)
    missing = {"ok": False, "error": "extension_not_found"}
    if operation == "delete_extension":
        if previous is None:
            return missing
        store.delete(category, name)
        return {"ok": True}
    if operation == "test_mcp":
        if category != "mcp":
            return invalid
        if previous is None:
            return missing
        try:
            async with asyncio.timeout(60):
                tools = await discover(previous["endpoint"])
        except Exception as error:
            detail = "请求超时" if isinstance(error, TimeoutError) else failure_detail(error)
            return {"ok": True, "connected": False, "message": f"MCP 连接失败 · {detail}"}
        current = store.settings(category).get(name)
        if current is not None and current["endpoint"] == previous["endpoint"]:
            store.save(category, name, dict(current, tools=tools))
        return {"ok": True, "connected": True, "tools": tools, "message": "MCP 连接成功"}

    record, editing = request.get("record"), request.get("editing", False)
    if type(editing) is not bool or not isinstance(record, dict) or type(record.get("enabled")) is not bool:
        return invalid
    if editing and previous is None:
        return missing
    if not editing and previous is not None:
        return {"ok": False, "error": "extension_exists"}
    bad_extension = {"ok": False, "error": "invalid_extension"}
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,30}", name):
        return bad_extension
    data = {"enabled": record["enabled"]}
    try:
        for field in EXTENSION_FIELDS[category]:
            value = record.get(field)
            if not isinstance(value, str) or not (value := value.strip()):
                return bad_extension
            value.encode()
            data[field] = value
        if category == "mcp":
            endpoint = httpx.URL(data["endpoint"])
            if endpoint.scheme not in ("http", "https") or not endpoint.host or endpoint.userinfo or endpoint.fragment:
                return bad_extension
            data["tools"] = previous.get("tools", []) if previous and data["endpoint"] == previous["endpoint"] else []
        if category == "agents":
            tools = record.get("tools")
            if not isinstance(tools, list) or any(not isinstance(tool, str) or not tool.strip() for tool in tools):
                return bad_extension
            for tool in tools:
                tool.encode()
            data["tools"] = list(dict.fromkeys(tools))
    except (ValueError, httpx.InvalidURL):
        return bad_extension
    store.save(category, name, data)
    return {"ok": True}


def _memory(store, operation, project, request):
    invalid = {"ok": False, "error": "invalid_request"}
    if operation == "list_memory":
        query = request.get("query", "")
        if not isinstance(query, str):
            return invalid
        return {"ok": True, "memories": read_project_memories(store, project, query, listing=True)}
    key = request.get("id")
    if key is not None and (type(key) is not int or not 0 < key < 2**53):
        return invalid
    if operation == "delete_memory":
        if key is None:
            return invalid
        store.delete_memory(project, key)
        return {"ok": True}
    record = request.get("record")
    if not isinstance(record, dict):
        return invalid
    title, body, enabled, pinned = (record.get(field) for field in ("title", "body", "enabled", "pinned"))
    if (not isinstance(title, str) or not isinstance(body, str) or not (body := body.strip())
            or type(enabled) is not bool or type(pinned) is not bool):
        return invalid
    try:
        title.encode()
        body.encode()
        note = prepare_project_memory("preference", title, body)
    except UnicodeEncodeError:
        return invalid
    except ValueError:
        return {"ok": False, "error": "memory_sensitive"}
    key = store.save_memory(project, key, note["title"], note["body"], enabled, pinned)
    return {"ok": True, "id": key} if key is not None else {"ok": False, "error": "memory_not_found"}
