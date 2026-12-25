import asyncio
import json
import math
from dataclasses import dataclass
from decimal import Decimal
from email.utils import parsedate_to_datetime
from random import uniform
from time import monotonic, time

import httpx

from ..memory.context import size
from ..streaming import TextBuffer

KEYRING_SERVICE = "LianCode/model"
MODEL_CAPABILITIES = ("tool_calling", "vision", "reasoning")


class ModelContextOverflow(ValueError):
    pass


class IncompleteModelStream(ValueError):
    def __init__(self, started):
        super().__init__("模型输出中途截断，可从已保存的内容继续")
        self.started = started


@dataclass
class ModelConnection:
    name: str
    endpoint: str
    model: str
    protocol: str = "OpenAI Chat Completions"
    input_price: str = ""
    output_price: str = ""
    currency: str = ""
    units: int = 1_000_000
    context_tokens: int = 32_768
    max_rounds: int = 0  # Unattended runs only. Zero uses the default limit.
    retries: int = 1
    fallback: str = ""
    tool_calling: bool | None = None
    vision: bool | None = None
    reasoning: bool | None = None

    @property
    def url(self):
        endpoint = self.endpoint.rstrip("/")
        if self.protocol == "Anthropic Messages":
            return endpoint.removesuffix("/v1/messages").removesuffix("/v1") + "/v1/messages"
        return endpoint if endpoint.endswith("/chat/completions") else endpoint + "/chat/completions"


def anthropic_headers(secret):
    return {"x-api-key": secret, "anthropic-version": "2023-06-01"}


def _anthropic_payload(payload, messages, schemas, connection):
    history = []
    system = []
    for message in messages:
        role = message["role"]
        content = message.get("content")
        thinking = message.get("thinking", {})
        if role in ("system", "developer"):
            if content:
                system.append(content)
            continue
        if role == "assistant" and message.get("tool_calls") and thinking.get("connection") == connection and thinking.get("blocks"):
            blocks = thinking["blocks"]
        elif role == "tool":
            role = "user"
            blocks = [{"type": "tool_result", "tool_use_id": message["tool_call_id"], "content": content}]
        elif isinstance(content, list):
            blocks = []
            for block in content:
                if block["type"] == "text":
                    blocks.append(block)
                else:
                    header, data = block["image_url"]["url"].split(",", 1)
                    blocks.append({"type": "image", "source": {"type": "base64",
                                   "media_type": header.removeprefix("data:").removesuffix(";base64"), "data": data}})
        else:
            blocks = [{"type": "text", "text": content}] if content else []
            for call in message.get("tool_calls", []):
                function = call["function"]
                # Invalid tool JSON can originate in the provider and was already reported to the model.
                try:
                    arguments = json.loads(function["arguments"])
                except json.JSONDecodeError:
                    arguments = {}
                blocks.append({"type": "tool_use", "id": call["id"], "name": function["name"],
                               "input": arguments if isinstance(arguments, dict) else {}})
        if blocks:
            if history and history[-1]["role"] == role:
                history[-1]["content"].extend(blocks)
            else:
                history.append({"role": role, "content": blocks})
    payload.update(messages=history)
    payload.pop("stream_options")
    if system:
        payload["system"] = "\n\n".join(system)
    if schemas:
        payload["tools"] = [{"name": f["name"], "description": f.get("description", ""),
                             "input_schema": f["parameters"]} for item in schemas if (f := item["function"])]


def _anthropic_delta(record, usage):
    kind = record.get("type")
    if kind == "message_start":
        tokens = record["message"]["usage"]
        cached = tokens.get("cache_read_input_tokens")
        usage["prompt_tokens"] = (tokens["input_tokens"] + (cached or 0)
                                  + (tokens.get("cache_creation_input_tokens") or 0))
        if cached is not None:
            usage["cached_tokens"] = cached
    elif kind == "message_delta":
        usage["completion_tokens"] = record.get("usage", {}).get("output_tokens")
    elif kind == "content_block_start":
        block = record["content_block"]
        if block["type"] == "tool_use":
            return {"tool_calls": [{"index": record["index"], "id": block["id"],
                                    "function": {"name": block["name"]}}]}
        if block["type"] == "text":
            return {"content": block["text"]}
    elif kind == "content_block_delta":
        delta = record["delta"]
        if delta["type"] == "text_delta":
            return {"content": delta["text"]}
        if delta["type"] == "input_json_delta":
            return {"tool_calls": [{"index": record["index"], "function": {"arguments": delta["partial_json"]}}]}
    return {}


