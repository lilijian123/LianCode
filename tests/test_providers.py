import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from liancode.agent.providers import Providers
from liancode.agent.model import ModelConnection, stream


def settings(endpoint="https://api.deepseek.com"):
    return {
        "id": "deepseek", "name": "DeepSeek", "preset": "deepseek",
        "endpoint": endpoint, "protocol": "openai", "network_mode": "direct", "proxy_url": "",
        "models": [
            {"id": "first", "context_tokens": 65536, "max_output_tokens": 8192},
            {"id": "second", "context_tokens": None, "max_output_tokens": None},
        ],
    }


class ProviderTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / ".harness" / "providers.json"
        passwords = {}
        self.enterContext(patch("keyring.set_password", lambda service, name, secret: passwords.update({name: secret})))
        # Keep the service and identity arguments visible in the test without using the OS keyring.
        self.enterContext(patch("keyring.get_password", lambda service, name: passwords.get(name)))
        self.providers = Providers(self.path)

    async def test_saved_order_activates_first_model_without_serializing_key(self):
        provider = settings()
        self.assertEqual((await self.providers.respond("provider_save", {"provider": provider}))["error"],
                         "model_secret_required")
        reply = await self.providers.respond("provider_save", {"provider": provider, "secret": "only-in-keyring"})
        self.assertEqual(reply["active"], "deepseek")
        self.assertNotIn("only-in-keyring", self.path.read_text(encoding="utf-8"))
        restored = Providers(self.path)
        self.assertEqual(restored.current_model(), "provider:deepseek:first")
        self.assertEqual(restored.connections()["provider:deepseek:first"]["context_tokens"], 65536)
        provider["models"].reverse()
        self.assertTrue((await restored.respond("provider_save", {"provider": provider}))["ok"])
        self.assertEqual(restored.current_model(), "provider:deepseek:second")

    async def test_saved_credential_is_not_reused_on_edited_endpoint(self):
        await self.providers.respond("provider_save", {"provider": settings(), "secret": "original"})
        for operation in ("provider_save", "provider_discover", "provider_test"):
            result = await self.providers.respond(operation, {"provider": settings("https://other.example")})
            self.assertEqual(result["error"], "model_secret_required")

    async def test_saving_second_provider_preserves_active_selection(self):
        await self.providers.respond("provider_save", {"provider": settings(), "secret": "deepseek"})
        other = dict(settings("https://api.moonshot.cn/v1"), id="kimi", name="Kimi", preset="kimi")
        result = await self.providers.respond("provider_save", {"provider": other, "secret": "kimi"})
        self.assertEqual(result["active"], "deepseek")
        self.assertEqual((await self.providers.respond("provider_activate", {"id": "kimi"}))["active"], "kimi")
        self.assertEqual(Providers(self.path).current_model(), "provider:kimi:first")
        listed = await self.providers.respond("provider_list", {})
        self.assertEqual([(item["id"], item["has_secret"]) for item in listed["providers"]],
                         [("deepseek", True), ("kimi", True)])

    async def test_direct_discovery_and_diagnostics_ignore_residual_proxy(self):
        received = []

        async def handle(reader, writer):
            request = await reader.readuntil(b"\r\n\r\n")
            received.append(request)
            body = json.dumps({"data": [{"id": "first", "context_window": 65536, "max_output_tokens": 8192}]}).encode()
            writer.write(b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Type: application/json\r\nContent-Length: "
                         + str(len(body)).encode() + b"\r\n\r\n" + body)
            await writer.drain()
            writer.close()
            await writer.wait_closed()

        async with await asyncio.start_server(handle, "127.0.0.1", 0) as server:
            host, port = server.sockets[0].getsockname()
            provider = settings(f"http://{host}:{port}")
            with patch("os.environ", dict(os.environ, HTTP_PROXY="http://127.0.0.1:1",
                                          HTTPS_PROXY="http://127.0.0.1:1", NO_PROXY="")):
                discovery = await self.providers.respond("provider_discover", {"provider": provider, "secret": "key"})
                tested = await self.providers.respond("provider_test", {"provider": dict(provider, models=[]), "secret": "key"})
                custom = dict(provider, network_mode="custom", proxy_url="http://127.0.0.1:1")
                failure = await self.providers.respond("provider_test", {"provider": custom, "secret": "key"})
                self.assertEqual(os.environ["HTTP_PROXY"], "http://127.0.0.1:1")
        self.assertEqual(discovery["models"], provider["models"][:1])
        self.assertEqual(tested["diagnostic"]["http_status"], 200)
        self.assertGreaterEqual(tested["diagnostic"]["dns_ms"], 0)
        self.assertIsNone(tested["diagnostic"]["tls_ms"])
        self.assertEqual(failure["diagnostic"]["error"], "ConnectionRefused")
        self.assertTrue(all(b"Authorization: Bearer key" in request for request in received))

    async def test_anthropic_discovery_preserves_the_deepseek_catalog(self):
        from liancode.agent.providers import model_catalog

        url, headers = model_catalog(dict(settings("https://api.deepseek.com/anthropic"), protocol="anthropic"), "key")
        self.assertEqual(url, "https://api.deepseek.com/models")
        self.assertEqual(headers["Authorization"], "Bearer key")
        url, headers = model_catalog(dict(settings("https://api.anthropic.com"), protocol="anthropic"), "key")
        self.assertEqual(url, "https://api.anthropic.com/v1/models")
        self.assertEqual(headers["x-api-key"], "key")

    async def test_connection_diagnoses_name_resolution(self):
        import socket

        with patch.object(asyncio.get_running_loop(), "getaddrinfo",
                          side_effect=socket.gaierror(socket.EAI_NONAME, "invalid host")):
            result = await self.providers.respond("provider_test", {
                "provider": settings("https://invalid.example"), "secret": "key",
            })
        self.assertEqual(result["diagnostic"]["error"], "ENOTFOUND")
        self.assertIsNone(result["diagnostic"]["http_status"])
        self.assertGreaterEqual(result["diagnostic"]["dns_ms"], 0)

    async def test_anthropic_stream_translates_tool_calls_and_usage(self):
        calls = []
        records = [
            {"type": "message_start", "message": {"usage": {"input_tokens": 19, "cache_read_input_tokens": 11,
                                                            "cache_creation_input_tokens": 6}}},
            {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
            {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "hello"}},
            {"type": "content_block_start", "index": 1,
             "content_block": {"type": "tool_use", "id": "t1", "name": "read", "input": {}}},
            {"type": "content_block_delta", "index": 1,
             "delta": {"type": "input_json_delta", "partial_json": '{"path":"file"}'}},
            {"type": "message_delta", "usage": {"output_tokens": 5}},
            {"type": "message_stop"},
        ]

        def response(request):
            self.assertEqual(str(request.url), "https://api.deepseek.com/anthropic/v1/messages")
            self.assertEqual(request.headers["x-api-key"], "secret")
            body = json.loads(request.content)
            self.assertEqual(body["system"], "rules")
            self.assertEqual(body["messages"][2]["content"][0]["tool_use_id"], "t0")
            self.assertEqual(body["tools"][0]["input_schema"], {"type": "object"})
            return httpx.Response(200, text="\n".join("data: " + json.dumps(row) for row in records))

        config = ModelConnection("provider:ds:first", "https://api.deepseek.com/anthropic", "first",
                                 protocol="Anthropic Messages")
        messages = [{"role": "system", "content": "rules"}, {"role": "user", "content": "read"},
                    {"role": "assistant", "content": "", "tool_calls": [
                        {"id": "t0", "function": {"name": "read", "arguments": "{}"}}]},
                    {"role": "tool", "tool_call_id": "t0", "content": "file content"}]
        schemas = [{"type": "function", "function": {"name": "read", "parameters": {"type": "object"}}}]
        async with httpx.AsyncClient(transport=httpx.MockTransport(response)) as client:
            message, usage = await stream(client, config, "secret", messages, schemas,
                                          lambda kind, data: calls.append((kind, data)))
        self.assertEqual(message["tool_calls"][0]["function"]["arguments"], '{"path":"file"}')
        self.assertEqual(calls, [("text", "hello")])
        self.assertEqual(usage, {"prompt_tokens": 36, "completion_tokens": 5, "total_tokens": 41, "cached_tokens": 11})

    async def test_openai_and_deepseek_cache_accounting_distinguishes_missing_and_zero(self):
        config = ModelConnection("fixture", "https://example.com/v1", "fixture")
        for data, expected in [
            ({"prompt_tokens": 40, "prompt_tokens_details": {"cached_tokens": 12}}, 12),
            ({"prompt_tokens": 40, "prompt_cache_hit_tokens": 0}, 0),
            ({"prompt_tokens": 40}, None),
        ]:
            def response(_):
                return httpx.Response(200, text="data: " + json.dumps({
                    "choices": [{"delta": {"content": "ok"}}], "usage": data,
                }) + "\n\ndata: [DONE]\n\n")
            async with httpx.AsyncClient(transport=httpx.MockTransport(response)) as client:
                _, usage = await stream(client, config, "", [], [], lambda *_: None)
            self.assertEqual(usage.get("cached_tokens"), expected)


    async def test_connectivity_tests_the_selected_models_response(self):
        for protocol, path, reply in [
            ("openai", "/chat/completions", {"choices": [{"message": {"content": "OK"}}]}),
            ("anthropic", "/v1/messages", {"content": [{"type": "text", "text": "OK"}]}),
        ]:
            provider = dict(settings("http://127.0.0.1"), protocol=protocol)
            provider["models"][0]["id"] = "selected"
            for status, body, error in [(200, reply, None), (200, {}, "InvalidModelResponse"),
                                        (401, {}, "InvalidCredentials"), (404, {}, "HTTP 404")]:
                def response(request):
                    self.assertEqual(request.method, "POST")
                    self.assertEqual(request.url.path, path)
                    self.assertEqual(json.loads(request.content)["model"], "selected")
                    return httpx.Response(status, json=body)

                client = httpx.AsyncClient(transport=httpx.MockTransport(response))
                with patch("liancode.agent.providers.open_http_client", return_value=client):
                    result = await self.providers.respond("provider_test", {"provider": provider, "secret": "key"})
                self.assertEqual(result["diagnostic"]["model"], "selected")
                self.assertEqual(result["diagnostic"]["error"], error)

    async def test_provider_price_survives_storage_and_feeds_usage(self):
        provider = settings("https://example.com/v1")
        provider["models"][0].update(input_price="2.5", output_price="4", currency="CNY", units=1000)
        saved = await self.providers.respond("provider_save", {"provider": provider, "secret": "key"})
        self.assertTrue(saved["ok"])
        _, config, _ = self.providers.runtime(self.providers.current_model())
        reply = {"choices": [{"delta": {"content": "ok"}}], "usage": {"prompt_tokens": 100, "completion_tokens": 50}}
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(
            200, text="data: " + json.dumps(reply) + "\n\ndata: [DONE]\n\n"
        ))) as client:
            _, usage = await stream(client, config, "", [], [], lambda *_: None)
        self.assertEqual((usage.get("cost"), usage.get("currency")), ("0.45", "CNY"))


if __name__ == "__main__":
    unittest.main()
