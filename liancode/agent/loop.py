"""Model and tool loop. Persistence and application scheduling are supplied by the caller."""

import asyncio
import json
from collections.abc import Callable
from dataclasses import dataclass

import httpx

from ..memory.context import ContextLimit, context, context_measurement
from ..tools import BUILTINS, ToolOutcome
from .hooks import Hooks
from .model import (
    IMAGE_ALLOWANCE, IncompleteModelStream, ModelContextOverflow, advertised_tools,
    model_message, response_reserve, retry_model, stream, transient_model_error,
)


@dataclass(frozen=True)
class ToolJournal:
    start: Callable[[dict], None]
    record: Callable[[dict], None]
    finish: Callable[[], None]


class RunHalted(Exception):
    """A known non-success result, not a transport or model failure."""

    def __init__(self, reason, detail):
        super().__init__(detail)
        self.reason = reason
        self.status = {"failed": "失败", "paused": "已暂停", "denied": "已拒绝", "cancelled": "已停止"}[reason]


class AgentLoop:
    def __init__(self, client, hooks=None, *, fallback=None):
        self.client = client
        self.hooks = hooks if hooks is not None else Hooks()
        self.fallback = fallback
        self._failed_over = False

    def active_model(self, config, images):
        if self._failed_over and self.fallback and (not images or self.fallback[1].vision):
            return self.fallback[1]
        return config

    async def request(self, config, secret, messages, schemas, event, emit, *, replan=None, on_estimate=None):
        has_images = any(isinstance(message.get("content"), list) for message in messages)
        usable_fallback = self.fallback and (not has_images or self.fallback[1].vision)

        async def send(client, connection, credential):
            request = await self.hooks.dispatch("BeforeModelRequest", {"messages": messages})
            advertised = advertised_tools(connection, schemas)
            message, usage = await retry_model(
                lambda: stream(client, connection, credential, request["messages"], advertised, emit,
                               on_estimate=on_estimate),
                connection.retries, event)
            if connection.tool_calling is False and message.pop("tool_calls", None):
                event("model_tools_unsupported", {"model": connection.model})
            return message, usage

        if not self._failed_over or not usable_fallback:
            try:
                return await send(self.client, config, secret)
            except (httpx.HTTPError, IncompleteModelStream) as error:
                if not usable_fallback or not transient_model_error(error):
                    raise
                self._failed_over = True
                backup = self.fallback[1]
                event("model_fallback", {"connection": backup.name, "model": backup.model, "from": config.name})
        client, backup, key = self.fallback
        if replan:
            messages, schemas = await replan(backup)
        message, usage = await send(client, backup, key)
        return message, dict(usage, connection=backup.name, model=backup.model, context_limit=backup.context_tokens)

    async def loop(self, config, secret, rules, history, schemas, invoke, event, emit, save, prepare=None,
                   *, journal: ToolJournal | None = None, images=(), steer=None, drain=None,
                   reminder=None, before_stop=None, max_rounds=None):
        tool_batches = 0
        rounds = 0
        recover_context = False
        last_failure = None
        repeats = 0
        while max_rounds is None or rounds < max_rounds:
            if steer and steer():
                history.extend(steer(True))
                last_failure = None
            if drain and (notes := drain()):
                save([{"role": "user", "content": "后台任务完成\n" + notes, "origin": "internal"}])
            messages = measurement = raw_estimate = None
            reserve = correction = 0
            planned = self.active_model(config, images)

            def estimate(tokens):
                nonlocal raw_estimate
                if raw_estimate is None:  # A transient retry repeats the same request.
                    raw_estimate = tokens
                    report = context_measurement(*measurement, wire_tokens=max(1, tokens + correction))
                    report["response_reserved"] = reserve
                    event("context_window", report)

            async def plan(connection, *, replay=False):
                nonlocal messages, measurement, raw_estimate, reserve, correction
                advertised = advertised_tools(connection, schemas)
                if callable(advertised):
                    advertised = await advertised()
                reserve = response_reserve(connection)
                budget = connection.context_tokens - reserve - IMAGE_ALLOWANCE * len(images)
                if prepare:
                    messages, context_rules, memory, percent, correction = await prepare(
                        connection, advertised, budget, force=recover_context and not replay, replay=replay)
                    if journal:
                        measurement = (messages, advertised, context_rules, memory, connection.context_tokens, percent)
                        raw_estimate = None
                else:
                    visible = [model_message(connection, advertised, item) for item in history]
                    messages = context(rules, visible, advertised, budget)
                if not images:
                    return messages, advertised
                index = next(i for i in range(len(messages) - 1, -1, -1) if messages[i]["role"] == "user")
                parts = [{"type": "text", "text": messages[index]["content"]}]
                parts.extend({"type": "image_url", "image_url": {"url": image}} for image in images)
                outgoing = list(messages)
                outgoing[index] = dict(messages[index], content=parts)
                return outgoing, advertised

            outgoing, advertised = await plan(planned)

            async def replan(connection):
                if connection is planned:
                    return outgoing, advertised
                # Re-select from the saved history; a replay must not run a second summary or any tool.
                return await plan(connection, replay=True)

            partial = []
            thinking = []
            thinking_ms = 0

            def relay(kind, value):
                nonlocal thinking_ms
                if kind == "text":
                    partial.append(value)
                    emit(kind, value)
                else:
                    if kind == "reasoning_delta":
                        thinking.append(value["text"])
                    if kind == "reasoning_end":
                        thinking_ms = value["elapsed_ms"]
                    event(kind, value)

            try:
                options = {"replan": replan} if self.fallback else {}
                if measurement:
                    options["on_estimate"] = estimate
                message, usage = await self.request(config, secret, outgoing, advertised, event, relay, **options)
            except ModelContextOverflow as error:
                event("usage", {})
                if not prepare or recover_context:
                    raise ContextLimit(str(error)) from error
                event("compaction", {"status": "模型窗口已满，正在压缩后重试"})
                recover_context = True
                continue
            except (asyncio.CancelledError, httpx.HTTPError, ValueError, KeyError, TypeError) as error:
                event("usage", {})
                if partial or thinking:
                    interrupted = {"role": "assistant", "content": "".join(partial)}
                    if thinking:
                        interrupted["thinking"] = {"text": "".join(thinking), "elapsed_ms": thinking_ms}
                    save([interrupted])
                if isinstance(error, IncompleteModelStream):
                    event("model_incomplete", {"has_text": bool(partial)})
                raise
            event("usage", usage)
            if raw_estimate is not None and (input_tokens := usage.get("prompt_tokens")) is not None:
                limit = usage.get("context_limit", config.context_tokens)
                actual = context_measurement(*measurement, wire_tokens=input_tokens)
                event("context_window", dict(actual, limit=limit, estimated=False, response_reserved=reserve,
                                             connection=usage.get("connection", config.name),
                                             model=usage.get("model", config.model),
                                             correction_tokens=input_tokens - raw_estimate,
                                             cached_tokens=usage.get("cached_tokens")))
            rounds += 1
            recover_context = False
            group = [message]
            calls = message.get("tool_calls", [])
            parsed = []
            for call in calls:
                function = call["function"]
                raw = function["arguments"]
                try:
                    arguments = json.loads(raw)
                    if not isinstance(arguments, dict):
                        raise ValueError("expected a JSON object")
                except ValueError:
                    # Some providers validate the stored tool-call arguments on the next request.
                    function["arguments"], arguments = "{}", None
                parsed.append((arguments, raw))
            durable = bool(calls and journal)
            if durable:
                journal.start(message)
            if calls:
                tool_batches += 1
            pause = ""
            try:
                for index, (call, (arguments, raw)) in enumerate(zip(calls, parsed)):
                    name = call["function"]["name"]
                    tool_result = {"role": "tool", "tool_call_id": call["id"]}
                    failure = None
                    if pause:
                        # Complete the batch with definite non-execution receipts, not unknown effects.
                        result = "任务已暂停，此工具未执行。"
                    elif steer and steer():
                        result = "用户已发出转向指令，本次尚未开始的工具调用未执行。"
                    elif arguments is None:
                        result = "工具参数必须是一个完整的 JSON 对象。请纠正参数后重新调用此工具。"
                        event("model_format_retry", {"tool": name})
                        failure = (name, raw.strip(), "malformed", result)
                    else:
                        outcome = await invoke(name, arguments, call_id=call["id"])
                        if isinstance(outcome, ToolOutcome):
                            result = outcome.output
                            if outcome.resource is not None:
                                tool_result["evidence"] = {"name": name, "path": outcome.resource, "status": outcome.status}
                            if outcome.status != "completed":
                                if outcome.status == "paused":
                                    pause = "子任务已暂停，请查看工具详情后继续。"
                                failure = (name, json.dumps(arguments, sort_keys=True), outcome.status,
                                           outcome.error_digest or result)
                        else:
                            result = outcome
                    if failure is not None:
                        repeats = repeats + 1 if failure == last_failure else 1
                        if repeats >= 3:
                            label = name if name in BUILTINS else "同一工具"
                            pause = f"{label} 连续 3 次以相同参数返回相同错误。请查看工具详情，调整后继续。"
                    last_failure = failure
                    if index == len(calls) - 1 and reminder and tool_batches % 3 == 0:
                        result += reminder()
                    tool_result["content"] = result
                    group.append(tool_result)
                    if durable:
                        journal.record(tool_result)
            except asyncio.CancelledError:
                if not durable:
                    for index, call in enumerate(calls[len(group) - 1:]):
                        detail = "工具执行时收到停止，请检查已落盘结果" if index == 0 else "任务停止，此工具未执行"
                        group.append({"role": "tool", "tool_call_id": call["id"], "content": detail})
                    save(group)
                raise
            finally:
                if durable:
                    journal.finish()
            if not durable:
                save(group)
            history.extend(group)
            if pause:
                raise RunHalted("paused", pause)
            if len(group) == 1:
                if steer and steer():
                    continue
                observed = [*messages, message]
                follow_up = ""
                if before_stop:
                    stop = await before_stop(observed)
                    if stop.action in ("denied", "failed"):
                        raise RunHalted(stop.action, stop.reason)
                    if stop.action == "pause":
                        raise RunHalted("paused", stop.reason)
                    if stop.action == "impossible":
                        raise RunHalted("failed", "目标无法完成，请查看目标详情。")
                    if stop.action == "block":
                        follow_up = stop.reason
                decision = await self.hooks.dispatch("Stop", {"message": message, "history": observed, "continue": follow_up})
                if follow_up := decision["continue"]:
                    steering = {"role": "user", "content": follow_up, "origin": "internal"}
                    save([steering])
                    history.append(steering)
                    continue
                return message["content"]
        raise RunHalted("paused", f"已达到本次执行的 {max_rounds} 轮上限，可从当前进度继续。")