def connection_error(error):
    if isinstance(error, IncompleteModelStream):
        return str(error)
    if isinstance(error, httpx.HTTPStatusError):
        status = error.response.status_code
        if status in (401, 403):
            return "凭据校验失败，请检查密钥及模型访问权限"
        if status == 429:
            return "连接异常（HTTP 429），请检查限流或配额"
        if status in (400, 404):
            return f"连接异常（HTTP {status}），请检查端点、模型名称及协议"
        return f"连接异常（HTTP {status}），请检查服务状态"
    if isinstance(error, httpx.TimeoutException):
        return "连接异常（请求超时），请检查网络与服务状态"
    if isinstance(error, httpx.RequestError):
        return "连接异常，请检查网络、端点及证书"
    return "连接异常，请检查服务是否返回兼容的模型响应"


def connection_probe(config, secret):
    body = {"model": config.model, "messages": [{"role": "user", "content": "Hi. Reply OK."}],
            "max_tokens": 16}
    if config.protocol == "Anthropic Messages":
        return anthropic_headers(secret), body
    return ({"Authorization": f"Bearer {secret}"} if secret else {}), body


def validate_probe(config, response):
    data = response.json()
    if config.protocol == "Anthropic Messages":
        valid = data.get("content")
    else:
        choices = data.get("choices")
        valid = choices and isinstance(choices[0].get("message"), dict)
    if not valid:
        raise ValueError("missing model reply")


def transient_model_error(error):
    if isinstance(error, httpx.HTTPStatusError):
        return error.response.status_code in (408, 429, 500, 502, 503, 504)
    if isinstance(error, IncompleteModelStream):
        return not error.started
    return isinstance(error, (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError))


async def retry_model(operation, retries, event=None):
    for attempt in range(retries + 1):
        try:
            return await operation()
        except (httpx.HTTPError, IncompleteModelStream) as error:
            if attempt == retries or not transient_model_error(error):
                raise
            delay = uniform(0.25, 0.5) * 2**attempt
            reason = type(error).__name__
            if isinstance(error, httpx.HTTPStatusError):
                reason = f"HTTP {error.response.status_code}"
                if retry_after := error.response.headers.get("Retry-After"):
                    try:
                        wait = float(retry_after)
                    except ValueError:
                        try:
                            wait = parsedate_to_datetime(retry_after).timestamp() - time()
                        except (ValueError, OverflowError):
                            wait = 0
                    if math.isfinite(wait):
                        if wait > 10:
                            raise
                        delay = max(delay, wait)
            if event:
                event("model_retry", {"reason": reason, "delay": delay, "attempt": attempt + 1})
            await asyncio.sleep(delay)


async def test_connection(client, config, secret):
    headers, body = connection_probe(config, secret)

    async def probe():
        response = await client.post(config.url, headers=headers, json=body, timeout=10)
        response.raise_for_status()
        validate_probe(config, response)

    try:
        await retry_model(probe, config.retries)
    except (httpx.HTTPError, ValueError, AttributeError, TypeError) as error:
        return connection_error(error)
    return "连接成功"


# Images are metered by the provider, not by the length of their base64 transport.
IMAGE_ALLOWANCE = 1024


def advertised_tools(config, schemas):
    return [] if config.tool_calling is False else schemas


