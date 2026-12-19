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
            **({"suggestion": suggestion} if status in ("warning", "error") and suggestion else {})}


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
    env = {key: value for key, value in os.environ.items()
           if key not in {"GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE"}}
    env.update(GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0", LC_ALL="C")
    # The desktop bridge holds stdin open and reads it until shutdown. On Windows
    # even Git's version probe can block if it inherits that pipe.
    options = {"stdin": subprocess.DEVNULL, "capture_output": True, "encoding": "utf-8",
               "errors": "replace", "env": env, "timeout": 3}
    if os.name == "nt":
        options["creationflags"] = subprocess.CREATE_NO_WINDOW
    step = "版本"
    try:
        result = subprocess.run(["git", "--version"], **options)
        version = result.stdout.strip()
        if result.returncode or not version.startswith("git version "):
            return "error", "无法获取 Git 版本，请检查安装和 PATH"
        if not project:
            return "ok", version
        step = "工作树"
        repo = subprocess.run(["git", "--no-pager", "-c", "core.fsmonitor=false", "-C", project,
                               "rev-parse", "--is-inside-work-tree"], **options)
    except FileNotFoundError:
        return "error", "未找到 Git，请检查安装和 PATH 后重启应用"
    except subprocess.TimeoutExpired:
        return "error", f"Git {step}检查超时（3 秒）"
    except OSError:
        return "error", "无法启动 Git，请检查可执行文件权限"

    if not repo.returncode:
        if repo.stdout.strip() == "true":
            return "ok", f"{version} · 已识别项目工作树"
        if repo.stdout.strip() == "false":
            return "warning", f"{version} · 当前目录不在工作树内，请选择项目工作目录"
    # Never persist raw stderr: it can include local paths or configuration.
    if repo.stderr.startswith("fatal: not a git repository (or any"):
        return "ok", f"{version} · 当前项目是普通目录，未使用 Git"
    if "detected dubious ownership" in repo.stderr:
        return "error", "仓库所有权与当前用户不符，Git 已拒绝访问"
    if "cannot change to" in repo.stderr:
        return "error", "无法访问项目目录，请检查路径与读取权限"
    return "error", f"无法读取 Git 仓库（退出码 {repo.returncode}），请检查仓库配置和权限"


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
        disabled = store.settings("disabled_tools")
        permissions = store.settings(f"permissions:{project}") if project else {}
        if "web_search" in disabled:
            return "disabled", "已在工具列表中全局关闭 web_search"
        if permissions.get("web_search") == "deny":
            return "disabled", "当前项目禁止使用 web_search"
        endpoint = search_location(store.settings("network").get("searxng_url", ""))
        if not endpoint:
            hint = "" if "fetch_url" in disabled or permissions.get("fetch_url") == "deny" else "。已有网址可直接读取"
            return "skipped", f"未配置 SearXNG，暂不能按关键词搜索{hint}"
        _, error = await search_results(client, endpoint, "LianCode", 1)
        return ("error", error) if error else ("ok", "SearXNG JSON 搜索可用")

    sidecar_row, database, keyring_row, git, vendors, mcp, web = await asyncio.gather(
        _measure("sidecar", "本地服务", sidecar, "打开启动日志检查 Sidecar"),
        _measure("sqlite", "SQLite", lambda: asyncio.to_thread(_sqlite, store), "等待写入完成后重试，或检查数据库目录权限"),
        _measure("keyring", "系统凭据库", credentials, "解锁或启用系统凭据库后重试"),
        _measure("git", "Git", lambda: asyncio.to_thread(_git, project), None),
        provider_checks(), mcp_checks(),
        _measure("search", "联网搜索", search, None),
    )
    return [sidecar_row, database, keyring_row, git, *vendors, *mcp, web]
