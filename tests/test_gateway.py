"""Credential-free gateway integration tests with simulated HTTP providers."""
import json
import time
import unittest

import httpx
from fastapi.testclient import TestClient

from gateway.main import create_app
from gateway.providers import Provider, Circuit


PROVIDERS = [
    Provider("groq", "https://groq.test/v1/chat/completions", "fake-groq", "groq-model"),
    Provider("gemini", "https://gemini.test/v1/chat/completions", "fake-gemini", "gemini-model"),
]
REQUEST = {"model": "auto", "messages": [{"role": "user", "content": "hello"}]}
TOOLS = [{"type": "function", "function": {"name": "lookup", "parameters": {"type": "object"}}}]


class GatewayTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.fail = {}
        self.first_stream_error = False
        self.omit_stream_usage = False

        def upstream(request):
            payload = json.loads(request.content)
            name = request.url.host.split(".")[0]
            self.calls.append((name, payload, request.headers["authorization"]))
            status = self.fail.get(name, 200)
            if status == "timeout":
                raise httpx.ReadTimeout("simulated")
            if status != 200:
                return httpx.Response(status)
            if payload["stream"]:
                if self.first_stream_error and name == "groq":
                    body = 'data: {"error":{"message":"busy"}}\n\n'
                else:
                    delta = {"content": "hello"} if "tools" not in payload else {
                        "tool_calls": [{"index": 0, "id": "call_1", "type": "function",
                                        "function": {"name": "lookup", "arguments": "{}"}}]}
                    body = "data: " + json.dumps({"id": "chatcmpl-test", "object": "chat.completion.chunk",
                                                 "choices": [{"index": 0, "delta": delta}]}) + "\n\n"
                    if not self.omit_stream_usage:
                        body += 'data: {"choices":[],"usage":{"prompt_tokens":3,"completion_tokens":2,"total_tokens":5}}\n\n'
                    body += "data: [DONE]\n\n"
                return httpx.Response(200, text=body, headers={"content-type": "text/event-stream"})
            message = {"role": "assistant", "content": "hello"}
            if "tools" in payload:
                message.update(content=None, tool_calls=[{
                    "id": "call_1", "type": "function",
                    "function": {"name": "lookup", "arguments": "{}"}
                }])
            return httpx.Response(200, json={"id": "chatcmpl-test", "object": "chat.completion",
                "model": payload["model"], "choices": [{"index": 0, "message": message}],
                "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5}})

        self.app = create_app(PROVIDERS, transport=httpx.MockTransport(upstream), eval_enabled=True)
        self.client = TestClient(self.app)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        self.headers = self.team()

    def team(self, **options):
        result = self.client.post("/api/eval/team", json=options)
        self.assertEqual(result.status_code, 200)
        return {"Authorization": "Bearer " + result.json()["api_key"]}

    def test_provider_names(self):
        self.assertEqual(self.client.get("/api/eval/providers").json(), {"providers": ["groq", "gemini"]})

    def test_auth(self):
        self.assertEqual(self.client.post("/v1/chat/completions", json=REQUEST).status_code, 401)

    def test_unknown_model_routes_and_preserves_usage(self):
        r = self.client.post("/v1/chat/completions", json=REQUEST, headers=self.headers)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers["X-Tomato-Provider"], "groq")
        self.assertEqual(r.json()["usage"]["total_tokens"], 5)
        self.assertEqual(self.calls[0][2], "Bearer fake-groq")

    def test_known_model_uses_gemini(self):
        r = self.client.post("/v1/chat/completions", json={**REQUEST, "model": "gemini-model"}, headers=self.headers)
        self.assertEqual(r.headers["X-Tomato-Provider"], "gemini")

    def test_quality_policy(self):
        r = self.client.post("/v1/chat/completions", json=REQUEST, headers=self.team(policy="best quality"))
        self.assertEqual(r.headers["X-Tomato-Provider"], "gemini")

    def test_chaos_fallback(self):
        r = self.client.post("/v1/chat/completions", json=REQUEST,
                             headers={**self.headers, "X-Tomato-Chaos": "fail-provider=groq"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers["X-Tomato-Provider"], "gemini")
        self.assertEqual(r.headers["X-Tomato-Fallback"], "true")
        self.assertEqual(len(self.calls), 1)

    def test_retry_and_fallback(self):
        for status in (429, 503, "timeout"):
            with self.subTest(status=status):
                self.fail["groq"] = status
                self.calls.clear()
                r = self.client.post("/v1/chat/completions", json=REQUEST, headers=self.headers)
                self.assertEqual(r.headers["X-Tomato-Provider"], "gemini")
                self.assertEqual(len(self.calls), 3)

    def test_stream(self):
        with self.client.stream("POST", "/v1/chat/completions",
                                json={**REQUEST, "stream": True}, headers=self.headers) as r:
            self.assertEqual(r.status_code, 200)
            self.assertIn("text/event-stream", r.headers["content-type"])
            self.assertIn("data: [DONE]", r.read().decode())

    def test_stream_fallback_before_first_chunk(self):
        self.first_stream_error = True
        r = self.client.post("/v1/chat/completions", json={**REQUEST, "stream": True}, headers=self.headers)
        self.assertEqual(r.headers["X-Tomato-Provider"], "gemini")
        self.assertIn("data: [DONE]", r.text)

    def test_tools(self):
        r = self.client.post("/v1/chat/completions", json={**REQUEST, "tools": TOOLS}, headers=self.headers)
        self.assertEqual(self.calls[0][1]["tools"], TOOLS)
        self.assertEqual(r.json()["choices"][0]["message"]["tool_calls"][0]["function"]["name"], "lookup")

    def test_tools_stream(self):
        r = self.client.post("/v1/chat/completions", json={**REQUEST, "tools": TOOLS, "stream": True}, headers=self.headers)
        self.assertIn("tool_calls", r.text)

    def test_rate_limit(self):
        headers = self.team(rpm=1)
        self.assertEqual(self.client.post("/v1/chat/completions", json=REQUEST, headers=headers).status_code, 200)
        self.assertEqual(self.client.post("/v1/chat/completions", json=REQUEST, headers=headers).status_code, 429)
        self.assertEqual(self.client.post("/v1/chat/completions", json=REQUEST, headers=self.headers).status_code, 200)

    def test_zero_rupee_budget_rejects_before_provider(self):
        r = self.client.post("/v1/chat/completions", json=REQUEST, headers=self.team(budget_inr=0))
        self.assertEqual(r.status_code, 429)
        self.assertEqual(r.json()["error"]["code"], "budget_exceeded")
        self.assertEqual(self.calls, [])

    def test_zero_token_budget(self):
        r = self.client.post("/v1/chat/completions", json=REQUEST, headers=self.team(token_budget=0))
        self.assertEqual(r.status_code, 429)
        self.assertEqual(self.calls, [])

    def test_exact_nonstream_accounting(self):
        self.client.post("/v1/chat/completions", json=REQUEST, headers=self.headers)
        usage = self.client.get("/api/team/usage", headers=self.headers).json()
        self.assertEqual(usage["total_tokens"], 5)
        self.assertGreater(usage["spend_inr"], 0)
        self.assertEqual(usage["reserved_tokens"], 0)

    def test_stream_accounting(self):
        self.client.post("/v1/chat/completions", json={**REQUEST, "stream": True}, headers=self.headers)
        usage = self.client.get("/api/team/usage", headers=self.headers).json()
        self.assertEqual(usage["total_tokens"], 5)
        self.assertEqual(usage["estimated_unknown_tokens"], 0)

    def test_missing_stream_usage_not_fabricated(self):
        self.omit_stream_usage = True
        self.client.post("/v1/chat/completions", json={**REQUEST, "stream": True}, headers=self.headers)
        usage = self.client.get("/api/team/usage", headers=self.headers).json()
        self.assertEqual(usage["total_tokens"], 0)
        self.assertGreater(usage["estimated_unknown_tokens"], 0)
        self.assertEqual(usage["reserved_tokens"], 0)

    def test_hooks_disabled(self):
        app = create_app(PROVIDERS, transport=httpx.MockTransport(lambda r: httpx.Response(503)), eval_enabled=False)
        with TestClient(app) as client:
            self.assertEqual(client.post("/api/eval/team").status_code, 404)
            self.assertEqual(client.get("/api/eval/providers").status_code, 404)


class CircuitTests(unittest.TestCase):
    def test_open_half_open_close(self):
        circuit = Circuit(threshold=2, cooldown=30)
        circuit.failure()
        self.assertTrue(circuit.allow())
        circuit.failure()
        self.assertFalse(circuit.allow())
        circuit.opened_at = time.monotonic() - 31
        self.assertTrue(circuit.allow())
        self.assertFalse(circuit.allow())
        circuit.success()
        self.assertTrue(circuit.allow())
