"""Local smoke test: four small REAL LLM calls; paid quota may be consumed."""
import os
import time
from uuid import uuid4
import httpx
from dotenv import load_dotenv

def main():
    load_dotenv()
    key=os.getenv("TOMATO_ADMIN_KEY")
    if not key:
        raise SystemExit("Set TOMATO_ADMIN_KEY in private .env first")
    with httpx.Client(base_url="http://127.0.0.1:8001",headers={"Authorization":"Bearer "+key},timeout=15,trust_env=False) as client:
        def post(path,body):
            r=client.post("/api/admin/"+path,json=body)
            r.raise_for_status()
            return r.json()
        name="eval-"+uuid4().hex[:8]
        post("prompts",{"name":name,"template":"Classify the ticket as REFUND or OTHER. Use only the label. Language: {language}."})
        post("prompts",{"name":name,"template":"Return exactly REFUND if the customer requests a refund; otherwise OTHER. Use no punctuation. Language: {language}."})
        dataset=post("datasets",{"name":"synthetic-refund","cases":[{"input":"I want my money back for this cancelled order.","expected":"REFUND","variables":{"language":"English"}}]})
        job=post("evals",{"prompt_name":name,"versions":[1,2],"providers":["groq","gemini"],"dataset_id":dataset["id"]})
        print("Eval queued; waiting for background worker...",flush=True)
        end=time.monotonic()+240
        while time.monotonic()<end:
            r=client.get("/api/admin/evals/"+job["id"]);r.raise_for_status();run=r.json()
            if run["status"] not in {"queued","running"}:
                break
            time.sleep(2)
        else:
            raise SystemExit("Job still queued/running; check the worker terminal.")
        print("RUN:",run["status"])
        for row in (run["result"] or {}).get("comparisons",[]):
            print(f"v{row['version']} {row['provider']}: accuracy={row['accuracy']:.0%}, latency={row['mean_latency_ms']:.1f}ms, INR={row['cost_inr']:.6f}, requested model={row['successful_on_requested_model']}/{row['cases']}")
        print("PROMOTION:",post("prompts/"+name+"/promote",{"version":2})["active_version"])
        time.sleep(1)
        r=client.get("/api/admin/metrics");r.raise_for_status()
        print("TRACE METRICS:",r.json()["requests"],"requests; p95",r.json()["p95_ms"],"ms")
        if run["status"]!="completed":
            raise SystemExit("Partial/failed run: a provider did not complete on the requested model. See dashboard.")

if __name__=="__main__":
    main()
