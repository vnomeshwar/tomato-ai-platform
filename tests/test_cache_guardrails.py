import json
import time
import unittest
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient
from gateway.main import create_app
from gateway.providers import Provider
from gateway.guardrails import redact_text

PROVIDER = Provider("groq", "https://groq.test/chat", "fake-key", "test-model")
SCHEMA = {"type":"json_schema","json_schema":{"name":"answer","schema":{
    "type":"object","properties":{"answer":{"type":"string"}},"required":["answer"],"additionalProperties":False}}}


class CacheAndGuardrailTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.outputs = []
        self.low_similarity = False

        async def embed(text):
            # Deliberately high similarity for different entities: the anchor
            # check must still prevent a wrong cache answer.
            return [0, 1] if self.low_similarity and text.startswith("Tell") else [1, 0]

        def downstream(request):
            payload = json.loads(request.content)
            self.calls.append(payload)
            if self.outputs:
                answer = self.outputs.pop(0)
            else:
                answer = "Berlin" if "Germany" in json.dumps(payload) else "Paris"
            return httpx.Response(200, json={"id":"test","model":"test-model","choices":[
                {"index":0,"message":{"role":"assistant","content":answer},"finish_reason":"stop"}],
                "usage":{"prompt_tokens":10,"completion_tokens":2,"total_tokens":12}})

        app = create_app([PROVIDER], transport=httpx.MockTransport(downstream),
                         eval_enabled=True, embedder=embed)
        self.client = TestClient(app)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        self.headers = self.team()

    def team(self, **opts):
        return {"Authorization":"Bearer "+self.client.post("/api/eval/team",json=opts).json()["api_key"]}

    def ask(self, text="What is the capital of France?", headers=None, **opts):
        return self.client.post("/v1/chat/completions",
                                headers=headers or self.headers,
                                json={"model":"auto","messages":[{"role":"user","content":text}],**opts})

    def test_cache_exact_semantic_and_isolation(self):
        self.assertEqual(self.ask().headers["x-tomato-cache"],"MISS")
        self.assertEqual(self.ask().headers["x-tomato-cache-match"],"exact")
        paraphrase = self.ask("Tell me the capital of France.")
        self.assertEqual(paraphrase.headers["x-tomato-cache-match"],"semantic")
        self.assertEqual(paraphrase.json()["usage"]["total_tokens"],0)
        self.assertEqual(len(self.calls),1)
        stats = self.client.get("/api/team/usage",headers=self.headers).json()
        self.assertEqual(stats["total_tokens"],12)
        self.assertEqual(stats["cache"]["semantic_hits"],1)
        self.assertAlmostEqual(stats["cache"]["hit_rate"],2/3)
        self.assertEqual(self.ask(headers=self.team()).headers["x-tomato-cache"],"MISS")

    def test_changed_entity_and_negation_miss(self):
        self.ask()
        out = self.ask("What is the capital of Germany?")
        self.assertEqual(out.headers["x-tomato-cache"],"MISS")
        self.assertEqual(out.json()["choices"][0]["message"]["content"],"Berlin")
        self.assertEqual(self.ask("What is not the capital of France?").headers["x-tomato-cache"],"MISS")

    def test_threshold_and_ttl(self):
        self.low_similarity = True
        headers = self.team(cache_ttl_seconds=1)
        self.ask(headers=headers)
        self.assertEqual(self.ask("Tell me the capital of France.",headers=headers).headers["x-tomato-cache"],"MISS")
        # Simulate elapsed monotonic time without a real sleep.
        with patch("gateway.cache.time.monotonic",return_value=time.monotonic()+2):
            self.assertEqual(self.ask(headers=headers).headers["x-tomato-cache"],"MISS")

    def test_dynamic_tasks_bypass(self):
        self.assertEqual(self.ask("What is my order status?").headers["x-tomato-cache"],"BYPASS")

    def test_config_change_misses(self):
        self.ask(temperature=0)
        self.assertEqual(self.ask(temperature=0,max_tokens=100).headers["x-tomato-cache"],"MISS")

    def test_pii_redaction(self):
        text = "Call +91 98765 43210, email example@example.com, Aadhaar 1234 5678 9012, PAN ABCDE1234F"
        result = self.ask(text)
        self.assertEqual(result.headers["x-tomato-pii-redactions"],"4")
        outgoing = json.dumps(self.calls[-1])
        for label in ("PHONE","EMAIL","AADHAAR","PAN"):
            self.assertIn(f"REDACTED_{label}",outgoing)
        for secret in ("98765 43210","example@example.com","1234 5678 9012","ABCDE1234F"):
            self.assertNotIn(secret,outgoing)
        self.assertEqual(result.headers["x-tomato-cache"],"BYPASS")

    def test_blocked_topic(self):
        headers = self.team(blocked_topics=["politics"])
        result = self.ask("Explain POLITICS",headers=headers)
        self.assertEqual(result.status_code,403)
        self.assertEqual(len(self.calls),0)

    def test_schema_repair_and_accounting(self):
        self.outputs=["not valid JSON",'{"answer":"Paris"}']
        result = self.ask(response_format=SCHEMA)
        self.assertEqual(result.status_code,200)
        self.assertEqual(result.headers["x-tomato-schema-repair"],"true")
        self.assertEqual(len(self.calls),2)
        usage=self.client.get("/api/team/usage",headers=self.headers).json()
        self.assertEqual(usage["total_tokens"],24)

    def test_schema_repair_only_once(self):
        self.outputs=["bad","still bad","unused"]
        result=self.ask(response_format=SCHEMA)
        self.assertEqual(result.status_code,422)
        self.assertEqual(len(self.calls),2)

    def test_schema_stream_buffered(self):
        self.outputs=['{"answer":"Paris"}']
        result=self.ask(response_format=SCHEMA,stream=True)
        self.assertIn("text/event-stream",result.headers["content-type"])
        self.assertIn("data: [DONE]",result.text)
        self.assertEqual(self.calls[0]["stream"],False)

    def test_schema_ref_rejected(self):
        result=self.ask(response_format={"type":"json_schema","json_schema":{"schema":{"$ref":"https://example.com/test"}}})
        self.assertEqual(result.status_code,400)
        self.assertEqual(len(self.calls),0)
