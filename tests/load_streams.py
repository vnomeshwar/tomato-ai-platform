"""Credential-free 50-concurrent-stream load test with real loopback HTTP and synthetic provider.
Reports gateway observed request latency minus upstream interval, not production provider latency.
"""
import asyncio
import argparse
import json
import socket
import tempfile
import time
from pathlib import Path
from uuid import uuid4

import httpx
import uvicorn
from fastapi import FastAPI
from starlette.responses import StreamingResponse
from gateway.main import create_app
from gateway.providers import Provider
from trace_worker.store import percentile

def bind():
    sock=socket.socket(socket.AF_INET,socket.SOCK_STREAM)
    sock.bind(("127.0.0.1",0))
    sock.listen(128)
    return sock,sock.getsockname()[1]

async def launch(app,sock):
    config=uvicorn.Config(app,log_level="warning",access_log=False,lifespan="on")
    server=uvicorn.Server(config)
    task=asyncio.create_task(server.serve(sockets=[sock]))
    for _ in range(200):
        if server.started:return server,task
        if task.done():await task;raise RuntimeError("Server failed")
        await asyncio.sleep(.02)
    raise RuntimeError("Timed out starting server")

async def main(concurrency):
    provider=FastAPI()
    @provider.post("/v1/chat/completions")
    async def fake():
        async def events():
            for i in range(5):
                await asyncio.sleep(.010)
                yield "data: "+json.dumps({"id":"synthetic","object":"chat.completion.chunk","choices":[{"index":0,"delta":{"content":"x"},"finish_reason":None}]})+"\n\n"
            yield 'data: {"choices":[],"usage":{"prompt_tokens":10,"completion_tokens":5,"total_tokens":15}}\n\n'
            yield "data: [DONE]\n\n"
        return StreamingResponse(events(),media_type="text/event-stream")
    ps,pp=bind();gs,gp=bind()
    servers=[]
    with tempfile.TemporaryDirectory() as folder:
        app=create_app([Provider("groq",f"http://127.0.0.1:{pp}/v1/chat/completions","synthetic","mock-model")],database=str(Path(folder)/"load.sqlite3"),eval_enabled=True)
        try:
            servers.append(await launch(provider,ps))
            servers.append(await launch(app,gs))
            async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{gp}",timeout=30,trust_env=False,limits=httpx.Limits(max_connections=100,max_keepalive_connections=100)) as client:
                r=await client.post("/api/eval/team",json={"rpm":1000,"cache_enabled":False,"budget_inr":100})
                r.raise_for_status()
                headers={"Authorization":"Bearer "+r.json()["api_key"]}
                async def send():
                    async with client.stream("POST","/v1/chat/completions",headers=headers,json={"model":"auto","stream":True,"messages":[{"role":"user","content":"Synthetic stream "+uuid4().hex}],"max_tokens":32}) as r:
                        seen=0;done=False
                        async for line in r.aiter_lines():
                            if line=="data: [DONE]":done=True
                            elif line.startswith("data: "):seen+=1
                        return r.status_code==200 and done and seen>=6,r.headers.get("x-tomato-trace-id")
                # Warm up once, then start all streams together.
                await send()
                start=time.perf_counter()
                results=await asyncio.gather(*(send() for _ in range(concurrency)))
                wall=time.perf_counter()-start
            for _ in range(100):
                await asyncio.to_thread(app.state.trace_store.drain,1000)
                rows=await asyncio.to_thread(app.state.trace_store.list,concurrency+1)
                ids={trace for _,trace in results}
                matched=[r for r in rows if r["id"] in ids]
                if len(matched)==concurrency:break
                await asyncio.sleep(.05)
            overhead=[max(0,r["latency_ms"]-r["provider_ms"]) for r in matched if r["status"]==200]
            successful=sum(ok for ok,_ in results)
            report={"concurrent_streams":concurrency,"completed_streams":successful,"traces":len(matched),"wall_seconds":round(wall,3),
                    "gateway_overhead_p50_ms":round(percentile(overhead,.5),3),"gateway_overhead_p95_ms":round(percentile(overhead,.95),3),
                    "end_to_end_p95_ms":round(percentile([r["latency_ms"] for r in matched],.95),3),
                    "target_p95_under_50ms":len(overhead)==concurrency and percentile(overhead,.95)<50,
                    "provider":"synthetic delayed SSE over loopback HTTP; not real provider quota"}
            print(json.dumps(report,indent=2))
            if successful!=concurrency or len(matched)!=concurrency: raise SystemExit(1)
        finally:
            for server,task in servers:server.should_exit=True
            await asyncio.gather(*(task for _,task in servers),return_exceptions=True)
            app.state.close_resources()

if __name__=="__main__":
    parser=argparse.ArgumentParser();parser.add_argument("--concurrency",type=int,default=50)
    asyncio.run(main(parser.parse_args().concurrency))
