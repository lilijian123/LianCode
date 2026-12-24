import json

import httpx


class ContextLimit(Exception):
    pass


def size(value):
    return (len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) + 2) // 3


def context_measurement(messages, schemas, rules, memory, limit, compact_percent, *, wire_tokens=None):
    system = messages[0]
    summary_tokens = size(system["content"]) - size(rules)
    memory_tokens = size("\n\n检索到的项目记忆\n" + memory) - size("") if memory else 0
    tokens = {"system_and_rules": size(system) + size(schemas) - summary_tokens - memory_tokens,
              "memory": memory_tokens, "history": summary_tokens, "tool_outputs": 0}
    for message in messages[1:]:
        total = size(message)
        if message["role"] == "tool":
            tokens["tool_outputs"] += total
        elif "tool_calls" in message:
            history = size({key: value for key, value in message.items() if key != "tool_calls"})
            tokens["history"] += history
            tokens["tool_outputs"] += total - history
        else:
            tokens["history"] += total
    used = sum(tokens.values())
    if wire_tokens is not None and used != wire_tokens:
        # Protocol conversion, images and request hooks change the final total. Keep category
        # estimates non-negative, even if a hook removed most of the original request.
        if wire_tokens > used:
            tokens["history"] += wire_tokens - used
        else:
            tokens = {key: value * wire_tokens // used for key, value in tokens.items()}
            tokens["system_and_rules"] += wire_tokens - sum(tokens.values())
        used = wire_tokens
    tokens["remaining"] = max(0, limit - used)
    return {"input_tokens": used, "limit": limit, "estimated": True, "compact_percent": compact_percent,
            "breakdown": {key: {"tokens": value, "percent": value / max(used, limit) * 100}
                          for key, value in tokens.items()}}


def message_groups(records):
    groups = []
    for record in records:
        if record[1]["role"] == "tool" and groups:
            groups[-1].append(record)
        else:
            groups.append([record])
    return groups


def excerpt(value, limit):
    if len(value) <= limit:
        return value
    return value[:limit * 3 // 4] + "\n[已截断]\n" + value[-(limit // 4):]


def compact_tool_context(message, limit):
    if message["role"] == "tool":
        return dict(message, content=excerpt(message["content"], limit))
    if "tool_calls" not in message:
        return message
    calls = []
    for call in message["tool_calls"]:
        function = call["function"]
        arguments = function["arguments"]
        if len(arguments) > limit:
            preview = json.dumps({"previous_arguments_excerpt": excerpt(arguments, limit)}, ensure_ascii=False)
            call = dict(call, function=dict(function, arguments=preview))
        calls.append(call)
    return dict(message, tool_calls=calls)


def supervised_context(identity, skill, memory, dag, decisions):
    sections = [identity, skill, f"检索到的项目记忆\n{memory}" if memory else ""]
    for label, records in (("当前 DAG", dag), ("未决策项", decisions)):
        if records:
            sections.append(label + "\n" + json.dumps(records, ensure_ascii=False, separators=(",", ":")))
    return "\n\n".join(filter(None, sections))


def context(rules, history, schemas, budget, *, correction=0):
    system = {"role": "system", "content": rules}
    available = budget - size(schemas) - size(system) - 32
    current = next(message for message in reversed(history) if message["role"] == "user")
    available -= size(current)
    if available < 0:
        raise ContextLimit("当前需求、项目规则和工具超过上下文预算，请缩短输入或调整模型预算")
    # Calibration only reduces optional history. The prompt and latest receipt notice take priority.
    hard_available = available
    available = max(0, available - max(0, correction))
    selected = []
    for group in reversed(message_groups(enumerate(history))):
        if group[0][1] is current:
            selected.append([current])
            continue
        messages = [message for _, message in group]
        cost = size(messages)
        calls = messages[0].get("tool_calls")
        if cost > available and calls:
            # Find the largest shared excerpt that fits, including IDs, JSON escaping and arguments.
            low, high = 4, available * 3
            while low <= high:
                limit = (low + high) // 2
                candidate = [compact_tool_context(item, limit) for _, item in group]
                candidate_cost = size(candidate)
                if candidate_cost <= available:
                    messages, cost = candidate, candidate_cost
                    low = limit + 1
                else:
                    high = limit - 1
        if cost > available:
            if calls and not selected:
                notice = f"\n最新一批 {len(calls)} 次工具调用的回执已截断。先核实结果，勿重复执行。"
                if size(notice) > hard_available:
                    raise ContextLimit("上下文不足以保留最新工具回执，请缩短输入或调整模型预算")
                system["content"] += notice
            if not any(row[0] is current for row in selected):
                selected.append([current])
            break
        available -= cost
        selected.append(messages)
    return [system, *(message for group in reversed(selected) for message in group)]


class SessionContext:
    def __init__(self, store, task, user_id, user_message):
        self.store = store
        self.task = task
        self.user_id = user_id
        self.user_message = user_message
        self.cutoff, self.summary = store.checkpoint(task) or (0, "")
        self.compaction_unavailable = False
        self.compaction_savings = 0

    async def prepare(self, rules, schemas, budget, summarize, event, force=False, *, save_checkpoint=None,
                      compact_percent=80, model_view=None, allow_summary=True, correction=0):
        records = self.store.message_records(self.task, self.cutoff)
        if model_view:
            records = [(key, model_view(message)) for key, message in records]
        fixed = size(rules) + size(schemas) + (size(self.user_message) if self.user_id <= self.cutoff else 0)
        threshold = budget * compact_percent // 100
        remaining = sum(size(message) for _, message in records)
        estimated = fixed + size(self.summary) + remaining
        above_threshold = estimated + correction > threshold or estimated > budget
        if allow_summary and (force or (not self.compaction_unavailable and above_threshold)):
            groups = message_groups(records)
            included = []
            source_budget = max(0, budget * 3 // 4 - size(self.summary) - 200)
            for group in groups[:-1]:
                if remaining + max(0, correction) <= budget * 2 // 5 and (not force or included):
                    break
                record_limit = min(1600, max(200, budget // 8))
                compacted_source = []
                for key, message in group:
                    item = dict(compact_tool_context(message, record_limit),
                                id=key, content=excerpt(message["content"], record_limit))
                    item.pop("thinking", None)
                    item.pop("reasoning_content", None)
                    compacted_source.append(item)
                cost = size(compacted_source)
                if cost > source_budget:
                    if source_budget < 200 or any(record["id"] != self.user_id for record in included):
                        break
                    names = [call["function"]["name"] for _, item in group for call in item.get("tool_calls", [])]
                    outputs = [f"[{item['id']}] {item['role']} {item['content']}" for item in compacted_source]
                    label = f"工具批次共 {len(names)} 次调用。工具：{', '.join(dict.fromkeys(names))}。\n"
                    digest = excerpt(label + "\n".join(outputs), source_budget - 100)
                    compacted_source = [{"id": group[-1][0], "role": group[0][1]["role"], "content": digest}]
                    cost = size(compacted_source)
                    if cost > source_budget:
                        break
                source_budget -= cost
                remaining -= sum(size(message) for _, message in group)
                included.extend(compacted_source)
            if any(record["id"] != self.user_id for record in included):
                if save_checkpoint is not None:
                    save_checkpoint()
                try:
                    summary = (await summarize(self.summary, included)).strip()
                    if not summary:
                        raise ValueError("模型未生成摘要")
                except (httpx.HTTPError, ValueError, TypeError, KeyError) as error:
                    self.compaction_unavailable = True
                    event("compaction", {"status": "摘要生成失败", "detail": type(error).__name__})
                else:
                    correction = 0
                    self.cutoff = included[-1]["id"]
                    limit = min(5500, budget // 4)
                    results = self.store.recent_tool_results(self.task, self.cutoff)
                    evidence = ""
                    while results:
                        table = "\n\n近期工具执行记录\n" + json.dumps(results, ensure_ascii=False, separators=(",", ":"))
                        if len(table) <= limit // 2:
                            evidence = table
                            break
                        results.pop(0)
                    summary = summary[:limit - len(evidence)] + evidence
                    retired = sum(size(message) for key, message in records if key <= self.cutoff and key != self.user_id)
                    self.compaction_savings = max(0, retired + size(self.summary) - size(summary))
                    self.summary = summary
                    self.store.save_checkpoint(self.task, self.cutoff, self.summary)
                    event("compaction", {"status": "已保存会话摘要", "through": self.cutoff, "count": len(included)})
                    records = [(key, message) for key, message in records if key > self.cutoff]
        if self.user_id <= self.cutoff:
            records.insert(0, (self.user_id, self.user_message))
        else:
            records = [(key, self.user_message if key == self.user_id else message) for key, message in records]
        if self.summary:
            available = budget - size(rules) - size(schemas) - size(self.user_message) - 100
            if available > 100:
                rules += "\n\n本任务以前的会话摘要\n" + excerpt(self.summary, available - 40)
        return context(rules, [message for _, message in records], schemas, budget, correction=correction)
