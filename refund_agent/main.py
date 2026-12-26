"""Reference app on port 8002. It accepts team keys, not provider credentials."""
import os
from pathlib import Path
from contextlib import asynccontextmanager
from typing import Literal

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, Depends, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field

from .agent import resolve, AgentError
from .orders import Orders

class RefundRequest(BaseModel):
    order_id: str = Field(pattern=r"^ORD-[0-9]{4}$")
    customer_message: str = Field(default="Please check whether I can get a refund.",min_length=1,max_length=1200)
    confirm_refund: bool = False
    model: Literal["auto","groq","gemini"]="auto"

def create_app(gateway_url=None, database=None, transport=None):
    load_dotenv()
    url=gateway_url or os.getenv("TOMATO_GATEWAY_URL","http://127.0.0.1:8000")
    store=Orders(database or (":memory:" if transport is not None else os.getenv("TOMATO_ORDERS_DB_PATH","data/orders.sqlite3")))
    bearer=HTTPBearer(auto_error=False)
    @asynccontextmanager
    async def lifespan(application):
        async with httpx.AsyncClient(base_url=url.rstrip("/"),timeout=75,trust_env=False,transport=transport) as client:
            application.state.gateway=client
            yield
    app=FastAPI(title="Tomato Refund Resolution Agent",version="0.6.0",lifespan=lifespan)
    app.state.orders=store
    app.state.close_resources=store.close
    @app.get("/healthz")
    async def health():
        return {"status":"ok","service":"refund-agent"}
    @app.get("/",response_class=HTMLResponse)
    async def dashboard():
        return Path(__file__).with_name("index.html").read_text(encoding="utf-8")
    @app.exception_handler(RequestValidationError)
    async def invalid(request,exc):
        return JSONResponse(status_code=400,content={"error":"Invalid refund request"})
    @app.post("/api/refund/resolve")
    async def refund(body:RefundRequest,request:Request,auth:HTTPAuthorizationCredentials|None=Depends(bearer)):
        if not auth:
            raise HTTPException(401,"A gateway team API key is required")
        try:
            return await resolve(request.app.state.gateway,store,auth.credentials,body.order_id,
                                 body.customer_message,body.confirm_refund,body.model)
        except AgentError as e:
            return JSONResponse(status_code=e.status,content={"error":e.message,"gateway_calls":e.turns})
    return app

app=create_app()
