"""Read-only desktop environment checks. Provider probes never run inference."""

import asyncio
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from time import perf_counter

import keyring

from ..extensions import discover
from ..preferences import workbench_settings
from ..tools.coding import search_location, search_results
from .model import KEYRING_SERVICE


async def _measure(identifier, label, check, suggestion):
    started = perf_counter()
    try:
        async with asyncio.timeout(8):
            status, detail = await check()
    except TimeoutError:
        status, detail = "error", "检查超时"
    except Exception:
        status, detail = "error", "无法完成检查"
    return {"id": identifier, "label": label, "status": status, "detail": detail,
            "elapsed_ms": round((perf_counter() - started) * 1000),
            **({"suggestion": suggestion} if status != "ok" else {})}


def _sqlite(store):
    with closing(store.connect()) as db:
        db.execute("PRAGMA busy_timeout=200")
        mode = db.execute("PRAGMA journal_mode").fetchone()[0].upper()
        db.execute("SELECT 1 FROM settings LIMIT 1").fetchone()
        try:
            db.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as error:
            if error.sqlite_errorcode not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                raise
            return "warning", f"{mode} · 可读，写锁暂时繁忙"
        db.rollback()
        return ("ok" if mode == "WAL" else "warning"), f"{mode} · 可读，可获取写锁"


def _git(project):
    options = {"capture_output": True, "text": True, "timeout": 3}
    if os.name == "nt":
        options["creationflags"] = subprocess.CREATE_NO_WINDOW
    version = subprocess.run(["git", "--version"], check=True, **options).stdout.strip()
    if not project:
        return "ok", version
    repo = subprocess.run(["git", "-C", project, "rev-parse", "--is-inside-work-tree"], **options)
    if repo.returncode or repo.stdout.strip() != "true":
        return "warning", f"{version} · 当前目录不是 Git 工作树"
    return "ok", f"{version} · 已识别项目工作树"


async def inspect_environment(store, providers, client, project):
    async def sidecar():
        return "ok", f"已连接 · Python {sys.version.split()[0]}"

    async def credentials():
        await asyncio.to_thread(keyring.get_password, KEYRING_SERVICE, "doctor:availability")
        return "ok", "系统凭据库可读取"

    async def provider_probe(provider):
        result = await providers.respond("provider_test", {"provider": provider, "model": None})
        if not result["ok"]:
            if result["error"] == "model_secret_required":
                return "warning", "缺少 API Key"
            return "error", "无法读取供应商凭据或配置"
        diagnostic = result["diagnostic"]
        status = diagnostic["http_status"]
        if status in (404, 405, 501):
            return "warning", f"HTTP {status} · 模型列表未验证"
        if diagnostic["error"] == "InvalidCredentials":
            return "error", f"HTTP {status} · 凭据校验失败"
        if diagnostic["error"]:
            return "error", diagnostic["error"]
        return "ok", f"HTTP {status} · 模型列表端点可达"

    async def provider_checks():
        try:
            async with asyncio.timeout(8):
                listing = await providers.respond("provider_list", {})
        except (TimeoutError, ValueError, OSError):
            listing = {"ok": False}
        if listing["ok"] and listing["providers"]:
            return await asyncio.gather(*[
                _measure(f"provider:{provider['id']}", provider["name"], lambda item=provider: provider_probe(item),
                         "在设置中检查 API Key、Base URL 和代理")
                for provider in listing["providers"]
            ])
        async def summary():
            return ("warning", "暂无供应商") if listing["ok"] else ("error", "无法读取供应商配置或凭据")
        return [await _measure("providers", "模型供应商", summary, "打开「设置 → 模型与供应商」检查配置")]

    async def mcp_probe(endpoint):
        tools = await discover(endpoint)
        return "ok", f"已连接 · {len(tools)} 个工具"

    async def mcp_checks():
        try:
            enabled = workbench_settings(store)["mcp_enabled"]
            endpoints = [(name, entry["endpoint"]) for name, entry in store.settings("mcp").items()
                         if enabled and entry["enabled"]]
        except sqlite3.Error:
            async def unavailable():
                return "warning", "无法读取 MCP 配置"
            return [await _measure("mcp", "MCP", unavailable, "检查 SQLite 状态后重试")]
        if endpoints:
            return await asyncio.gather(*[
                _measure(f"mcp:{name}", f"MCP · {name}", lambda url=endpoint: mcp_probe(url),
                         "检查服务地址和网络，并在扩展设置中测试连接")
                for name, endpoint in endpoints
            ])
        async def summary():
            return "ok", "无已启用的 MCP 服务" if enabled else "全局已关闭"
        return [await _measure("mcp", "MCP", summary, "检查扩展设置")]

    async def search():
        endpoint = search_location(store.settings("network").get("searxng_url", ""))
        _, error = await search_results(client, endpoint, "LianCode", 1)
        return ("warning", error) if error else ("ok", "SearXNG JSON 搜索可用")

    sidecar_row, database, keyring_row, git, vendors, mcp, web = await asyncio.gather(
        _measure("sidecar", "本地服务", sidecar, "打开启动日志检查 Sidecar"),
        _measure("sqlite", "SQLite", lambda: asyncio.to_thread(_sqlite, store), "等待写入完成后重试，或检查数据库目录权限"),
        _measure("keyring", "系统凭据库", credentials, "解锁或启用系统凭据库后重试"),
        _measure("git", "Git", lambda: asyncio.to_thread(_git, project), "检查 Git 安装和项目仓库"),
        provider_checks(), mcp_checks(),
        _measure("search", "联网搜索", search, "在设置中配置并测试 SearXNG；已有网址时可直接读取"),
    )
    return [sidecar_row, database, keyring_row, git, *vendors, *mcp, web]
