import asyncio
import json
import math
from dataclasses import dataclass
from decimal import Decimal
from email.utils import parsedate_to_datetime
from random import uniform
from time import time

import httpx

KEYRING_SERVICE = "LianCode/model"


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
    max_rounds: int = 12
    retries: int = 1
    fallback: str = ""

    @property
    def url(self):
        endpoint = self.endpoint.rstrip("/")
        if self.protocol == "Anthropic Messages":
            return endpoint.removesuffix("/v1/messages").removesuffix("/v1") + "/v1/messages"
        return endpoint if endpoint.endswith("/chat/completions") else endpoint + "/chat/completions"


def anthropic_headers(secret):
    return {"x-api-key": secret, "anthropic-version": "2023-06-01"}


def _anthropic_payload(payload, messages, schemas):
    history = []
    system = []
    for message in messages:
        role = message["role"]
        content = message.get("content")
        if role in ("system", "developer"):
            if content:
                system.append(content)
            continue
        if role == "tool":
            role = "user"
            blocks = [{"type": "tool_result", "tool_use_id": message["tool_call_id"], "content": content}]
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
    payload.update(messages=history, max_tokens=4096)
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


async def stream(client, config, secret, messages, schemas, emit):
    payload = {"model": config.model, "messages": messages, "stream": True,
               "stream_options": {"include_usage": True}}
    if schemas:
        payload["tools"] = schemas
    headers = {"Authorization": f"Bearer {secret}"} if secret else {}
    anthropic = config.protocol == "Anthropic Messages"
    if anthropic:
        _anthropic_payload(payload, messages, schemas)
        headers = anthropic_headers(secret)
    usage = {}
    parts = []
    calls = {}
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
                    raise IncompleteModelStream(bool(parts or calls))
                if anthropic:
                    if record.get("type") == "message_stop":
                        terminal = True
                        break
                    if (record.get("delta") or {}).get("stop_reason") == "max_tokens":
                        raise IncompleteModelStream(bool(parts or calls))
                    delta = _anthropic_delta(record, usage)
                else:
                    usage = record.get("usage") or usage
                    if not record.get("choices"):
                        continue
                    choice = record["choices"][0]
                    delta = choice.get("delta") or {}
                    finish = choice.get("finish_reason")
                    terminal = terminal or finish in ("stop", "tool_calls", "function_call")
                if content := delta.get("content"):
                    parts.append(content)
                    emit("text", content)
                for chunk in delta.get("tool_calls", []):
                    call = calls.setdefault(chunk["index"], {"id": "", "type": "function",
                                                              "function": {"name": "", "arguments": ""}})
                    call["id"] += chunk.get("id", "")
                    for field in ("name", "arguments"):
                        call["function"][field] += chunk.get("function", {}).get(field) or ""
                if not anthropic and finish == "length":
                    raise IncompleteModelStream(bool(parts or calls))
        except httpx.RequestError as error:
            if parts or calls:
                raise IncompleteModelStream(True) from error
            raise
        except IncompleteModelStream:
            raise
        except (ValueError, AttributeError, KeyError, TypeError) as error:
            raise IncompleteModelStream(bool(parts or calls)) from error
    if not terminal:
        raise IncompleteModelStream(bool(parts or calls))
    if any(not call["id"] or not call["function"]["name"] for call in calls.values()):
        raise IncompleteModelStream(True)
    if not parts and not calls:
        raise ValueError("empty model response")
    message = {"role": "assistant", "content": "".join(parts)}
    if calls:
        if anthropic:
            for call in calls.values():
                call["function"]["arguments"] = call["function"]["arguments"] or "{}"
        message["tool_calls"] = [calls[index] for index in sorted(calls)]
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
