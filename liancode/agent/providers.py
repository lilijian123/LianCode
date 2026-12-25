"""Desktop model provider configuration and request-scoped connections."""

import asyncio
import errno
import json
import os
import re
import socket
import ssl
from dataclasses import asdict
from decimal import Decimal, InvalidOperation
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import perf_counter
from urllib.request import getproxies, proxy_bypass
from uuid import NAMESPACE_URL, uuid5

import httpx
import keyring

from .model import (KEYRING_SERVICE, MODEL_CAPABILITIES, ModelConnection, anthropic_headers, connection_probe,
                    retry_model, validate_probe)


PROVIDER_OPERATIONS = {"provider_list", "provider_save", "provider_activate", "provider_delete",
                       "provider_discover", "provider_test"}


def open_http_client(network_mode="system", proxy_url="", *, timeout=60):
    return httpx.AsyncClient(timeout=timeout, trust_env=network_mode == "system",
                             proxy=proxy_url if network_mode == "custom" else None)


def _validated_url(value):
    url = httpx.URL(value.strip().rstrip("/"))
    if url.scheme not in {"http", "https"} or not url.host or url.userinfo or url.query or url.fragment:
        raise ValueError
    return str(url).rstrip("/")


def _positive(value):
    return value if type(value) is int and value > 0 else None


def _provider(raw):
    if not isinstance(raw, dict):
        raise ValueError
    identifier, name = raw.get("id"), raw.get("name")
    preset, protocol = raw.get("preset"), raw.get("protocol")
    mode, proxy = raw.get("network_mode"), raw.get("proxy_url", "")
    if (not isinstance(identifier, str) or not re.fullmatch(r"[-\w]+", identifier, re.ASCII)
            or not isinstance(name, str) or not name.strip() or not isinstance(preset, str)
            or protocol not in ("openai", "anthropic") or mode not in ("direct", "system", "custom")
            or not isinstance(proxy, str) or not isinstance(raw.get("endpoint"), str)
            or not isinstance(raw.get("models"), list)):
        raise ValueError
    models = {}
    for model in raw["models"]:
        if not isinstance(model, dict) or not isinstance(model.get("id"), str) or not model["id"].strip():
            raise ValueError
        model_id = model["id"].strip()
        models[model_id] = {"id": model_id, "context_tokens": _positive(model.get("context_tokens")),
                            "max_output_tokens": _positive(model.get("max_output_tokens"))}
        if rounds := _positive(model.get("max_rounds")):
            models[model_id]["max_rounds"] = rounds
        retries, fallback = model.get("retries", 1), model.get("fallback", "")
        if type(retries) is not int or not 0 <= retries <= 5 or not isinstance(fallback, str):
            raise ValueError
        fallback = fallback.strip()
        if fallback == f"provider:{identifier}:{model_id}":
            raise ValueError
        if retries != 1:
            models[model_id]["retries"] = retries
        if fallback:
            models[model_id]["fallback"] = fallback
        for field in MODEL_CAPABILITIES:
            capability = model.get(field)
            if capability is not None:
                if type(capability) is not bool:
                    raise ValueError
                models[model_id][field] = capability
        for key in ("input_price", "output_price", "currency"):
            value = model.get(key, "")
            if not isinstance(value, str):
                raise ValueError
            if value := value.strip():
                if key != "currency":
                    amount = Decimal(value)
                    if not amount.is_finite() or amount < 0:
                        raise ValueError
                models[model_id][key] = value.upper() if key == "currency" else value
        if "units" in model:
            if (units := _positive(model["units"])) is None:
                raise ValueError
            models[model_id]["units"] = units
    return {"id": identifier, "name": name.strip(), "preset": preset, "protocol": protocol,
            "endpoint": _validated_url(raw["endpoint"]), "network_mode": mode,
            "proxy_url": _validated_url(proxy) if mode == "custom" else "", "models": list(models.values())}


def model_catalog(provider, secret):
    endpoint = provider["endpoint"]
    host = httpx.URL(endpoint).host
    if provider["protocol"] == "anthropic" and host != "api.deepseek.com":
        base = endpoint.removesuffix("/v1/messages").removesuffix("/v1")
        return base + "/v1/models", anthropic_headers(secret)
    base = endpoint.removesuffix("/chat/completions")
    if host == "api.deepseek.com":
        base = base.removesuffix("/v1/messages").removesuffix("/v1").removesuffix("/anthropic")
    return base + "/models", {"Authorization": f"Bearer {secret}"} if secret else {}