def response_reserve(config):
    return min(4096, max(32, config.context_tokens // 8))


def model_message(config, schemas, message):
    """Discard local-only history before selection. Never mutate the saved conversation."""
    wire = {key: value for key, value in message.items() if key not in ("thinking", "origin", "evidence")}
    thinking = message.get("thinking", {})
    if thinking.get("connection") == config.name:
        if config.protocol == "Anthropic Messages":
            if message.get("tool_calls") and thinking.get("blocks"):
                wire["thinking"] = {"connection": config.name, "blocks": thinking["blocks"]}
        elif schemas and thinking.get("reasoning_content"):
            wire["reasoning_content"] = thinking["text"]
    return wire


def input_size(payload):
    # Estimate only fields consumed as context, after protocol conversion and request hooks.
    data = {k: payload[k] for k in ("system", "tools") if k in payload}
    data["messages"] = []
    images = 0
    for message in payload["messages"]:
        if isinstance(message.get("content"), list):
            blocks = []
            for block in message["content"]:
                if block["type"] in ("image_url", "image"):
                    images += 1
                else:
                    blocks.append(block)
            message = dict(message, content=blocks)
        data["messages"].append(message)
    return size(data) + images * IMAGE_ALLOWANCE


async def stream(client, config, secret, messages, schemas, emit, *, on_estimate=None):
    schemas = advertised_tools(config, schemas)
    payload = {"model": config.model, "stream": True, "stream_options": {"include_usage": True}}
    headers = {"Authorization": f"Bearer {secret}"} if secret else {}
    anthropic = config.protocol == "Anthropic Messages"
    if anthropic:
        _anthropic_payload(payload, messages, schemas, config.name)
        headers = anthropic_headers(secret)
    else:
        payload["messages"] = [model_message(config, schemas, message) for message in messages]
        if schemas:
            payload["tools"] = schemas

    estimate = input_size(payload)
    remaining = config.context_tokens - estimate
    if remaining < response_reserve(config):
        raise ModelContextOverflow("本次模型输入超过上下文预算，请缩短输入或调整模型预算")
    if on_estimate:
        on_estimate(estimate)
    if anthropic:
        payload["max_tokens"] = min(4096, remaining)
    usage = {}
    parts = []
    calls = {}
    thoughts = []
    anthropic_blocks = {}
    explicit_reasoning = False
    thinking_elapsed = 0
    thinking_closed = False
    started = monotonic()
    output = TextBuffer(lambda text: emit("text", text))
    reasoning_output = TextBuffer(lambda text: emit("reasoning_delta", {"text": text, "elapsed_ms": thinking_elapsed}))

    def note(text):
        nonlocal thinking_elapsed, thinking_closed
        if text:
            output.flush()
            thoughts.append(text)
            thinking_elapsed = round((monotonic() - started) * 1000)
            thinking_closed = False
            reasoning_output.write(text)

    def close_thinking():
        nonlocal thinking_closed, thinking_elapsed
        if thoughts and not thinking_closed:
            reasoning_output.flush()
            thinking_closed = True
            thinking_elapsed = round((monotonic() - started) * 1000)
            emit("reasoning_end", {"elapsed_ms": thinking_elapsed})

    terminal = False
    async with client.stream("POST", config.url, headers=headers, json=payload) as response:
        if response.status_code in (400, 413, 422):
            detail = (await response.aread()).decode(errors="replace").lower()
            if response.status_code == 413 or any(phrase in detail for phrase in (
                "context_length_exceeded", "maximum context length", "context window exceeded", "context length exceeded",
            )):
                raise ModelContextOverflow("模型拒绝了过长的上下文")
        response.raise_for_status()
        try:
            async for line in response.aiter_lines():
                if not line.startswith("data:"):
                    continue
                raw = line[5:].strip()
                if raw == "[DONE]":
                    terminal = True
                    break
                record = json.loads(raw)
                if record.get("error"):
                    raise IncompleteModelStream(bool(parts or calls or thoughts))
                if anthropic:
                    if record.get("type") == "message_stop":
                        terminal = True
                        break
                    if (record.get("delta") or {}).get("stop_reason") == "max_tokens":
                        raise IncompleteModelStream(bool(parts or calls or thoughts))
                    if record.get("type") == "content_block_start":
                        block = dict(record["content_block"])
                        anthropic_blocks[record["index"]] = block
                        if block["type"] == "thinking":
                            note(block.get("thinking", ""))
                    elif record.get("type") == "content_block_delta":
                        change = record["delta"]
                        block = anthropic_blocks.get(record["index"])
                        key = {"thinking_delta": "thinking", "signature_delta": "signature",
                               "text_delta": "text"}.get(change["type"])
                        if key and block is not None:
                            fragment = change[key]
                            block[key] = block.get(key, "") + fragment
                            if key == "thinking":
                                note(fragment)
                    delta = _anthropic_delta(record, usage)
                else:
                    usage = record.get("usage") or usage
                    if not record.get("choices"):
                        continue
                    choice = record["choices"][0]
                    delta = choice.get("delta") or {}
                    reasoning = delta.get("reasoning_content") or delta.get("reasoning") or delta.get("thinking")
                    if isinstance(reasoning, str):
                        explicit_reasoning |= bool(delta.get("reasoning_content"))
                        note(reasoning)
                    finish = choice.get("finish_reason")
                    terminal = terminal or finish in ("stop", "tool_calls", "function_call")
                if delta.get("content") or delta.get("tool_calls"):
                    close_thinking()
                if content := delta.get("content"):
                    parts.append(content)
                    output.write(content)
                for chunk in delta.get("tool_calls", []):
                    call = calls.setdefault(chunk["index"], {"id": "", "type": "function",
                                                              "function": {"name": "", "arguments": ""}})
                    call["id"] += chunk.get("id", "")
                    for field in ("name", "arguments"):
                        call["function"][field] += chunk.get("function", {}).get(field) or ""
                if not anthropic and finish == "length":
                    raise IncompleteModelStream(bool(parts or calls or thoughts))
        except httpx.RequestError as error:
            if parts or calls or thoughts:
                raise IncompleteModelStream(True) from error
            raise
        except IncompleteModelStream:
            raise
        except (ValueError, AttributeError, KeyError, TypeError) as error:
            raise IncompleteModelStream(bool(parts or calls or thoughts)) from error
        finally:
            close_thinking()
            output.flush()
    if not terminal:
        raise IncompleteModelStream(bool(parts or calls or thoughts))
    if any(not call["id"] or not call["function"]["name"] for call in calls.values()):
        raise IncompleteModelStream(True)
    if not parts and not calls and not thoughts:
        raise ValueError("empty model response")
    message = {"role": "assistant", "content": "".join(parts)}
    if calls:
        if anthropic:
            for call in calls.values():
                call["function"]["arguments"] = call["function"]["arguments"] or "{}"
        message["tool_calls"] = [calls[index] for index in sorted(calls)]
    if thoughts:
        message["thinking"] = {"text": "".join(thoughts), "elapsed_ms": thinking_elapsed,
                               "connection": config.name, "reasoning_content": explicit_reasoning}
    if anthropic and any(block["type"] in ("thinking", "redacted_thinking") for block in anthropic_blocks.values()):
        for index, block in anthropic_blocks.items():
            if block["type"] == "tool_use" and index in calls:
                try:
                    block["input"] = json.loads(calls[index]["function"]["arguments"])
                except ValueError:
                    block["input"] = {}
        message.setdefault("thinking", {"connection": config.name})["blocks"] = [
            anthropic_blocks[index] for index in sorted(anthropic_blocks)]
    cached = (usage.get("cached_tokens") if anthropic else
              usage.get("prompt_cache_hit_tokens", (usage.get("prompt_tokens_details") or {}).get("cached_tokens")))
    usage = {key: usage.get(key) for key in ("prompt_tokens", "completion_tokens", "total_tokens")}
    if type(cached) is int and cached >= 0:
        usage["cached_tokens"] = cached
    if usage["total_tokens"] is None and None not in (usage["prompt_tokens"], usage["completion_tokens"]):
        usage["total_tokens"] = usage["prompt_tokens"] + usage["completion_tokens"]
    if config.currency and config.input_price and config.output_price and None not in (
        usage["prompt_tokens"], usage["completion_tokens"]
    ):
        amount = (usage["prompt_tokens"] * Decimal(config.input_price)
                  + usage["completion_tokens"] * Decimal(config.output_price)) / config.units
        usage.update(currency=config.currency, cost=str(amount))
    return message, usage
