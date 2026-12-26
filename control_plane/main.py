"""Authenticated control-plane API and browser dashboard."""
import asyncio
import hmac
import os
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv
from fastapi import FastAPI, Depends, HTTPException, Query
from fastapi.responses import HTMLResponse
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from pydantic import BaseModel, Field
from control_plane.registry import Registry
from trace_worker.store import TraceStore
from gateway.teams import Teams, TeamOptions

class PromptCreate(BaseModel):
    name: str
    template: str

class Promotion(BaseModel):
    version: int = Field(ge=1)

class Case(BaseModel):
    input: str = Field(min_length=1, max_length=4000)
    expected: str = Field(min_length=1, max_length=1000)
    variables: dict[str,str] = Field(default_factory=dict)

class DatasetCreate(BaseModel):
    name: str = Field(min_length=1,max_length=80)
    cases: list[Case] = Field(min_length=1,max_length=20)

class EvalCreate(BaseModel):
    prompt_name: str
    versions: list[int] = Field(min_length=2,max_length=2)
    providers: list[Literal["groq","gemini"]] = Field(min_length=2,max_length=2)
    dataset_id: str

def create_app(database=None, admin_key=None):
    load_dotenv()
    db=database or os.getenv("TOMATO_DB_PATH","data/tomato.sqlite3")
    key=os.getenv("TOMATO_ADMIN_KEY","") if admin_key is None else admin_key
    registry, traces, teams=Registry(db), TraceStore(db), Teams(db)
    app=FastAPI(title="Tomato AI Control Plane",version="0.5.0")
    app.state.registry=registry
    app.state.traces=traces
    def close_resources():
        registry.close()
        traces.close()
        teams.close()
    app.state.close_resources=close_resources
    bearer=HTTPBearer(auto_error=False)

    async def auth(credentials: HTTPAuthorizationCredentials | None=Depends(bearer)):
        if not key or not credentials or not hmac.compare_digest(key.encode(),credentials.credentials.encode()):
            raise HTTPException(401,"Admin authentication required")

    async def dbcall(fn,*args):
        try:
            return await asyncio.to_thread(fn,*args)
        except KeyError:
            raise HTTPException(404,"Resource not found") from None
        except ValueError:
            raise HTTPException(400,"Invalid resource or template variables") from None

    @app.get("/healthz")
    async def healthz():
        return {"status":"ok","service":"control-plane"}

    @app.get("/",response_class=HTMLResponse)
    async def dashboard():
        return Path(__file__).with_name("dashboard.html").read_text(encoding="utf-8")

    @app.get("/api/admin/prompts",dependencies=[Depends(auth)])
    async def prompts():
        return await dbcall(registry.prompts)

    @app.post("/api/admin/prompts",dependencies=[Depends(auth)])
    async def add_prompt(body:PromptCreate):
        return {"name":body.name,"version":await dbcall(registry.add_version,body.name,body.template)}

    @app.post("/api/admin/prompts/{name}/promote",dependencies=[Depends(auth)])
    async def promote(name:str,body:Promotion):
        await dbcall(registry.promote,name,body.version)
        return {"name":name,"active_version":body.version}

    @app.get("/api/admin/datasets",dependencies=[Depends(auth)])
    async def datasets():
        return await dbcall(registry.datasets)

    @app.post("/api/admin/datasets",dependencies=[Depends(auth)])
    async def dataset(body:DatasetCreate):
        return {"id":await dbcall(registry.dataset,body.name,[c.model_dump() for c in body.cases])}

    @app.get("/api/admin/evals",dependencies=[Depends(auth)])
    async def evals():
        return await dbcall(registry.jobs)

    @app.post("/api/admin/evals",dependencies=[Depends(auth)],status_code=202)
    async def queue(body:EvalCreate):
        if len(set(body.versions))!=2 or set(body.providers)!={"groq","gemini"}:
            raise HTTPException(400,"Select two different prompt versions and both providers")
        dataset=await dbcall(registry.get_dataset,body.dataset_id)
        for version in body.versions:
            for case in dataset["cases"]:
                await dbcall(registry.render,body.prompt_name,version,case["variables"])
        return {"id":await dbcall(registry.queue,body.model_dump()),"status":"queued"}

    @app.get("/api/admin/evals/{run_id}",dependencies=[Depends(auth)])
    async def eval_job(run_id:str):
        return await dbcall(registry.job,run_id)

    @app.get("/api/admin/traces",dependencies=[Depends(auth)])
    async def trace_list(limit:int=Query(100,ge=1,le=1000),team_id:str|None=None):
        return await dbcall(traces.list,limit,team_id)

    @app.get("/api/admin/metrics",dependencies=[Depends(auth)])
    async def metrics():
        return await dbcall(traces.metrics)

    @app.get("/api/admin/teams",dependencies=[Depends(auth)])
    async def team_list():
        return await dbcall(teams.list)

    @app.post("/api/admin/teams",dependencies=[Depends(auth)])
    async def create_team(body:TeamOptions):
        new_key=await dbcall(teams.create,body)
        team=await dbcall(teams.find,new_key)
        return {"team_id":team.id,"api_key":new_key}

    return app

app=create_app()