def _catalog_model(row):
    model = {"id": row["id"],
             "context_tokens": _positive(row.get("context_window") or row.get("context_length")
                                         or row.get("context_tokens") or row.get("max_input_tokens")),
             "max_output_tokens": _positive(row.get("max_output_tokens"))}
    advertised = row.get("capabilities")
    if isinstance(advertised, dict):
        for field in MODEL_CAPABILITIES:
            value = advertised.get(field)
            if type(value) is bool:
                model[field] = value
    return model


async def _diagnose(client, url, headers, provider, config=None, body=None):
    diagnostic = {"dns_ms": None, "tls_ms": None, "http_status": None, "error": None}
    if config:
        diagnostic["model"] = config.model
    route = httpx.URL(url)
    if provider["network_mode"] == "custom":
        route = httpx.URL(provider["proxy_url"])
    elif provider["network_mode"] == "system" and not proxy_bypass(route.host):
        proxies = getproxies()
        if proxy := proxies.get(route.scheme, proxies.get("all")):
            route = httpx.URL(proxy if "://" in proxy else f"http://{proxy}")

    started = perf_counter()
    try:
        await asyncio.wait_for(asyncio.get_running_loop().getaddrinfo(
            route.host, route.port or (443 if route.scheme == "https" else 80), type=socket.SOCK_STREAM), 10)
    except socket.gaierror:
        diagnostic["error"] = "ENOTFOUND"
    except TimeoutError:
        diagnostic["error"] = "Timeout"
    diagnostic["dns_ms"] = round((perf_counter() - started) * 1000, 1)
    if diagnostic["error"]:
        return diagnostic

    tls_start = 0

    async def trace(name, info):
        nonlocal tls_start
        if name.endswith(".start_tls.started"):
            tls_start = perf_counter()
        elif name.endswith((".start_tls.complete", ".start_tls.failed")) and tls_start:
            diagnostic["tls_ms"] = round((diagnostic["tls_ms"] or 0) + (perf_counter() - tls_start) * 1000, 1)

    async def request():
        async with client.stream("POST" if config else "GET", url, headers=headers, json=body,
                                 extensions={"trace": trace}) as response:
            diagnostic["http_status"] = response.status_code
            response.raise_for_status()
            if config:
                await response.aread()
                validate_probe(config, response)

    try:
        await retry_model(request, config.retries if config else 0)
    except httpx.HTTPStatusError as error:
        code = error.response.status_code
        diagnostic["error"] = "InvalidCredentials" if code in (401, 403) else f"HTTP {code}"
    except httpx.RequestError as error:
        diagnostic["error"] = _network_error(error)
    except (ValueError, AttributeError, TypeError):
        diagnostic["error"] = "InvalidModelResponse"
    return diagnostic


def _network_error(error):
    if isinstance(error, httpx.TimeoutException):
        return "Timeout"
    if isinstance(error, httpx.ProxyError):
        return "ProxyError"
    cause = error
    while cause:
        if isinstance(cause, socket.gaierror):
            return "ENOTFOUND"
        if isinstance(cause, ssl.SSLError):
            return "TLSHandshakeFailed"
        if isinstance(cause, ConnectionRefusedError) or getattr(cause, "errno", None) in (errno.ECONNREFUSED, 10061):
            return "ConnectionRefused"
        cause = cause.__cause__ or cause.__context__
    return "ConnectionError"


