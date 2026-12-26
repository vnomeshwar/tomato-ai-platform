"""OpenAI-compatible gateway: provider adapters, auth and streaming failover."""
import asyncio
import json
import os
import time
from contextlib import asynccontextmanager
from typing import Any

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, Depends, Header, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field

from .accounting import estimate, get_usage, price_for, MICRO
from .tracing import TraceEmitter, TraceMiddleware
from control_plane.registry import Registry
from trace_worker.store import TraceStore
from .cache import SemanticCache, Embed, make_query, gemini_embedding, replay
from .guardrails import blocked, redact, schema_validator, schema_instruction, valid_result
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
               eval_enabled: bool | None = None, database: str | None = None, embedder: Embed | None = None) -> FastAPI:
    load_dotenv()
    provider_list = configured_providers() if providers is None else providers
    hooks = (os.getenv("TOMATO_ENABLE_EVAL_HOOKS", "false").lower() == "true"
             if eval_enabled is None else eval_enabled)
    db = database or (":memory:" if transport is not None else os.getenv("TOMATO_DB_PATH", "data/tomato.sqlite3"))
    teams = Teams(db)
    registry = Registry(db)
    trace_store = TraceStore(db)
    emitter = TraceEmitter(trace_store)
    circuits = {p.name: Circuit() for p in provider_list}
    cache = SemanticCache()
    embedding_key = os.getenv("GEMINI_API_KEY", "") if transport is None else ""
    bearer = HTTPBearer(auto_error=False)

    @asynccontextmanager
    async def lifespan(application):
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(15.0, connect=5.0),
            limits=httpx.Limits(max_connections=100, max_keepalive_connections=40),
            transport=transport,
            trust_env=os.getenv("TOMATO_TRUST_PROXY_ENV","false").lower()=="true",
        ) as client:
            application.state.client = client
            await emitter.start()
            try:
                yield
            finally:
                await emitter.stop()

    app = FastAPI(title="Tomato AI Gateway", version="0.5.0", lifespan=lifespan)

    app.add_middleware(TraceMiddleware, emitter=emitter)
    app.state.trace_store = trace_store
    app.state.registry = registry

    def close_resources():
        # Call after the lifespan has stopped, so pending trace writes are drained.
        teams.close()
        registry.close()
        trace_store.close()

    app.state.close_resources = close_resources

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
        key = await asyncio.to_thread(teams.create_eval, options or TeamOptions())
        if key is None:
            return error(429, "Competition team creation limit reached", "rate_limit_exceeded")
        return {"api_key": key}

    async def authenticate(request: Request, credentials: HTTPAuthorizationCredentials | None = Depends(bearer)):
        team = await asyncio.to_thread(teams.find, credentials.credentials) if credentials else None
        if team is None:
            raise HTTPException(401, "Invalid or missing API key")
        if hasattr(request.state, "trace"):
            request.state.trace.update(team_id=team.id, route=team.options.policy)
        return team

    @app.get("/api/team/usage")
    async def team_usage(team: Team = Depends(authenticate)):
        result = await asyncio.to_thread(teams.usage, team)
        return {**result, "cache":cache.metrics(team.id)}

    @app.post("/v1/chat/completions")
    async def chat(body: ChatRequest, request: Request,
                   team: Team = Depends(authenticate),
                   chaos: str | None = Header(default=None, alias="X-Tomato-Chaos")):
        if not await asyncio.to_thread(teams.take_request, team):
            return error(429, "Team key request limit exceeded", "rate_limit_exceeded")
        trace = request.state.trace
        if blocked(body.messages, team.options.blocked_topics):
            return error(403, "Request blocked by team topic policy", "blocked_topic")
        raw = body.model_dump(exclude_none=True)
        prompt = raw.pop("prompt", None)
        if prompt is not None:
            try:
                if not isinstance(prompt,dict) or not isinstance(prompt.get("name"),str) or not isinstance(prompt.get("variables",{}),dict):
                    raise ValueError()
                version, rendered = await asyncio.to_thread(registry.render,prompt["name"],prompt.get("version"),prompt.get("variables",{}))
                raw["messages"] = [{"role":"system","content":rendered},*raw["messages"]]
                trace.update(prompt_name=prompt["name"],prompt_version=version)
            except KeyError:
                return error(404,"Prompt or version not found","prompt_not_found")
            except (ValueError,TypeError):
                return error(400,"Invalid prompt template variables","invalid_prompt")
        if blocked(raw["messages"], team.options.blocked_topics):
            return error(403, "Request blocked by team topic policy", "blocked_topic")
        payload, redactions = redact(raw)
        trace["redactions"] = redactions
        try:
            validator = schema_validator(payload)
        except (ValueError, RecursionError):
            return error(400, "Invalid or unsupported JSON schema", "invalid_request_error")
        if validator is not None:
            if body.tools:
                return error(400, "Schema validation and tool calls cannot be combined", "invalid_request_error")
            payload.pop("response_format", None)
            payload.pop("stream_options", None)
            payload["messages"] = [schema_instruction(validator), *payload["messages"]]
            payload["stream"] = False
        upstream_stream = body.stream and validator is None
        repaired = False
        if body.max_tokens is not None and body.max_completion_tokens is not None:
            return error(400, "Supply only one output token limit", "invalid_request_error")
        if body.max_tokens is None and body.max_completion_tokens is None:
            payload["max_tokens"] = 512
        # Both compatible providers support requesting final stream usage.
        if upstream_stream:
            payload["stream_options"] = {"include_usage": True}
        ordered = route(provider_list, body.model, team.options.policy)
        skipped = False
        budget_denied = False
        query = None
        vector = None
        if team.options.cache_enabled and not redactions and not chaos and validator is None:
            query = make_query(team.id, team.options.policy, payload, [(p.name, p.model) for p in ordered])
        if query is not None:
            embed = embedder
            if embed is None and embedding_key:
                async def embed(text):
                    return await gemini_embedding(request.app.state.client, embedding_key, text)
            cached, vector, kind = await cache.lookup(query, team.options.cache_threshold, embed)
            if cached is not None:
                return JSONResponse(replay(cached), headers={"X-Tomato-Provider":cached.provider,
                    "X-Tomato-Fallback":"false","X-Tomato-Cache":"HIT","X-Tomato-Cache-Match":kind,
                    "X-Tomato-PII-Redactions":"0"})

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

            # One retry on transient failures, then try the next provider.
            for attempt in range(3 if validator is not None else 2):
                prompt_cap, completion_cap = estimate(outgoing)
                reservation = await asyncio.to_thread(teams.reserve, team, prompt_cap + completion_cap, price.cost(prompt_cap, completion_cap))
                if reservation is None:
                    budget_denied = True
                    circuit.release()
                    break
                started_provider = time.perf_counter()
                upstream = None
                handed_off = False
                usage = None
                unknown = False
                try:
                    client = request.app.state.client
                    if upstream_stream:
                        upstream = await client.send(
                            client.build_request("POST", provider.url, headers=headers, json=outgoing),
                            stream=True,
                        )
                    else:
                        upstream = await client.post(provider.url, headers=headers, json=outgoing)

                    status = upstream.status_code
                    trace["provider"] = provider.name
                    if status == 429 or status >= 500 or status in (401, 403, 404):
                        raise UpstreamFailure(status)
                    if not 200 <= status < 300:
                        circuit.release()
                        return error(400, "Provider rejected the request", "invalid_request_error")

                    unknown = True  # An accepted request may have incurred usage.
                    response_headers = {
                        "X-Tomato-Provider": provider.name,
                        "X-Tomato-Fallback": str(skipped).lower(),
                        "X-Tomato-Cache": "MISS" if query else "BYPASS",
                        "X-Tomato-PII-Redactions": str(redactions),
                    }
                    if not upstream_stream:
                        try:
                            result = upstream.json()
                        except ValueError:
                            raise UpstreamFailure() from None
                        if not isinstance(result, dict) or "choices" not in result:
                            raise UpstreamFailure()
                        usage = get_usage(result)
                        circuit.success()
                        if validator is not None:
                            if not await asyncio.to_thread(valid_result, result, validator):
                                if repaired:
                                    return error(422, "Model output failed JSON schema validation after repair", "schema_validation_failed")
                                repaired = True
                                choices = result.get("choices") or [{}]
                                previous = choices[0].get("message", {}).get("content", "")
                                safe_previous, _ = redact(str(previous)[:8192])
                                outgoing["messages"] = [*outgoing["messages"],
                                    {"role":"assistant","content":safe_previous},
                                    {"role":"user","content":"Your previous output did not match the JSON schema. Repair it. Return only valid JSON."}]
                                continue
                            response_headers["X-Tomato-Schema-Repair"] = str(repaired).lower()
                            if body.stream:
                                # Schema mode buffers until validated, then emits OpenAI SSE.
                                async def verified_events():
                                    chunk = {"id":result.get("id"),"object":"chat.completion.chunk","created":result.get("created",0),
                                        "model":result.get("model"),"choices":[{"index":0,"delta":{
                                        "role":"assistant","content":result["choices"][0]["message"]["content"]},"finish_reason":None}]}
                                    yield "data: " + json.dumps(chunk) + "\n\n"
                                    chunk["choices"] = [{"index":0,"delta":{},"finish_reason":"stop"}]
                                    yield "data: " + json.dumps(chunk) + "\n\n"
                                    if result.get("usage"):
                                        chunk["choices"] = []
                                        chunk["usage"] = result["usage"]
                                        yield "data: " + json.dumps(chunk) + "\n\n"
                                    yield "data: [DONE]\n\n"
                                return StreamingResponse(verified_events(),media_type="text/event-stream",headers=response_headers)
                        if query is not None:
                            cache.put(query, vector, result, provider.name, team.options.cache_ttl_seconds)
                        return JSONResponse(result, headers=response_headers)

                    if "text/event-stream" not in upstream.headers.get("content-type", "").lower():
                        raise UpstreamFailure()
                    lines = upstream.aiter_lines()
                    # Fail over before sending a first chunk to the client.
                    async with asyncio.timeout(15):
                        first = await next_event(lines)
                    if first == "[DONE]":
                        raise UpstreamFailure()

                    async def events(response=upstream, iterator=lines, initial=first, breaker=circuit, hold=reservation, tariff=price, provider_start=started_provider):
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
                            trace["status"] = 502
                            yield 'data: {"error":{"message":"Upstream stream interrupted","type":"upstream_error"}}\n\n'
                        finally:
                            breaker.release()
                            trace["provider_ms"] += (time.perf_counter()-provider_start)*1000
                            if stream_usage:
                                trace["prompt_tokens"] += stream_usage[0]
                                trace["completion_tokens"] += stream_usage[1]
                                trace["cost_inr"] += tariff.cost(*stream_usage)/MICRO
                            else:
                                trace["estimated_unknown_inr"] += hold.cost/MICRO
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
                        break
                except asyncio.CancelledError:
                    unknown = True
                    circuit.release()
                    raise
                finally:
                    if not handed_off:
                        trace["provider_ms"] += (time.perf_counter()-started_provider)*1000
                        if usage:
                            trace["prompt_tokens"] += usage[0]
                            trace["completion_tokens"] += usage[1]
                            trace["cost_inr"] += price.cost(*usage)/MICRO
                        elif unknown:
                            trace["estimated_unknown_inr"] += reservation.cost/MICRO
                        await asyncio.shield(asyncio.to_thread(teams.settle, reservation, usage, price.cost(*usage) if usage else 0, unknown and usage is None))
                        if upstream is not None:
                            await upstream.aclose()
            skipped = True

        if budget_denied:
            return error(429, "Team token or INR budget exceeded", "budget_exceeded")
        return error(503, "No available LLM provider", "provider_unavailable")

    return app


app = create_app()
