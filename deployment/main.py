"""Single-host competition demo: mount independently runnable services and run workers.
Use one process and a persistent local volume. Local multi-service Compose remains supported.
"""
from contextlib import asynccontextmanager
import asyncio
import os

import httpx
from dotenv import load_dotenv
from fastapi.responses import HTMLResponse
from gateway.main import create_app as gateway_app
from control_plane.main import create_app as control_app
from refund_agent.main import create_app as refund_app
from control_plane.registry import Registry
from gateway.teams import Teams
from trace_worker.store import TraceStore
from eval_runner.main import eval_loop, trace_loop

load_dotenv()

def create_app():
    database=os.getenv("TOMATO_DB_PATH","data/tomato.sqlite3")
    port=os.getenv("PORT","8000")
    url=f"http://127.0.0.1:{port}"
    gateway=gateway_app(database=database)
    control=control_app(database=database)
    agent=refund_app(gateway_url=url)
    original=gateway.router.lifespan_context
    original_close=gateway.state.close_resources

    def close_resources():
        original_close()
        control.state.close_resources()
        agent.state.close_resources()

    gateway.state.close_resources=close_resources

    @asynccontextmanager
    async def lifespan(application):
        async with original(gateway),agent.router.lifespan_context(agent):
            async with httpx.AsyncClient(base_url=url,timeout=90,trust_env=False) as client:
                registry,teams,traces=Registry(database),Teams(database),TraceStore(database)
                jobs=[asyncio.create_task(eval_loop(registry,teams,client)),
                      asyncio.create_task(trace_loop(traces))]
                try:
                    yield
                finally:
                    for job in jobs: job.cancel()
                    await asyncio.gather(*jobs,return_exceptions=True)
                    # Close connections after loops have stopped; locks protect in-flight DB operations.
                    for store in (registry,teams,traces):
                        await asyncio.to_thread(store.close)

    gateway.router.lifespan_context=lifespan
    gateway.mount("/admin",control)
    gateway.mount("/agent",agent)

    @gateway.get("/",response_class=HTMLResponse)
    async def home():
        return """<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Tomato AI Platform</title>
<style>body{max-width:860px;margin:70px auto;padding:0 24px;font:16px/1.6 system-ui;background:#101218;color:#e8ebf1}h1{font-size:40px;letter-spacing:-1px}a{color:#ff8579;text-decoration:none}section{border:1px solid #303746;border-radius:14px;padding:22px;margin:16px 0;background:#191d26}p{color:#a9b3c2}</style>
<strong style="color:#ff6b61">● TOMATO AI</strong><h1>Internal LLM platform</h1><p>OpenAI-compatible gateway, budget controls, routing, guardrails, evaluations and traceable refund agent.</p>
<section><h2><a href="/docs">Gateway API</a></h2><p>API documentation, health and chat completions.</p></section>
<section><h2><a href="/admin/">Control plane</a></h2><p>Authenticated metrics, prompt registry, teams and evaluation runs.</p></section>
<section><h2><a href="/agent/">Refund resolution agent</a></h2><p>Tool-calling reference app. Requires a gateway team key. All refunds are simulated.</p></section>
<a href="/healthz">Gateway health</a></html>"""
    return gateway

app=create_app()
