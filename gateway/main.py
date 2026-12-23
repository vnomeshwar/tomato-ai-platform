"""OpenAI-compatible gateway: provider adapters, auth and streaming failover."""
import asyncio
import json
import os
from contextlib import asynccontextmanager
from typing import Any

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, Depends, Header, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field

from .providers import Circuit, Provider, configured_providers, route
from .teams import Team, TeamOptions, Teams


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="allow")
    model: str = "auto"
    messages: list[dict[str, Any]] = Field(min_length=1)
    stream: bool = False
    tools: list[dict[str, Any]] | None = None


class UpstreamFailure(Exception):
    def __init__(self, status: int = 503):
        self.status = status


def error(status: int, message: str, code: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={
        "error": {"message": message, "type": code, "code": code}
    })


async def next_event(lines):
    while True:
        line = await anext(lines)
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if not data:
            continue
        if data != "[DONE]":
            try:
                obj = json.loads(data)
            except ValueError:
                raise UpstreamFailure() from None
            if not isinstance(obj, dict) or "error" in obj:
                raise UpstreamFailure()
        return data


def create_app(providers: list[Provider] | None = None, *,
               transport: httpx.AsyncBaseTransport | None = None,
               eval_enabled: bool | None = None) -> FastAPI:
    load_dotenv()
    provider_list = configured_providers() if providers is None else providers
    hooks = (os.getenv("TOMATO_ENABLE_EVAL_HOOKS", "false").lower() == "true"
             if eval_enabled is None else eval_enabled)
    teams = Teams()
    circuits = {p.name: Circuit() for p in provider_list}
    bearer = HTTPBearer(auto_error=False)

    @asynccontextmanager
    async def lifespan(application):
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(15.0, connect=5.0),
            limits=httpx.Limits(max_connections=100, max_keepalive_connections=40),
            transport=transport,
        ) as client:
            application.state.client = client
            yield

    app = FastAPI(title="Tomato AI Gateway", version="0.2.0", lifespan=lifespan)

    @app.exception_handler(RequestValidationError)
    async def validation_handler(request, exc):
        # Do not echo potentially sensitive submitted content.
        return error(400, "Invalid request structure", "invalid_request_error")

    @app.get("/healthz")
    async def healthz():
        return {"status": "ok", "service": "gateway"}

    @app.get("/api/eval/providers")
    async def eval_providers():
        if not hooks:
            raise HTTPException(404)
        return {"providers": [p.name for p in provider_list]}

    @app.post("/api/eval/team")
    async def eval_team(options: TeamOptions | None = None):
        if not hooks:
            raise HTTPException(404)
        return {"api_key": teams.create(options or TeamOptions())}

    async def authenticate(credentials: HTTPAuthorizationCredentials | None = Depends(bearer)):
        team = teams.find(credentials.credentials) if credentials else None
        if team is None:
            raise HTTPException(401, "Invalid or missing API key")
        return team

    @app.post("/v1/chat/completions")
    async def chat(body: ChatRequest, request: Request,
                   team: Team = Depends(authenticate),
                   chaos: str | None = Header(default=None, alias="X-Tomato-Chaos")):
        if not team.take_request():
            return error(429, "Team key request limit exceeded", "rate_limit_exceeded")
        payload = body.model_dump(exclude_none=True)
        ordered = route(provider_list, body.model, team.options.policy)
        skipped = False

        for provider in ordered:
            circuit = circuits[provider.name]
            if hooks and chaos == f"fail-provider={provider.name}":
                skipped = True
                continue
            if not circuit.allow():
                skipped = True
                continue
            headers, outgoing = provider.request(payload)

            # One retry on transient failures, then try the next provider.
            for attempt in range(2):
                upstream = None
                handed_off = False
                try:
                    client = request.app.state.client
                    if body.stream:
                        upstream = await client.send(
                            client.build_request("POST", provider.url, headers=headers, json=outgoing),
                            stream=True,
                        )
                    else:
                        upstream = await client.post(provider.url, headers=headers, json=outgoing)

                    status = upstream.status_code
                    if status == 429 or status >= 500 or status in (401, 403, 404):
                        raise UpstreamFailure(status)
                    if not 200 <= status < 300:
                        circuit.release()
                        return error(400, "Provider rejected the request", "invalid_request_error")

                    response_headers = {
                        "X-Tomato-Provider": provider.name,
                        "X-Tomato-Fallback": str(skipped).lower(),
                    }
                    if not body.stream:
                        try:
                            result = upstream.json()
                        except ValueError:
                            raise UpstreamFailure() from None
                        if not isinstance(result, dict) or "choices" not in result:
                            raise UpstreamFailure()
                        circuit.success()
                        return JSONResponse(result, headers=response_headers)

                    if "text/event-stream" not in upstream.headers.get("content-type", "").lower():
                        raise UpstreamFailure()
                    lines = upstream.aiter_lines()
                    # Fail over before sending a first chunk to the client.
                    async with asyncio.timeout(15):
                        first = await next_event(lines)
                    if first == "[DONE]":
                        raise UpstreamFailure()

                    async def events(response=upstream, iterator=lines, initial=first, breaker=circuit):
                        try:
                            current = initial
                            while True:
                                yield f"data: {current}\n\n"
                                if current == "[DONE]":
                                    breaker.success()
                                    break
                                current = await next_event(iterator)
                        except (httpx.HTTPError, TimeoutError, UpstreamFailure, StopAsyncIteration):
                            breaker.failure()
                            yield 'data: {"error":{"message":"Upstream stream interrupted","type":"upstream_error"}}\n\n'
                        finally:
                            breaker.release()
                            await response.aclose()

                    handed_off = True
                    return StreamingResponse(events(), media_type="text/event-stream",
                                             headers={**response_headers, "Cache-Control": "no-cache"})

                except (httpx.HTTPError, TimeoutError, UpstreamFailure, StopAsyncIteration):
                    # Never expose upstream headers, request bodies or credentials.
                    if attempt == 0:
                        await asyncio.sleep(0.15)
                    else:
                        circuit.failure()
                except asyncio.CancelledError:
                    circuit.release()
                    raise
                finally:
                    if upstream is not None and not handed_off:
                        await upstream.aclose()
            skipped = True

        return error(503, "No available LLM provider", "provider_unavailable")

    return app


app = create_app()
