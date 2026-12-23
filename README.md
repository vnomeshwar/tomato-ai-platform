# Tomato AI Platform

An original project for the India AI Open 2026 AI Engineer – Scale challenge: a multi-team LLM platform for secure, reliable and cost-aware model access.

**Current milestone: Phase 4 – caching and guardrails.** The gateway includes token/INR reservations, a conservative team-scoped semantic cache, pattern PII redaction, blocked-topic policies and schema validation with repair. Dashboard, traces, evals and reference app remain pending.

## Service layout

| Directory | Responsibility |
| --- | --- |
| gateway | OpenAI-compatible data plane |
| control_plane | Teams, keys, budgets, policies and prompts |
| trace_worker | Planned asynchronous trace consumer |
| eval_runner | Planned background evaluation jobs |
| refund_agent | Planned reference agent |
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

Gateway listens at port 8000; control plane is bound to loopback at port 8001. PostgreSQL and Redis are internal. The current containers do not connect to the data stores yet. Provider credentials are only needed in later phases; never commit them.

## Roadmap

- [x] Phase 1: Service layout, development configuration, liveness checks, CI workflow and architecture decisions
- [x] Phase 2: Provider adapters, chat completions, streaming, tools and development keys (live validation pending)
- [ ] Phase 3: Policies, retries, fallback, circuit breaker, exact chaos hook (baseline implemented; measured routing pending)
- [x] Phase 4: Atomic rate limits and token/INR budgets (single-host SQLite ledger)
- [x] Phase 5: Team-isolated semantic cache (live embedding test pending)
- [x] Phase 6: PII, policy and schema guardrails (mock-tested)
- [ ] Phase 7: Prompt registry and evaluation runs
- [ ] Phase 8: Async traces, metrics and admin dashboard
- [ ] Phase 9: Refund agent and end-to-end tests
- [ ] Phase 10: Load test, deployment and submission evidence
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
