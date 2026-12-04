"""Desktop search preferences and per-conversation budget reminders."""

import re
from decimal import Decimal

import httpx

from ..tools.coding import http_url, search_location, search_results

PREFERENCE_OPERATIONS = {"search_get", "search_save", "search_test", "budget_get", "budget_save"}
EMPTY_BUDGET = {"cost": "", "currency": "CNY", "rounds": 0}


def budget_for(store, task=None):
    limits = store.settings("task_limits")
    return limits.get(str(task), limits.get("defaults", EMPTY_BUDGET))


async def preferences(store, client, operation, request):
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
        return {"ok": True, "defaults": limits.get("defaults", EMPTY_BUDGET), "override": limits.get(str(task))}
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
        store.save("task_limits", str(task) if task is not None else "defaults",
                   {"cost": cost, "currency": currency.upper(), "rounds": rounds})
    for task_id in [task] if task is not None else [item["id"] for item in store.task_catalog()]:
        store.event(task_id, None, "budget_updated", {})
    return {"ok": True, "budget": budget_for(store, task)}
