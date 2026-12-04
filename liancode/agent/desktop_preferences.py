"""Desktop search preferences and per-conversation budget reminders."""

import os
import re
import subprocess
import sys
from decimal import Decimal
from pathlib import Path
from time import time

import httpx

from ..tools.coding import http_url, search_location, search_results
from ..preferences import valid_preference, workbench_settings

PREFERENCE_OPERATIONS = {"search_get", "search_save", "search_test", "budget_get", "budget_save",
                         "settings_get", "settings_save", "runtime_info", "open_storage", "snapshot_cleanup"}
EMPTY_BUDGET = {"cost": "", "currency": "CNY", "rounds": 0}


def budget_for(store, task=None):
    limits = store.settings("task_limits")
    return limits.get(str(task), limits.get("defaults", EMPTY_BUDGET))


def run_budget(store):
    return store.settings("task_limits").get("run_defaults", EMPTY_BUDGET)


async def preferences(store, client, operation, request):
    if operation == "settings_get":
        return {"ok": True, "settings": workbench_settings(store)}
    if operation == "settings_save":
        key, value = request.get("key"), request.get("value")
        if not valid_preference(key, value):
            return {"ok": False, "error": "invalid_request"}
        store.save("workbench", key, value)
        return {"ok": True, "value": value}
    if operation in ("runtime_info", "open_storage"):
        database = store.path.resolve()
        config = Path(os.environ.get("LIANCODE_HARNESS_HOME") or Path.home() / ".harness").resolve()
        if operation == "runtime_info":
            return {"ok": True, "database": str(database), "config": str(config),
                    "diagnostic": {"service": "connected", "python": sys.version.split()[0],
                                   "database_exists": database.is_file(), "config_exists": config.is_dir(),
                                   "recent_events": store.diagnostic_events()}}
        kind = request.get("kind")
        if kind not in ("database", "config"):
            return {"ok": False, "error": "invalid_request"}
        directory = database.parent if kind == "database" else config
        try:
            directory.mkdir(parents=True, exist_ok=True)
            if os.name == "nt":
                os.startfile(directory)
            else:
                subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(directory)])
        except OSError as error:
            return {"ok": False, "error": str(error)}
        return {"ok": True}
    if operation == "snapshot_cleanup":
        days = workbench_settings(store)["snapshot_days"]
        database = store.path.resolve()
        folder = database.with_name(database.name + ".checkpoints")
        cutoff = time() - days * 86400
        try:
            expired = [file for file in folder.glob("*.zip") if days and file.stem.isdecimal()
                       and file.is_file() and file.stat().st_mtime < cutoff and store.round_checkpoint(int(file.stem))]
            if request.get("confirm") is True:
                for file in expired:
                    file.unlink()
                    store.expire_round_checkpoint(int(file.stem))
            return {"ok": True, "count": len(expired)}
        except OSError as error:
            return {"ok": False, "error": str(error)}
    if operation.startswith("search_"):
        configured = store.settings("network").get("searxng_url", "")
        if operation == "search_get":
            return {"ok": True, "configured": configured, "effective": search_location(configured)}
        endpoint = request.get("endpoint")
        if not isinstance(endpoint, str) or len(endpoint) > 2048:
            return {"ok": False, "error": "invalid_request"}
        endpoint = endpoint.strip()
        if operation == "search_test":
            results, error = await search_results(client, search_location(endpoint), "LianCode", 1)
            return {"ok": True, "error": error, "count": len(results)}
        if endpoint:
            try:
                url = http_url(endpoint)
                if url.query or url.fragment:
                    raise ValueError
                endpoint = str(url).rstrip("/")
            except (ValueError, httpx.InvalidURL):
                return {"ok": False, "error": "请输入不含凭据和查询参数的 SearXNG HTTP(S) 地址"}
        store.save("network", "searxng_url", endpoint)
        return {"ok": True, "configured": endpoint, "effective": search_location(endpoint)}

    task = request.get("task")
    if task is not None and (type(task) is not int or not 0 < task < 2**53 or not store.task_details(task)):
        return {"ok": False, "error": "task_not_found"}
    if operation == "budget_get":
        limits = store.settings("task_limits")
        return {"ok": True, "defaults": limits.get("defaults", EMPTY_BUDGET), "override": limits.get(str(task)),
                "run_defaults": limits.get("run_defaults", EMPTY_BUDGET)}
    scope = request.get("scope", "session")
    if scope not in ("session", "run") or scope == "run" and task is not None:
        return {"ok": False, "error": "invalid_request"}
    budget = request.get("budget")
    if budget is None and task is not None:
        store.delete("task_limits", str(task))
    else:
        if not isinstance(budget, dict):
            return {"ok": False, "error": "invalid_request"}
        cost, currency, rounds = budget.get("cost", ""), budget.get("currency", ""), budget.get("rounds", 0)
        if (not isinstance(cost, str) or cost and not re.fullmatch(r"[0-9]{1,12}(?:\.[0-9]{1,8})?", cost)
                or not isinstance(currency, str) or not re.fullmatch(r"[A-Za-z]{3}", currency)
                or type(rounds) is not int or not 0 <= rounds <= 100_000):
            return {"ok": False, "error": "费用填写非负数字和三位币种代码，轮次填写非负整数"}
        cost = cost if cost and Decimal(cost) > 0 else ""
        key = "run_defaults" if scope == "run" else str(task) if task is not None else "defaults"
        store.save("task_limits", key,
                   {"cost": cost, "currency": currency.upper(), "rounds": rounds})
    for task_id in [task] if task is not None else [item["id"] for item in store.task_catalog()]:
        store.event(task_id, None, "budget_updated", {})
    return {"ok": True, "budget": run_budget(store) if scope == "run" else budget_for(store, task)}
