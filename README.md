# Tomato AI Platform

An original project for the India AI Open 2026 AI Engineer – Scale challenge: a multi-team LLM platform for secure, reliable and cost-aware model access.

**Current milestone: Phase 7 – benchmark and deployment readiness.** The gateway, registry, evaluation runner, trace pipeline, dashboard and synthetic refund reference app are implemented. Live prompt comparison and agent eligibility preview have been observed on the participant laptop. The hosted deployment must still be verified.

## Service layout

| Directory | Responsibility |
| --- | --- |
| gateway | OpenAI-compatible data plane |
| control_plane | Teams, keys, budgets, policies and prompts |
| trace_worker | Asynchronous trace consumer and metrics |
| eval_runner | Background evaluation jobs |
| refund_agent | Refund-resolution agent with synthetic order tools |
| tests | Automated tests |
| docs | Architecture and AI usage record |

## Run the foundation

Python 3.12 recommended.

```bash
python -m venv .venv
# Linux/macOS: source .venv/bin/activate
# Windows PowerShell: .venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python -m unittest discover -v
python -m uvicorn gateway.main:app --port 8000
```

Open http://localhost:8000/healthz or http://localhost:8000/docs.

In a separate terminal, run `python -m uvicorn control_plane.main:app --port 8001`.

## Docker Compose (requires Docker Engine and Compose)

Copy `.env.example` to `.env`, change local secrets as needed, then run:

```bash
docker compose up --build
```

Gateway listens at port 8000; control plane is bound to loopback at port 8001. PostgreSQL and Redis are internal. The application services share a single-host SQLite data volume; Postgres and Redis remain reserved for migration. Configure both provider credentials and a private admin key; never commit them.

## Roadmap

- [x] Phase 1: Service layout, development configuration, liveness checks, CI workflow and architecture decisions
- [x] Phase 2: Provider adapters, chat completions, streaming, tools and development keys (live validation pending)
- [ ] Phase 3: Policies, retries, fallback, circuit breaker, exact chaos hook (baseline implemented; measured routing pending)
- [x] Phase 4: Atomic rate limits and token/INR budgets (single-host SQLite ledger)
- [x] Phase 5: Team-isolated semantic cache (live embedding test pending)
- [x] Phase 6: PII, policy and schema guardrails (mock-tested)
- [x] Prompt registry and evaluation runner (live two-provider smoke comparison completed)
- [x] Async traces, metrics and admin dashboard (mock-tested)
- [x] Refund agent and credential-free end-to-end integration tests (live eligibility preview verified)
- [x] Load benchmark: 50 concurrent streams completed; p95 overhead target not met
- [ ] Public deployment and hosted smoke test
- [ ] Optional: MCP, shadow traffic or A/B routing

Read [architecture decisions](docs/architecture.md) and the [AI-assisted development record](docs/ai-usage.md).

## Phase 2 local live test
1. Copy the example environment file to .env only if it does not already exist. Supply your real Gemini/Groq keys and optionally override the model IDs. Set TOMATO_ENABLE_EVAL_HOOKS=true for local tests.
2. Install requirements, then run `python -m unittest discover -v`.
3. Start the gateway with `python -m uvicorn gateway.main:app --port 8000`.
4. In a second terminal, run `python tests/gateway_live.py`. This makes four small real provider requests and may consume provider quota or incur charges on a paid plan. It prints only provider names and statuses.
5. Turn off evaluation hooks when not testing. Keys and budgets persist in the SQLite ledger. Keep the data directory private. Never publish .env.

## Phase 3 budget smoke test

With the gateway running locally and evaluation hooks enabled, run `python tests/budget_live.py`. It first creates a zero-rupee team and checks for HTTP 429 without calling a provider, then makes one small real request and compares provider and gateway token counts. The authenticated `GET /api/team/usage` endpoint returns exact cumulative tokens, internally estimated INR spend, unknown usage estimates and outstanding reservations.

SQLite is a deliberate single-host development and deployment choice, not a multi-replica production database. Price conversion uses configurable internal list prices. See [architecture decisions](docs/architecture.md) for limitations and data durability.

## Phase 4 live cache and guardrail checks

With evaluation hooks enabled and the local gateway running, run `python tests/cache_guardrails_live.py`. The test checks exact cache, semantic cache, team isolation, PII redaction, topic policy and structured output. The live test makes several small real calls. Models and embedding service access may depend on your quota. Only synthetic example data is used.

Cache behavior is deliberately conservative; exact lookups remain functional if the embedding endpoint times out. See the architecture notes for restrictions and cost-accounting details.

## Phase 5 local registry and observability

Set a random private `TOMATO_ADMIN_KEY` in the existing .env (do not overwrite provider keys). All services must use the same `TOMATO_DB_PATH`. With the gateway on port 8000, start the control plane with `python -m uvicorn control_plane.main:app --port 8001`. Start `python -m trace_worker.main` and `python -m eval_runner.main` as separate processes, or set `TOMATO_COMBINED_WORKER=true` and run the eval runner for both loops locally.

Open http://127.0.0.1:8001 and enter the admin key to view request metrics, team spend, recent traces, prompt registry and evaluation comparisons. The admin key is not saved by the browser dashboard. Use the API docs at /docs to create datasets and queue evaluations. The dashboard supports prompt creation/promotion and team/key creation. The gateway accepts a request extension `"prompt": {"name": "refund", "version": 1, "variables": {"region": "India"}}`; omit version to use the promoted version. Pinned versions remain immutable. The response includes X-Tomato-Trace-Id and X-Tomato-Prompt-Version.

