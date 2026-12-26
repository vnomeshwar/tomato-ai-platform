# Tomato AI Platform

I developed Tomato AI Platform for India AI Open 2026
(AI Engineer – Scale). It provides a unified,
OpenAI-compatible LLM gateway integrating Groq and Gemini,
with intelligent routing, automatic fallback, cost controls,
semantic caching, guardrails, prompt evaluations,
observability and a tool-calling refund-resolution agent.

**Public demo:** https://tomato-ai-platform-74jb.onrender.com

- [Gateway API / Swagger](https://tomato-ai-platform-74jb.onrender.com/docs)
- [Authenticated control plane](https://tomato-ai-platform-74jb.onrender.com/admin/)
- [Refund agent](https://tomato-ai-platform-74jb.onrender.com/agent/)
- [Architecture and data model](ARCHITECTURE.md) · [AI-assisted development log](docs/ai-usage.md) · [Evidence](evidence/README.md)

## Evaluator quick start / test access

No permanent team key is published. The public competition hooks are enabled with the required names, bounded by an optional deployment-wide generation budget and team-creation cap.

1. Open /healthz and /api/eval/providers. The configured provider names are groq and gemini.
2. Open [/docs](https://tomato-ai-platform-74jb.onrender.com/docs), expand POST /api/eval/team, click Try it out and submit `{"rpm":60,"budget_inr":5}`. Copy the returned api_key. This disposable team key is the test login for the gateway and refund agent.
3. Invoke POST /v1/chat/completions with `Authorization: Bearer <api_key>`. Example:

```bash
curl -X POST https://tomato-ai-platform-74jb.onrender.com/v1/chat/completions \
  -H "Authorization: Bearer YOUR_TEAM_KEY" \
  -H "Content-Type: application/json" \
  -d '{"model":"auto","messages":[{"role":"user","content":"Reply READY."}],"stream":false}'
```

Set `"stream":true` for SSE. Add the header `X-Tomato-Chaos: fail-provider=groq` (or gemini) to test request-scoped failure; the other provider can serve the request. Unknown model names route by team policy.

4. Paste the same disposable team key into the [refund agent](https://tomato-ai-platform-74jb.onrender.com/agent/). Select ORD-1001 (cancelled, eligible for INR 449) or ORD-1002 (verified issue, INR 299). Preview eligibility; explicitly confirm to simulate a refund. ORD-1003 is ineligible. A repeat of the same refund preserves its receipt. No real money moves. Trace IDs appear in the agent UI.

The admin dashboard requires a separate private TOMATO_ADMIN_KEY; it is not bundled or published. 
I can demonstrate administrator access during the
project walkthrough or provide access through a
private evaluator channel if requested.
## Feature status

| Requirement | Implementation and verification |
| --- | --- |
| M1 Gateway | OpenAI-compatible chat, SSE, tools, per-team hashed keys; public smoke verified SSE and reference-agent tool flow. |
| M2 Resilience | Baseline cheapest/fastest/quality routing, retry/backoff, circuit breaker, chaos hook; public smoke verified both fallback directions with HTTP 200. |
| M3 Budgets and rate limits | SQLite atomic per-team INR/token reservations, per-key rolling RPM, 429 errors; live zero-budget denial and matching 114 provider/gateway tokens observed. INR is estimated list-price accounting. |
| M4 Semantic cache | Configurable team-isolated embedding similarity and TTL, conservative matching and cache metrics; exact fallback, tested with mock embedding service; live semantic accuracy not comprehensively benchmarked. |
| M5 Guardrails | Pattern redaction for Indian phone/email/Aadhaar/PAN, blocked-topic policy, JSON-schema validation and one repair retry; automated tests. Not exhaustive PII or moderation detection. |
| M6 Prompts and evals | Immutable prompt versions, promotion, variables, datasets and worker. Four successful real pinned model/version comparisons; one example per combination, not broad accuracy evidence. |
| M7 Observability | Nonblocking trace handoff, metadata queue and store, authenticated p50/p95/errors/spend dashboard; traces from live testing visible. |
| M8 Reference agent | Real gateway-only LLM tool calls with team-isolated mock orders, eligibility and idempotent simulated receipt; public preview passed. |
| G1 Admin UI | Team and key creation, budget and policy selection, registry and metrics. No complete team-editing/key-rotation UI. |
| G2 Load test | 50/50 concurrent synthetic HTTP SSE streams and 50/50 traces; p95 overhead target NOT achieved. |
| G3 / bonus | Not implemented. |

## Recorded results

**Dec 23, 2026 live prompt evaluation** (synthetic one-case test each):

| Version | Provider | Exact match | Latency | Estimated INR |
| --- | --- | ---: | ---: | ---: |
| v1 | Groq | 1/1 | 335.92 ms | 0.003229 |
| v1 | Gemini | 1/1 | 857.46 ms | 0.001287 |
| v2 | Groq | 1/1 | 295.63 ms | 0.003631 |
| v2 | Gemini | 1/1 | 6506.66 ms | 0.001368 |

Four real HTTP 200 traces, 391 total tokens, estimated INR 0.009515; v2 promoted without redeploy. No general model-quality claim.

**Dec 26, 2026 Windows synthetic 50-stream benchmark:** 54/54 automated tests passed; 50/50 streams completed; 50/50 traces captured; batch wall time 1.156 s; p50 gateway overhead 215.275 ms; p95 overhead 257.294 ms; end-to-end p95 686.156 ms. The target of p95 overhead under 50 ms was **not achieved**. This uses a delayed synthetic provider over loopback, not production model quotas. The overhead is end-to-end trace duration less measured upstream interval and includes scheduler/ledger contention.

**Dec 26 public smoke:** PASS — configured Groq and Gemini, chaos both ways HTTP 200, SSE complete, agent HTTP 200 confirmation_required.

## Local setup (Python 3.12)

Clone and create your own private keys. See [.env.example](.env.example) for environment settings; copy it to .env locally. Never commit .env, raw keys, or runtime databases.

```powershell
git clone https://github.com/vnomeshwar/tomato-ai-platform
cd tomato-ai-platform
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Copy-Item .env.example .env
```

Set GROQ_API_KEY, GEMINI_API_KEY and a long random TOMATO_ADMIN_KEY in .env. Enable TOMATO_ENABLE_EVAL_HOOKS=true only for explicit evaluation. Model IDs and internal pricing are configurable. Run each service in a separate activated terminal:

| Terminal | Command |
| --- | --- |
| 1 | `python -m uvicorn gateway.main:app --port 8000` |
| 2 | `python -m uvicorn control_plane.main:app --port 8001` |
| 3 | `python -m trace_worker.main` |
| 4 | `python -m eval_runner.main` |
| 5 | `python -m uvicorn refund_agent.main:app --port 8002` |

Alternatively, set TOMATO_COMBINED_WORKER=true when running the eval runner to start both background loops; then omit the separate trace worker. Open http://127.0.0.1:8001 and enter your local admin key. Run `python -m refund_agent.setup_demo` to create a local budgeted demo team; the reference app at http://127.0.0.1:8002 accepts that team key. The local Docker Compose service layout is also supported with a shared SQLite volume; provision .env before `docker compose up --build`.

## Tests

```bash
python -m unittest discover -v
python -m tests.load_streams --concurrency 50
```

These use simulated providers and need no external keys. The sample local live scripts require running services and configured real provider keys:

- `python tests/gateway_live.py` — providers, chaos, SSE.
- `python tests/budget_live.py` — budget and token matching.
- `python tests/cache_guardrails_live.py` — cache, team isolation and guardrails.
- `python tests/registry_live.py` — pinned versions/models, promotion and traces.
- `python tests/agent_live.py` — eligible-order preview on a fresh demo order.
- `python -m tests.deployment_live https://tomato-ai-platform-74jb.onrender.com` — hosted smoke test.

Live scripts consume provider quota. Use free provider plans and monitor quotas; no real payment functionality exists.

## Deployment trade-offs and next steps

The public demo is hosted on Render Free using one instance with mounted web applications and async workers; local Compose has separately runnable services. SQLite WAL is portable but unsuitable as a horizontally shared database. Render Free sleeps after inactivity and local DB/cache state can reset on restart. Public hooks can provision fresh team keys, but continuous availability, persistent state and cap enforcement across restarts cannot be guaranteed on this free runtime. Provider quota/rate limits apply. See [deployment notes](docs/deployment.md) and [architecture](ARCHITECTURE.md).

My next priority is to improve gateway performance and
scalability by introducing PostgreSQL, Redis, a durable
trace queue and a vector index. I also plan to optimize
routing decisions, strengthen multilingual guardrails,
expand evaluation datasets and improve gateway latency
under concurrent workloads.

## AI Usage Disclosure

I used AI as a development assistant throughout this
project for code generation, implementation, debugging,
test development and technical documentation.

I worked through each development phase, executed
automated and live-provider tests, validated the
implementation, collected evidence, maintained version
control and deployed the platform.

A detailed phase-by-phase AI usage log is available
in [docs/ai-usage.md](docs/ai-usage.md).