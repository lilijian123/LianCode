import asyncio
import json
import re
from contextlib import asynccontextmanager
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import timedelta
from functools import partial
from hashlib import sha256
from time import monotonic
from weakref import WeakKeyDictionary

import httpx
from jsonschema import SchemaError, ValidationError
from jsonschema.validators import validator_for
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from referencing import Registry
from referencing.exceptions import Unresolvable

from ..preferences import workbench_settings
from ..tools import ToolOutcome, schema
from ..tools.permissions import PermissionDenied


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


# Definitions are short-lived and scoped to this Store. No permissions, arguments,
# server results or open sessions are cached.
_CACHE = WeakKeyDictionary()
CACHE_SECONDS = 60
DISCOVER = "discover_mcp_tools"


@dataclass
class _Catalog:
    configuration: dict
    stamp: tuple
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    expires: float = 0
    tools: list = field(default_factory=list)


def _stamp(store, name):
    return store.setting_stamp("workbench", "mcp_enabled"), store.setting_stamp("mcp", name)


def _enabled(store):
    entries = store.settings("mcp") if workbench_settings(store)["mcp_enabled"] else {}
    enabled = {name: entry for name, entry in entries.items()
               if isinstance(entry, dict) and entry.get("enabled") and isinstance(entry.get("endpoint"), str)}
    cached = _CACHE.setdefault(store, {})
    for name, slot in list(cached.items()):
        if enabled.get(name) != slot.configuration or slot.stamp != _stamp(store, name):
            cached.pop(name, None)
    return enabled


async def discover_configured_mcp(store, event, *, only=None):
    """Resolve selected servers concurrently. A failed refresh never falls back to stale tools."""
    entries = _enabled(store)
    cache = _CACHE[store]
    slots = asyncio.Semaphore(4)

    async def resolve(name, entry):
        slot = cache.setdefault(name, _Catalog(entry, _stamp(store, name)))
        async with slot.lock:
            if cache.get(name) is not slot:
                return None
            if monotonic() >= slot.expires:
                try:
                    async with slots, asyncio.timeout(20):
                        if _enabled(store).get(name) != entry or cache.get(name) is not slot:
                            return None
                        tools = await discover(entry["endpoint"])
                    if not all(isinstance(item, dict) and isinstance(item.get("name"), str)
                               and isinstance(item.get("inputSchema"), dict) for item in tools):
                        raise ValueError("MCP 工具目录无效")
                except Exception as error:
                    event("mcp_discovery_error", {"connection": name, "error": failure_detail(error)})
                    return None
                if _enabled(store).get(name) != entry or cache.get(name) is not slot:
                    return None
                slot.tools = tools
                slot.expires = monotonic() + CACHE_SECONDS
            return name, {**entry, "tools": deepcopy(slot.tools)}

    results = await asyncio.gather(*(resolve(name, entry) for name, entry in entries.items()
                                     if only is None or name in only))
    return dict(item for item in results if item is not None)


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
        alias = spec["function"]["name"]
        entry = remote[alias]
        send = partial(_send_external, entry, event=registry.event, store=store, alias=alias,
                       stamp=_stamp(store, entry[0]))
        registry.add(spec, f"MCP/{entry[0]}", True, send,
                     validate=partial(validate_arguments, entry[2]["inputSchema"]), action="remote",
                     approval_preview=partial(approval_preview, entry))


class MCPDirectory:
    """Turn-local registry. Only the requesting scope learns the discovered tool names."""

    def __init__(self, registry, store):
        self.registry, self.store = registry, store
        self.servers = set(_enabled(store))
        self.pending = set()
        self.listed = False

    def server_for(self, alias):
        match = re.fullmatch(r"mcp_(.+)_[0-9a-f]{16}", alias)
        if match and match[1] in self.servers and alias not in self.registry.disabled:
            return match[1]
        return None

    def declared(self, names):
        return {name for name in names if self.server_for(name)}

    async def load(self, requested):
        # Re-read enabled settings even on a cache hit: a conversation can outlive the configuration.
        entries = await discover_configured_mcp(self.store, self.registry.event, only=requested)
        register_mcp(self.registry, self.store, connections=entries)
        disabled = self.registry.disabled.union(self.store.settings("disabled_tools"))
        return set(_connection_tools(entries, disabled))

    def offer(self, allowed):
        """Expose discovery, not the whole catalogue, to an unrestricted interactive model."""
        if not self.servers or DISCOVER in self.registry.disabled:
            return

        async def select(arguments):
            if DISCOVER in self.store.settings("disabled_tools"):
                raise PermissionDenied("已停用 MCP 工具发现")
            requested = {arguments["connection"]} if arguments["connection"] else self.servers
            names = await self.load(requested)
            if not names:
                return ToolOutcome("所选连接没有可用工具，请检查连接状态与工具设置", "failed")
            # An additional call in the same batch was not offered these definitions yet.
            self.pending.update(names)
            return "已加载下列工具，下一次请求将附带参数定义：\n" + "\n".join(sorted(names))

        spec = schema(DISCOVER, "任务需要外部服务时，先按连接加载 MCP 工具目录。仅获取定义，不调用远程工具。",
                      {"connection": {"type": "string", "description": "连接名，留空查询所有启用的连接",
                                      "enum": ["", *sorted(self.servers)], "default": ""}})
        self.registry.add(spec, "MCP 目录", False, select)
        allowed.add(DISCOVER)

    async def schemas(self, allowed, *, prompt=""):
        # Eagerly resolve only explicit catalogue requests and declared dependencies.
        # Every ordinary prompt can still discover tools without an MCP keyword.
        if DISCOVER in allowed and self.pending:
            allowed.update(self.pending)
            self.pending.clear()
        if DISCOVER in allowed and not self.listed and re.fullmatch(
            r"(?:/mcp(?:\s+list)?|(?:请)?(?:检查|列出|查看|刷新)\s*MCP\s*工具(?:目录|列表)?)[。？?]?",
            prompt.strip(), re.I,
        ):
            self.listed = True
            allowed.update(await self.load(self.servers))
        required = self.declared(allowed)
        if required:
            available = await self.load({self.server_for(name) for name in required})
            missing = required - available
            if missing and DISCOVER not in allowed:
                raise ValueError("所需的 MCP 工具不可用，请检查连接或工具设置")
            allowed.difference_update(missing)
        return self.registry.schemas(allowed)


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


async def _send_external(entry, arguments, event, store, alias, stamp):
    connection, endpoint, tool = entry
    current = _enabled(store).get(connection)
    if (not current or current["endpoint"] != endpoint or stamp != _stamp(store, connection)
            or alias in store.settings("disabled_tools")):
        raise PermissionDenied("MCP 连接已变更或工具已停用，请重新选择")
    name = f"{connection}/{tool['name']}"
    event("tool", {"name": name, "summary": "正在调用 MCP 服务端"})
    try:
        async with _mcp_session(endpoint) as session:
            response = await session.call_tool(tool["name"], arguments)
    except asyncio.CancelledError:
        event("tool", {"name": name, "summary": "已请求取消，服务端操作状态未确认"})
        raise
    except Exception as error:
        _CACHE[store].pop(connection, None)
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