Run `python tests/registry_live.py` in a separate terminal for a small two-version, two-provider live comparison. It makes four real requests, may consume quota or paid credits, and reports failures rather than treating a fallback as a result from the requested model. The synthetic one-case smoke dataset is not evidence of broad model quality. The admin dataset endpoint supports up to 20 cases per run. Each comparison records exact-match accuracy, observed mean latency, settled list-price INR cost and actual-provider success count.

The gateway queues a metadata-only trace without awaiting any trace-store write. An async spooler persists to SQLite and the trace worker drains the durable inbox; metrics cover the latest 10,000 stored records. Trace delivery is best effort if the process crashes before spooling or the memory queue overflows. SQLite and the in-process circuit/cache are single-host constraints. See architecture notes.

### Observed Phase 5 live results (participant laptop, Dec 23, 2026)

| Prompt version | Provider | Exact match (one example) | Measured latency | Estimated INR |
| --- | --- | ---: | ---: | ---: |
| v1 | Groq | 1/1 | 335.92 ms | 0.003229 |
| v1 | Gemini | 1/1 | 857.46 ms | 0.001287 |
| v2 | Groq | 1/1 | 295.63 ms | 0.003631 |
| v2 | Gemini | 1/1 | 6506.66 ms | 0.001368 |

Four requests completed on the intended provider; the dashboard recorded four HTTP 200 traces, 391 total tokens and estimated INR 0.009515. The observed end-to-end trace p50/p95 were 291.3/6501.3 ms (nearest-rank percentiles over four samples), and v2 became the active prompt. These are a small single-case smoke comparison, **not** statistical evidence of model quality, a load benchmark or actual billed cost. Eval teams disable the cache.

## Phase 6 reference app

With gateway, control plane and workers running, provision a bounded-budget demo team:
```bash
python -m refund_agent.setup_demo
python -m uvicorn refund_agent.main:app --port 8002
```

Open http://127.0.0.1:8002 and paste the team API key (not the admin key) from the private .env. The setup script stores it as TOMATO_AGENT_DEMO_KEY without printing it. Alternatively create a team key from the authenticated admin dashboard. Supply that key as Bearer auth for `POST /api/refund/resolve`.

```json
{"order_id":"ORD-1001","customer_message":"Please check my cancelled order refund.","confirm_refund":false,"model":"auto"}
```

The agent authenticates against the gateway then uses its OpenAI-compatible completion endpoint for every model turn, with tools get_order, check_refund_eligibility and issue_refund. Tools only operate on the selected synthetic order and team. Backend policy and explicit confirmation govern the simulation; amount cannot be chosen by the model. ORD-1001 and ORD-1002 are eligible, ORD-1003/1004 are not. A valid simulated receipt has a SIM- prefix. Repeated refunds return the same receipt, never a second payment. The UI distinguishes verified tool output from the model's explanation. All gateway trace IDs are returned in the response and are visible in the control plane.

In another terminal, run `python tests/agent_live.py` for an unconfirmed preview on a fresh demo order. Use the web UI to exercise the confirmation and denied cases. This makes real model calls via the gateway and can consume quota. No real orders, customer identity or payment processor are involved. The agent's synthetic records are isolated by team ID and persist in its SQLite database. This reference app is authenticated by team keys; it is not a production customer identity/authorization system.

## Load benchmark

Run `python -m tests.load_streams --concurrency 50`. This is a credential-free reproducible synthetic SSE benchmark: real HTTP over loopback with five 10 ms delayed provider chunks, a temporary SQLite ledger, an async trace sink and 50 simultaneous streams. It does not call Groq/Gemini or represent provider quotas. Gateway overhead is the request trace lifetime less its measured upstream interval, including pre/post-provider work, thread scheduling and ledger operations. The benchmark uses one process for driver and servers, so it also includes local scheduling contention.

Observed in development on the final code: **50/50 completed streams, 50/50 traces, 1.174 s total batch wall time, p50 overhead 269.689 ms, p95 overhead 427.599 ms, e2e p95 804.291 ms.** A prior run measured p95 overhead 271.583 ms. The requested p95 < 50 ms target is **not achieved**. The measured constraint is the combined synchronous SQLite ledger, CPU/event-loop and local IO contention under the burst, not an externally measured provider delay. A production migration should profile each reservation/settlement and use a shared low-latency atomic budget system plus independently scaled workers, then re-benchmark. Real provider timing and quotas must be measured separately.

## Public demo

See [deployment instructions](docs/deployment.md). Default Docker CMD starts the single-host public demo; separate processes remain available via Compose. Public paths: `/healthz`, `/v1/chat/completions`, `/api/eval/team`, `/api/eval/providers`, `/admin/`, `/agent/`. Settings are injected through environment variables. No secrets are committed. Single-host public demo uses SQLite rather than claiming multi-host resilience.

Windows benchmark: 54/54 tests passed, 50/50 concurrent streams completed, 50/50 traces captured, p95 gateway overhead 257.294 ms, batch time 1.156 seconds. Target under 50 ms not achieved.

## Live Deployment
https://tomato-ai-platform-74jb.onrender.com

Public smoke test: PASS. Both providers, bidirectional chaos fallback, SSE streaming and refund agent verified on December 26, 2026.