class Providers:
    def __init__(self, path=None):
        self.path = path or Path(os.environ.get("LIANCODE_HARNESS_HOME") or Path.home() / ".harness") / "providers.json"

    def _load(self):
        if not self.path.exists():
            return {"active": None, "providers": {}}
        return json.loads(self.path.read_text(encoding="utf-8"))

    def _save(self, state):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        path = None
        try:
            with NamedTemporaryFile(mode="w", dir=self.path.parent, encoding="utf-8", delete=False) as output:
                path = Path(output.name)
                json.dump(state, output, ensure_ascii=False, indent=2)
                output.write("\n")
            os.replace(path, self.path)
        finally:
            if path:
                path.unlink(missing_ok=True)

    def current_model(self):
        state = self._load()
        provider = state["providers"].get(state["active"])
        return f"provider:{provider['id']}:{provider['models'][0]['id']}" if provider and provider["models"] else None

    def aliases(self):
        return self._load().get("legacy_connections", {})

    def migrate_legacy(self, connections, active):
        state = self._load()
        aliases = state.setdefault("legacy_connections", {})
        changed = False
        for name, saved in connections.items():
            if name in aliases:
                continue
            config = ModelConnection(**saved)
            endpoint = config.endpoint.rstrip("/")
            host = httpx.URL(endpoint).host
            preset = {"api.deepseek.com": "deepseek", "api.openai.com": "openai",
                      "dashscope.aliyuncs.com": "qwen", "api.moonshot.cn": "kimi",
                      "open.bigmodel.cn": "glm"}.get(host, "custom-openai")
            protocol = "anthropic" if config.protocol == "Anthropic Messages" else "openai"
            if preset == "deepseek" and protocol == "anthropic":
                preset = "deepseek-anthropic"
            identifier = uuid5(NAMESPACE_URL, f"{self.path.resolve()}:{name}").hex
            model = {**asdict(config), "id": config.model}
            provider = _provider({"id": identifier, "name": name, "preset": preset, "protocol": protocol,
                                  "endpoint": endpoint, "network_mode": "system", "models": [model]})
            secret = keyring.get_password(KEYRING_SERVICE, name)
            if secret:
                keyring.set_password(KEYRING_SERVICE, f"provider:{identifier}", secret)
            else:
                provider["allow_no_key"] = True
            state["providers"][identifier] = provider
            aliases[name] = self.connection(provider, provider["models"][0]).name
            if not state["active"] or active == name:
                state["active"] = identifier
            changed = True
        if changed:
            self._save(state)

    def model_catalog(self):
        state = self._load()
        groups = []
        for identifier, provider in state["providers"].items():
            if not provider["models"]:
                continue
            try:
                if not provider.get("allow_no_key") and not keyring.get_password(KEYRING_SERVICE, f"provider:{identifier}"):
                    continue
            except keyring.errors.KeyringError:
                continue
            identity = {"provider_id": identifier, "provider_name": provider["name"]}
            models = []
            for index, model in enumerate(provider["models"]):
                config = self.connection(provider, model)
                models.append({
                    **identity, "model_id": config.model, "display_name": config.model, "connection": config.name,
                    "is_default": identifier == state["active"] and index == 0,
                    "capabilities": {"tool_use": config.tool_calling, "vision": config.vision, "reasoning": config.reasoning},
                    "context_tokens": config.context_tokens,
                    "pricing": {key: getattr(config, key) for key in ("input_price", "output_price", "currency", "units")},
                })
            models.sort(key=lambda item: (item["display_name"].casefold(), item["model_id"]))
            models.sort(key=lambda item: tuple(int(part) for part in re.findall(r"[0-9]+", item["model_id"])),
                        reverse=True)
            groups.append({**identity, "models": models})
        return groups

    def connections(self, legacy=None):
        state = self._load()
        aliases = state.get("legacy_connections", {})
        result = {name: config for name, config in (legacy or {}).items() if name not in aliases}
        for provider in state["providers"].values():
            for model in provider["models"]:
                config = self.connection(provider, model)
                result[config.name] = asdict(config)
        result.update({alias: result[name] for alias, name in aliases.items() if name in result})
        return result

    @staticmethod
    def connection(provider, model):
        return ModelConnection(f"provider:{provider['id']}:{model['id']}", provider["endpoint"], model["id"],
                               protocol="Anthropic Messages" if provider["protocol"] == "anthropic"
                               else "OpenAI Chat Completions",
                               context_tokens=model["context_tokens"] or 32_768,
                               max_rounds=model.get("max_rounds", ModelConnection.max_rounds),
                               input_price=model.get("input_price", ""), output_price=model.get("output_price", ""),
                               currency=model.get("currency", ""), units=model.get("units", 1_000_000),
                               retries=model.get("retries", 1), fallback=model.get("fallback", ""),
                               **{field: model.get(field) for field in MODEL_CAPABILITIES})

    def runtime(self, name):
        state = self._load()
        name = state.get("legacy_connections", {}).get(name, name)
        if not name or not name.startswith("provider:") or name.count(":") < 2:
            return None
        _, identifier, model_id = name.split(":", 2)
        provider = state["providers"].get(identifier)
        model = next((item for item in provider["models"] if item["id"] == model_id), None) if provider else None
        if model:
            return provider, self.connection(provider, model), keyring.get_password(KEYRING_SERVICE,
                                                                                    f"provider:{identifier}") or ""
        return None

    async def fallback_runtime(self, primary, store, client, stack):
        name = primary.fallback
        if not name or name == primary.name:
            return None
        try:
            if found := self.runtime(name):
                provider, config, secret = found
                if config.name == primary.name:
                    return None
                scoped = await stack.enter_async_context(open_http_client(provider["network_mode"], provider["proxy_url"]))
                return scoped, config, secret
            if name not in self.aliases() and (saved := store.settings("models").get(name)):
                return client, ModelConnection(**saved), keyring.get_password(KEYRING_SERVICE, name) or ""
        except keyring.errors.KeyringError:
            return None
        return None

    async def respond(self, operation, request):
        state = self._load()
        known = state["providers"]
        try:
            if operation == "provider_list":
                providers = await asyncio.to_thread(lambda: [
                    dict(provider, has_secret=bool(keyring.get_password(KEYRING_SERVICE, f"provider:{key}")))
                    for key, provider in known.items()])
                return {"ok": True, "providers": providers, "active": state["active"]}
            if operation in ("provider_activate", "provider_delete"):
                identifier = request.get("id")
                if not isinstance(identifier, str) or identifier not in known:
                    return {"ok": False, "error": "model_not_found"}
                if operation == "provider_activate":
                    if not known[identifier]["models"]:
                        return {"ok": False, "error": "model_not_found"}
                    state["active"] = identifier
                else:
                    key = f"provider:{identifier}"
                    if keyring.get_password(KEYRING_SERVICE, key):
                        keyring.delete_password(KEYRING_SERVICE, key)
                    del known[identifier]
                    if state["active"] == identifier:
                        state["active"] = next((key for key, provider in known.items() if provider["models"]), None)
                self._save(state)
                return {"ok": True, "active": state["active"]}

            try:
                provider = _provider(request.get("provider"))
                secret = request.get("secret", "")
                if not isinstance(secret, str):
                    raise ValueError
                secret = secret.strip()
                secret.encode("ascii")
            except (ValueError, InvalidOperation, httpx.InvalidURL):
                return {"ok": False, "error": "invalid_model"}
            identifier = provider["id"]
            key = f"provider:{identifier}"
            saved = known.get(identifier)
            if not secret and saved and saved["endpoint"] == provider["endpoint"]:
                secret = (keyring.get_password(KEYRING_SERVICE, key) if operation == "provider_save"
                          else await asyncio.to_thread(keyring.get_password, KEYRING_SERVICE, key)) or ""
            if not secret and not (saved and saved.get("allow_no_key") and saved["endpoint"] == provider["endpoint"]):
                return {"ok": False, "error": "model_secret_required"}
            if operation == "provider_save":
                if request.get("secret", "").strip():
                    keyring.set_password(KEYRING_SERVICE, key, secret)
                if not secret:
                    provider["allow_no_key"] = True
                known[identifier] = provider
                if not known.get(state["active"], {}).get("models"):
                    state["active"] = next((key for key, provider in known.items() if provider["models"]), None)
                self._save(state)
                return {"ok": True, "provider": dict(provider, has_secret=bool(secret)), "active": state["active"]}
        except keyring.errors.KeyringError:
            return {"ok": False, "error": "keyring_error"}
        except OSError:
            return {"ok": False, "error": "provider_storage_error"}

        url, headers = model_catalog(provider, secret)
        async with open_http_client(provider["network_mode"], provider["proxy_url"], timeout=10) as client:
            if operation == "provider_test":
                models = provider["models"]
                selected = request.get("model", models[0]["id"] if models else None)
                if selected is not None:
                    model = next((item for item in models if item["id"] == selected), None)
                    if model is None:
                        return {"ok": False, "error": "model_not_found"}
                    config = self.connection(provider, model)
                    headers, body = connection_probe(config, secret)
                    return {"ok": True, "diagnostic": await _diagnose(client, config.url, headers, provider, config, body)}
                return {"ok": True, "diagnostic": await _diagnose(client, url, headers, provider)}
            try:
                response = await client.get(url, headers=headers)
                response.raise_for_status()
                models = [_catalog_model(row) for row in response.json()["data"] if isinstance(row.get("id"), str)]
            except httpx.HTTPStatusError as error:
                code = error.response.status_code
                return {"ok": False, "error": "InvalidCredentials" if code in (401, 403) else f"HTTP {code}"}
            except httpx.RequestError as error:
                return {"ok": False, "error": _network_error(error)}
            except (ValueError, KeyError, TypeError, AttributeError):
                return {"ok": False, "error": "invalid_model_catalog"}
            return {"ok": True, "models": models}
