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

from .accounting import estimate, get_usage, price_for
from .providers import Circuit, Provider, configured_providers, route
from .teams import Team, TeamOptions, Teams


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="allow")
    model: str = "auto"
    messages: list[dict[str, Any]] = Field(min_length=1)
    stream: bool = False
    tools: list[dict[str, Any]] | None = None
    max_tokens: int | None = Field(default=None, ge=1, le=65536)
    max_completion_tokens: int | None = Field(default=None, ge=1, le=65536)
    n: int = Field(default=1, ge=1, le=1)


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
               eval_enabled: bool | None = None, database: str | None = None) -> FastAPI:
    load_dotenv()
    provider_list = configured_providers() if providers is None else providers
    hooks = (os.getenv("TOMATO_ENABLE_EVAL_HOOKS", "false").lower() == "true"
             if eval_enabled is None else eval_enabled)
    teams = Teams(database or (":memory:" if transport is not None else os.getenv("TOMATO_DB_PATH", "data/tomato.sqlite3")))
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

    app = FastAPI(title="Tomato AI Gateway", version="0.3.0", lifespan=lifespan)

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
        return {"api_key": await asyncio.to_thread(teams.create, options or TeamOptions())}

    async def authenticate(credentials: HTTPAuthorizationCredentials | None = Depends(bearer)):
        team = await asyncio.to_thread(teams.find, credentials.credentials) if credentials else None
        if team is None:
            raise HTTPException(401, "Invalid or missing API key")
        return team

    @app.get("/api/team/usage")
    async def team_usage(team: Team = Depends(authenticate)):
        return await asyncio.to_thread(teams.usage, team)

    @app.post("/v1/chat/completions")
    async def chat(body: ChatRequest, request: Request,
                   team: Team = Depends(authenticate),
                   chaos: str | None = Header(default=None, alias="X-Tomato-Chaos")):
        if not await asyncio.to_thread(teams.take_request, team):
            return error(429, "Team key request limit exceeded", "rate_limit_exceeded")
        payload = body.model_dump(exclude_none=True)
        if body.max_tokens is not None and body.max_completion_tokens is not None:
            return error(400, "Supply only one output token limit", "invalid_request_error")
        if body.max_tokens is None and body.max_completion_tokens is None:
            payload["max_tokens"] = 512
        # Both compatible providers support requesting final stream usage.
        if body.stream:
            payload["stream_options"] = {"include_usage": True}
        ordered = route(provider_list, body.model, team.options.policy)
        skipped = False
        budget_denied = False

        for provider in ordered:
            circuit = circuits[provider.name]
            if hooks and chaos == f"fail-provider={provider.name}":
                skipped = True
                continue
            if not circuit.allow():
                skipped = True
                continue
            headers, outgoing = provider.request(payload)
            price = price_for(provider.name)
            prompt_cap, completion_cap = estimate(outgoing)

            # One retry on transient failures, then try the next provider.
            for attempt in range(2):
                reservation = await asyncio.to_thread(teams.reserve, team, prompt_cap + completion_cap, price.cost(prompt_cap, completion_cap))
                if reservation is None:
                    budget_denied = True
                    circuit.release()
                    break
                upstream = None
                handed_off = False
                usage = None
                unknown = False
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

                    unknown = True  # An accepted request may have incurred usage.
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
                        usage = get_usage(result)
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

                    async def events(response=upstream, iterator=lines, initial=first, breaker=circuit, hold=reservation, tariff=price):
                        stream_usage = None
                        try:
                            current = initial
                            while True:
                                if current != "[DONE]":
                                    stream_usage = get_usage(json.loads(current)) or stream_usage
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
                            await asyncio.shield(asyncio.to_thread(teams.settle, hold, stream_usage, tariff.cost(*stream_usage) if stream_usage else 0, stream_usage is None))
                            await response.aclose()

                    handed_off = True
                    return StreamingResponse(events(), media_type="text/event-stream",
                                             headers={**response_headers, "Cache-Control": "no-cache"})

                except (httpx.HTTPError, TimeoutError, UpstreamFailure, StopAsyncIteration) as exc:
                    if isinstance(exc, (httpx.ReadTimeout, httpx.ReadError, TimeoutError)):
                        unknown = True
                    # Never expose upstream headers, request bodies or credentials.
                    if attempt == 0:
                        await asyncio.sleep(0.15)
                    else:
                        circuit.failure()
                except asyncio.CancelledError:
                    unknown = True
                    circuit.release()
                    raise
                finally:
                    if not handed_off:
                        await asyncio.shield(asyncio.to_thread(teams.settle, reservation, usage, price.cost(*usage) if usage else 0, unknown and usage is None))
                        if upstream is not None:
                            await upstream.aclose()
            skipped = True

        if budget_denied:
            return error(429, "Team token or INR budget exceeded", "budget_exceeded")
        return error(503, "No available LLM provider", "provider_unavailable")

    return app


app = create_app()
