import asyncio
import json
from contextlib import asynccontextmanager
from datetime import timedelta
from functools import partial
from hashlib import sha256

import httpx
from jsonschema import SchemaError, ValidationError
from jsonschema.validators import validator_for
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from referencing import Registry
from referencing.exceptions import Unresolvable

from ..tools import ToolOutcome


@asynccontextmanager
async def _mcp_session(endpoint):
    async with httpx.AsyncClient(timeout=20) as client:
        async with streamable_http_client(endpoint, http_client=client) as (reader, writer, _):
            async with ClientSession(reader, writer, read_timeout_seconds=timedelta(seconds=20)) as session:
                await session.initialize()
                yield session


async def discover(endpoint):
    tools = []
    async with _mcp_session(endpoint) as session:
        cursor = None
        while True:
            page = await session.list_tools(cursor=cursor)
            tools.extend(tool.model_dump(mode="json") for tool in page.tools)
            cursor = page.nextCursor
            if not cursor:
                return tools


async def discover_configured_mcp(store, event):
    connections = {}
    for name, entry in store.settings("mcp").items():
        if not entry["enabled"]:
            continue
        try:
            tools = await discover(entry["endpoint"])
        except Exception as error:
            event("mcp_discovery_error", {"connection": name, "error": failure_detail(error)})
        else:
            connections[name] = {**entry, "tools": tools}
    return connections


def _connection_tools(connections, disabled=()):
    tools = {}
    for connection, entry in connections.items():
        if not entry["enabled"]:
            continue
        for tool in entry.get("tools", []):
            identity = sha256(tool["name"].encode()).hexdigest()[:16]
            alias = f"mcp_{connection}_{identity}"
            if alias not in disabled:
                tools[alias] = (connection, entry["endpoint"], tool)
    return tools


def external_tools(store, include_disabled=False):
    disabled = () if include_disabled else store.settings("disabled_tools")
    return _connection_tools(store.settings("mcp"), disabled)


def external_schemas(tools):
    return [{"type": "function", "function": {
        "name": alias, "description": f"{connection} · {tool['name']} · {tool.get('description') or ''}",
        "parameters": tool["inputSchema"],
    }} for alias, (connection, _, tool) in tools.items()]


def register_mcp(registry, store, *, connections=None):
    remote = _connection_tools(store.settings("mcp") if connections is None else connections)
    for spec in external_schemas(remote):
        entry = remote[spec["function"]["name"]]
        registry.add(spec, f"MCP/{entry[0]}", True, partial(_send_external, entry, event=registry.event),
                     validate=partial(validate_arguments, entry[2]["inputSchema"]), action="remote",
                     approval_preview=partial(approval_preview, entry))


def validate_arguments(definition, arguments):
    if not isinstance(arguments, dict):
        raise ValidationError("参数必须是 JSON 对象")
    try:
        validator = validator_for(definition)
        validator.check_schema(definition)
        validator(definition, registry=Registry()).validate(arguments)
    except (SchemaError, Unresolvable, TypeError) as error:
        raise ValueError("MCP 工具定义无效 · 请检查参数 Schema 与本地引用") from error


def approval_preview(entry, arguments):
    connection, endpoint, tool = entry
    return (f"MCP 工具 {connection}/{tool['name']}\n服务端：{endpoint}\n"
            f"参数：{json.dumps(arguments, ensure_ascii=False)}\n调用将把这些参数发送给服务端。")


async def _send_external(entry, arguments, event):
    connection, endpoint, tool = entry
    name = f"{connection}/{tool['name']}"
    event("tool", {"name": name, "summary": "正在调用 MCP 服务端"})
    try:
        async with _mcp_session(endpoint) as session:
            response = await session.call_tool(tool["name"], arguments)
    except asyncio.CancelledError:
        event("tool", {"name": name, "summary": "已请求取消，服务端操作状态未确认"})
        raise
    except Exception as error:
        result, status = f"MCP 调用失败 · {name} · {failure_detail(error)}", "failed"
    else:
        result, status = response.model_dump_json(), "completed"
        if response.isError:
            result, status = "服务端返回工具失败 · " + result, "failed"
    event("tool", {"name": name, "summary": result[:2000]})
    return ToolOutcome(result, status)


def failure_detail(error):
    if isinstance(error, BaseExceptionGroup):
        return " / ".join(failure_detail(item) for item in error.exceptions)
    if isinstance(error, httpx.HTTPStatusError):
        return f"HTTP {error.response.status_code}"
    return str(error) or type(error).__name__
