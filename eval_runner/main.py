"""Pin prompt versions and compare models through the real gateway."""
import asyncio
import os
import statistics
import time

import httpx
from dotenv import load_dotenv
from control_plane.registry import Registry
from gateway.teams import Teams, TeamOptions
from trace_worker.store import TraceStore

def normalized(value):
    return " ".join(value.strip().casefold().split())

async def run_job(registry,teams,client,config):
    dataset=await asyncio.to_thread(registry.get_dataset,config["dataset_id"])
    key=await asyncio.to_thread(teams.create,TeamOptions(rpm=120,budget_inr=50,cache_enabled=False))
    team=await asyncio.to_thread(teams.find,key)
    headers={"Authorization":"Bearer "+key}
    rows=[]
    for version in config["versions"]:
        for provider in config["providers"]:
            cases=[]
            for i,case in enumerate(dataset["cases"]):
                before=await asyncio.to_thread(teams.usage,team)
                start=time.perf_counter()
                result={"case":i+1,"status":0,"correct":False,"actual_provider":None,"trace_id":None}
                try:
                    response=await client.post("/v1/chat/completions",headers=headers,json={
                        "model":provider,"messages":[{"role":"user","content":case["input"]}],
                        "prompt":{"name":config["prompt_name"],"version":version,"variables":case["variables"]},
                        "temperature":0,"max_tokens":128})
                    result.update(status=response.status_code,actual_provider=response.headers.get("x-tomato-provider"),
                                  trace_id=response.headers.get("x-tomato-trace-id"))
                    if response.is_success and result["actual_provider"]==provider:
                        answer=response.json()["choices"][0]["message"].get("content")
                        result["correct"]=isinstance(answer,str) and normalized(answer)==normalized(case["expected"])
                except (httpx.HTTPError,ValueError,KeyError,IndexError,TypeError):
                    pass
                result["latency_ms"]=round((time.perf_counter()-start)*1000,2)
                after=await asyncio.to_thread(teams.usage,team)
                result["cost_inr"]=round(after["spend_inr"]-before["spend_inr"],6)
                result["estimated_unknown_inr"]=round(after["estimated_unknown_spend_inr"]-before["estimated_unknown_spend_inr"],6)
                cases.append(result)
            matched=[r for r in cases if r["status"]==200 and r["actual_provider"]==provider]
            rows.append({"version":version,"provider":provider,"cases":len(cases),
                         "successful_on_requested_model":len(matched),"accuracy":sum(r["correct"] for r in cases)/len(cases),
                         "mean_latency_ms":round(statistics.mean(r["latency_ms"] for r in cases),2),
                         "cost_inr":round(sum(r["cost_inr"] for r in cases),6),
                         "estimated_unknown_inr":round(sum(r["estimated_unknown_inr"] for r in cases),6),"details":cases})
    return {"team_id":team.id,"scoring":"case-insensitive normalized exact match; fallback/errors score zero",
            "comparisons":rows}

async def eval_loop(registry,teams,client):
    while True:
        job=await asyncio.to_thread(registry.claim)
        if job is None:
            await asyncio.sleep(.5)
            continue
        run_id,config=job
        try:
            result=await run_job(registry,teams,client,config)
            success=all(row["successful_on_requested_model"]==row["cases"] for row in result["comparisons"])
            await asyncio.to_thread(registry.finish,run_id,result,"completed" if success else "partial")
        except Exception:
            await asyncio.to_thread(registry.finish,run_id,{"error":"Evaluation worker failed"},"failed")

async def trace_loop(store):
    while True:
        if not await asyncio.to_thread(store.drain,100):
            await asyncio.sleep(.2)

async def main():
    load_dotenv()
    db=os.getenv("TOMATO_DB_PATH","data/tomato.sqlite3")
    url=os.getenv("TOMATO_GATEWAY_URL","http://127.0.0.1:8000")
    print("Tomato evaluation worker started",flush=True)
    async with httpx.AsyncClient(base_url=url,timeout=90,trust_env=False) as client:
        if os.getenv("TOMATO_COMBINED_WORKER","false").lower()=="true":
            await asyncio.gather(eval_loop(Registry(db),Teams(db),client),trace_loop(TraceStore(db)))
        else:
            await eval_loop(Registry(db),Teams(db),client)

if __name__=="__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
