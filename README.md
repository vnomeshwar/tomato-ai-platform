# Tomato AI Platform

An original project for the India AI Open 2026 AI Engineer – Scale challenge: a multi-team LLM platform for secure, reliable and cost-aware model access.

**Current milestone: Phase 2 – gateway integration.** OpenAI-compatible JSON and SSE routing, tool forwarding, authenticated requests, in-memory RPM limits, retries and circuit breaking are implemented and mock-tested. Real provider validation is required; data persistence, budget accounting, guardrails, cache, dashboard, evals, and reference agent remain pending.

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
- [ ] Phase 4: Atomic rate limits and token/INR budgets
- [ ] Phase 5: Team-isolated semantic cache
- [ ] Phase 6: PII, policy and schema guardrails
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
5. Turn off evaluation hooks when not testing. Keys are in memory and recreated after each restart. Never publish .env.
