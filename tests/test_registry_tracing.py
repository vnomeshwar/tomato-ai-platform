import asyncio
import json
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from control_plane.main import create_app as control
from control_plane.registry import Registry
from eval_runner.main import run_job
from gateway.main import create_app
from gateway.teams import Teams
from trace_worker.store import TraceStore
from tests.test_gateway import PROVIDERS, REQUEST

class RegistryTests(unittest.TestCase):
    def test_versions_render_and_promote(self):
        r=Registry()
        self.assertEqual(r.add_version("refund","v1 {region}"),1)
        self.assertEqual(r.add_version("refund","v2 {region}"),2)
        self.assertEqual(r.render("refund",None,{"region":"India"}),(1,"v1 India"))
        r.promote("refund",2)
        self.assertEqual(r.render("refund",None,{"region":"India"}),(2,"v2 India"))
        self.assertEqual(r.render("refund",1,{"region":"India"}),(1,"v1 India"))
        with self.assertRaises(ValueError): r.render("refund",None,{})
        with self.assertRaises(ValueError): r.add_version("refund","{region.__class__}")

    def test_admin_auth_and_queue(self):
        app=control(":memory:","secret")
        with TestClient(app) as c:
            self.assertEqual(c.get("/api/admin/metrics").status_code,401)
            self.assertEqual(c.get("/").status_code,200)
            h={"Authorization":"Bearer secret"}
            for text in ["v1","v2"]:
                self.assertEqual(c.post("/api/admin/prompts",json={"name":"p","template":text},headers=h).status_code,200)
            d=c.post("/api/admin/datasets",headers=h,json={"name":"data","cases":[{"input":"hello","expected":"OK"}]}).json()["id"]
            job=c.post("/api/admin/evals",headers=h,json={"prompt_name":"p","versions":[1,2],"providers":["groq","gemini"],"dataset_id":d})
            self.assertEqual(job.status_code,202)
            run_id=job.json()["id"]
            self.assertEqual(app.state.registry.claim()[0],run_id)
            self.assertIsNone(app.state.registry.claim())
            app.state.registry.finish(run_id,{"comparisons":[]})
            self.assertEqual(c.get("/api/admin/evals/"+run_id,headers=h).json()["status"],"completed")
            self.assertEqual(c.post("/api/admin/prompts/p/promote",headers=h,json={"version":2}).json()["active_version"],2)
            self.assertEqual(c.post("/api/admin/teams",headers=h,json={}).status_code,200)
            self.assertNotIn("key_hash",str(c.get("/api/admin/teams",headers=h).json()))

    def test_trace_metadata_prompt_promotion_and_usage(self):
        seen=[]
        def upstream(req):
            seen.append(json.loads(req.content))
            return httpx.Response(200,json={"id":"c","choices":[{"message":{"role":"assistant","content":"OK"}}],
                                           "usage":{"prompt_tokens":10,"completion_tokens":2,"total_tokens":12}})
        with tempfile.TemporaryDirectory() as folder, ExitStack() as stack:
            db=str(Path(folder)/"shared.sqlite3")
            admin=control(db,"secret")
            stack.callback(admin.state.close_resources)
            app=create_app(PROVIDERS,transport=httpx.MockTransport(upstream),database=db,eval_enabled=True)
            stack.callback(app.state.close_resources)
            with TestClient(admin) as a,TestClient(app) as c:
                ah={"Authorization":"Bearer secret"}
                for txt in ["old {region}","new {region}"]:
                    a.post("/api/admin/prompts",headers=ah,json={"name":"refund","template":txt})
                a.post("/api/admin/prompts/refund/promote",headers=ah,json={"version":2})
                team=c.post("/api/eval/team",json={"cache_enabled":False}).json()["api_key"]
                h={"Authorization":"Bearer "+team,"X-Tomato-Chaos":"fail-provider=groq"}
                r=c.post("/v1/chat/completions",headers=h,json={**REQUEST,"messages":[{"role":"user","content":"email synthetic@example.com"}],
                    "prompt":{"name":"refund","variables":{"region":"India"}}})
                self.assertEqual(r.status_code,200)
                self.assertEqual(r.headers["x-tomato-prompt-version"],"2")
                self.assertEqual(seen[0]["messages"][0]["content"],"new India")
                self.assertNotIn("synthetic@example.com",str(seen))
                trace_id=r.headers["x-tomato-trace-id"]
            traces=TraceStore(db)
            stack.callback(traces.close)
            self.assertEqual(traces.drain(),1)
            self.assertEqual(traces.drain(),0)
            record=traces.list()[0]
            self.assertEqual(record["id"],trace_id)
            self.assertEqual(record["provider"],"gemini")
            self.assertTrue(record["fallback"])
            self.assertEqual(record["prompt_version"],2)
            self.assertEqual(record["prompt_tokens"],10)
            self.assertEqual(record["completion_tokens"],2)
            self.assertNotIn("synthetic@example.com",str(record))
            self.assertEqual(traces.metrics()["requests"],1)
            self.assertEqual(traces.metrics()["by_team"][0]["tokens"],12)

    def test_eval_fallback_does_not_count_as_requested_model(self):
        registry=Registry()
        teams=Teams()
        d=registry.dataset("sample",[{"input":"question","expected":"YES","variables":{}}])
        config={"prompt_name":"p","versions":[1,2],"providers":["groq","gemini"],"dataset_id":d}
        def upstream(req):
            p=json.loads(req.content)
            provider=p["model"] if p["model"]=="groq" else "groq"
            return httpx.Response(200,json={"choices":[{"message":{"content":"yes"}}]},headers={"x-tomato-provider":provider,"x-tomato-trace-id":"sample"})
        async def test():
            async with httpx.AsyncClient(base_url="http://test",transport=httpx.MockTransport(upstream)) as client:
                return await run_job(registry,teams,client,config)
        rows=asyncio.run(test())["comparisons"]
        self.assertEqual(len(rows),4)
        self.assertEqual([r["accuracy"] for r in rows],[1,0,1,0])
        self.assertEqual(rows[1]["successful_on_requested_model"],0)

    def test_metrics_percentile_errors_and_spend(self):
        s=TraceStore()
        events=[{"id":str(i),"created_at":i,"team_id":"a","latency_ms":i,
                 "prompt_tokens":1,"completion_tokens":2,"cost_inr":.01,"status":500 if i==20 else 200,
                 "cache":"HIT" if i==1 else "MISS"} for i in range(1,21)]
        s.enqueue(events);s.drain()
        m=s.metrics()
        self.assertEqual(m["p50_ms"],10)
        self.assertEqual(m["p95_ms"],19)
        self.assertAlmostEqual(m["error_rate"],.05)
        self.assertAlmostEqual(m["spend_inr"],.2)
        self.assertEqual(m["by_team"][0]["tokens"],60)
