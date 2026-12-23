import asyncio
import json
import unittest
from concurrent.futures import ThreadPoolExecutor

import httpx
from fastapi.testclient import TestClient

from refund_agent.main import create_app
from refund_agent.orders import Orders
from gateway.main import create_app as gateway_app
from gateway.providers import Provider
from refund_agent.agent import resolve

class OrderTests(unittest.TestCase):
    def test_confirmation_policy_isolation_and_idempotency(self):
        store=Orders()
        store.seed("a");store.seed("b")
        self.assertEqual(store.refund("a","ORD-1001",False)["status"],"confirmation_required")
        self.assertTrue(store.eligibility("a","ORD-1001")["eligible"])
        self.assertEqual(store.refund("a","ORD-1003",True)["status"],"denied")
        with ThreadPoolExecutor(max_workers=8) as executor:
            receipts=list(executor.map(lambda _:store.refund("a","ORD-1001",True),range(8)))
        self.assertEqual(len({r["refund_id"] for r in receipts}),1)
        self.assertEqual(sum(r["status"]=="simulated_refund" for r in receipts),1)
        self.assertEqual(receipts[0]["amount_inr"],449)
        self.assertTrue(store.eligibility("b","ORD-1001")["eligible"])

class AgentTests(unittest.TestCase):
    def setup_agent(self, *, inject=False, wrong_id=False, early_answer=False, unavailable=False):
        self.requests=[]
        def upstream(req):
            self.requests.append(req)
            if req.url.path=="/api/team/usage":
                if req.headers.get("Authorization")!="Bearer test-key":
                    return httpx.Response(401)
                return httpx.Response(200,json={"team_id":"team-a"})
            if unavailable:
                return httpx.Response(429)
            body=json.loads(req.content)
            assert req.url.path=="/v1/chat/completions"
            assert req.headers["Authorization"]=="Bearer test-key"
            stage=body["messages"][-1]["content"]
            order_id=body["tools"][0]["function"]["parameters"]["properties"]["order_id"]["enum"][0]
            names=[]
            if early_answer: names=[]
            elif inject and "get_order exactly" in stage: names=["issue_refund","get_order"]
            elif "get_order exactly" in stage: names=["get_order"]
            elif "check_refund_eligibility exactly" in stage: names=["check_refund_eligibility"]
            elif "issue_refund exactly" in stage: names=["issue_refund"]
            message={"role":"assistant","content":"Checked the order using policy."}
            if names:
                message["content"]=None
                message["tool_calls"]=[{"id":f"call_{len(self.requests)}_{i}","type":"function","function":{"name":name,"arguments":json.dumps({"order_id":"ORD-1002" if wrong_id else order_id})}} for i,name in enumerate(names)]
            return httpx.Response(200,headers={"x-tomato-provider":"groq","x-tomato-trace-id":f"trace-{len(self.requests)}"},json={"choices":[{"message":message}],"usage":{"total_tokens":30}})
        app=create_app(gateway_url="http://gateway.test",transport=httpx.MockTransport(upstream))
        return app
    def send(self,app,order="ORD-1001",confirmed=False,key="test-key"):
        with TestClient(app) as c:
            return c.post("/api/refund/resolve",headers={"Authorization":"Bearer "+key},
                          json={"order_id":order,"confirm_refund":confirmed})

    def test_preview_requires_confirmation_and_traces(self):
        app=self.setup_agent();response=self.send(app)
        self.assertEqual(response.status_code,200)
        result=response.json()
        self.assertEqual(result["status"],"confirmation_required")
        self.assertEqual([x["name"] for x in result["tools"]],["get_order","check_refund_eligibility"])
        self.assertEqual(len(result["gateway_calls"]),3)
        self.assertTrue(all(x["trace_id"] for x in result["gateway_calls"]))
        self.assertTrue(app.state.orders.eligibility("team-a","ORD-1001")["eligible"])
        self.assertTrue(all(r.url.host=="gateway.test" for r in self.requests))

    def test_confirm_refund_and_second_request_idempotent(self):
        app=self.setup_agent()
        first=self.send(app,confirmed=True).json()
        self.assertEqual(first["status"],"simulated_refund")
        second=self.send(app,confirmed=True).json()
        self.assertEqual(second["status"],"already_refunded")
        self.assertEqual(first["receipt"]["refund_id"],second["order"]["refund_id"])

    def test_uneligible_order_not_refunded(self):
        app=self.setup_agent();r=self.send(app,"ORD-1003",True)
        self.assertEqual(r.json()["status"],"not_eligible")
        self.assertNotIn("issue_refund",[x["name"] for x in r.json()["tools"]])

    def test_prompt_injection_can_not_execute_refund_early(self):
        app=self.setup_agent(inject=True)
        r=self.send(app,confirmed=False)
        self.assertEqual(r.status_code,200)
        self.assertIn("error",r.json()["tools"][0]["result"])
        self.assertEqual(r.json()["status"],"confirmation_required")
        self.assertTrue(app.state.orders.eligibility("team-a","ORD-1001")["eligible"])

    def test_wrong_order_cannot_be_read_or_mutated(self):
        app=self.setup_agent(wrong_id=True)
        r=self.send(app,confirmed=True)
        self.assertEqual(r.status_code,502)
        self.assertIsNone(app.state.orders.get("team-a","ORD-1002")["refund_id"])

    def test_early_text_is_not_fake_tool_success(self):
        app=self.setup_agent(early_answer=True)
        self.assertEqual(self.send(app).status_code,502)

    def test_gateway_auth_and_budget_errors(self):
        app=self.setup_agent(unavailable=True)
        self.assertEqual(self.send(app,key="bad").status_code,401)
        self.assertEqual(self.send(app).status_code,429)

    def test_dashboard(self):
        app=self.setup_agent()
        with TestClient(app) as c:
            self.assertEqual(c.get("/healthz").status_code,200)
            self.assertIn("Refund resolution",c.get("/").text)

    def test_agent_through_actual_gateway_with_fake_upstream(self):
        """Verify actual data-plane auth, tool forwarding and tracing, not just mocked agent HTTP."""
        def provider(req):
            body=json.loads(req.content)
            stage=body["messages"][-1]["content"]
            tool=None
            for name in ("get_order","check_refund_eligibility","issue_refund"):
                if name+" exactly" in stage:tool=name
            message={"role":"assistant","content":"Verified result."}
            if tool:
                message["content"]=None
                message["tool_calls"]=[{"id":"call_"+tool,"type":"function","function":{"name":tool,"arguments":'{"order_id":"ORD-1001"}'}}]
            return httpx.Response(200,json={"id":"chat","choices":[{"message":message}],"usage":{"prompt_tokens":25,"completion_tokens":5,"total_tokens":30}})
        gw=gateway_app([Provider("groq","https://fake.test","no-secret","fake-model")],transport=httpx.MockTransport(provider),eval_enabled=True)
        async def go():
            async with gw.router.lifespan_context(gw):
                async with httpx.AsyncClient(base_url="http://gateway.test",transport=httpx.ASGITransport(app=gw)) as c:
                    key=(await c.post("/api/eval/team",json={"cache_enabled":False})).json()["api_key"]
                    return await resolve(c,Orders(),key,"ORD-1001","Please refund.",True)
        result=asyncio.run(go())
        self.assertEqual(result["status"],"simulated_refund")
        self.assertEqual(len(result["gateway_calls"]),4)
        self.assertTrue(all(x["trace_id"] for x in result["gateway_calls"]))
        self.assertEqual(gw.state.trace_store.drain(),4)
        self.assertEqual(gw.state.trace_store.metrics()["requests"],4)
