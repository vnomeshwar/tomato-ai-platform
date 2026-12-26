# Tomato AI Platform — architecture

This is the implementation as of the competition submission, not a proposed production architecture.

## Components and request flow

```mermaid
flowchart LR
  Teams[Product teams / OpenAI clients] --> GW[Gateway: FastAPI]
  Agent[Refund agent] --> GW
  GW --> Ledger[(SQLite WAL ledger)]
  GW --> Registry[(Prompt registry)]
  GW --> Cache[Team-scoped embedding cache]
  GW --> Groq[Groq]
  GW --> Gemini[Gemini]
  GW -. nonblocking .-> Q[Bounded async trace queue]
  Q --> Spool[Background spooler]
  Spool --> Inbox[(Durable trace inbox)]
  Inbox --> Worker[Trace worker]
  Worker --> Store[(Trace store)]
  Admin[Authenticated control plane] --> Ledger
  Admin --> Registry
  Admin --> Store
  Admin --> Jobs[(Eval datasets and jobs)]
  Jobs --> Eval[Eval runner]
  Eval --> GW
  Agent --> Orders[(Synthetic order database)]
```

Local Docker Compose runs gateway, control plane, workers and agent as separate services sharing a local SQLite volume. On Render Free the demo mounts the control plane at /admin/ and agent at /agent/ in a single gateway ASGI process, with async evaluation and trace-worker loops. Both configurations use the same business logic. The demo is intentionally one instance, not a horizontally scaled production system.

## Data model

| Store / table | Data and invariants |
|---|---|
| teams | Team ID, SHA-256 key hash, policy, RPM, token and INR limits, actual usage, reserved and unknown estimated usage. Keys are never stored in plaintext. |
| requests | Key hash and timestamp for a rolling one-minute limit. |
| reservations | Unique reservation ID, team ID, bounded token/INR reservation. Settle at most once. |
| eval_created | Lifetime count for optionally capped public evaluation team creation. |
| prompt_versions | (name, version) primary key; immutable template text. |
| prompt_active | Active version per name; promotion changes pointer without deployment. |
| eval_datasets | Dataset ID, case inputs, expected labels and variables. |
| eval_jobs | Run ID, pinned versions/models/dataset, status and results. |
| trace_inbox, traces | Unique request trace ID and sanitized metadata. Worker transfer is atomic and deduplicated. |
| cache (memory) | Team and context fingerprint, ordered anchor tokens, optional vector, response, provider, expiration. |
| demo_orders (separate DB) | (team ID, order ID), synthetic status, integer paise, eligibility, fixed reason and simulated receipt. |

## Hot path and important trade-offs

1. Authenticate bearer key and enforce per-key RPM; retrieve team options. Render any registered prompt, then apply blocked-topic policy and recursive PII redaction before provider/embedding access.
2. Try eligible exact/semantic cache. On a miss, order the candidates by requested known model or team routing policy. The baseline cheapest/fastest prefers Groq and quality prefers Gemini; there is no continuously learned router.
3. Reserve conservative estimated tokens/cost atomically before each provider attempt. Retry transient 429, 5xx and timeout failures with short backoff and fallback. Breaker opens after three failed provider attempts/requests as recorded by the breaker, cools down for 30 seconds, permits one half-open probe, closes on success.
4. Stream OpenAI SSE with usage; do not splice providers after output has started. JSON-schema requests are validated before delivery, with one automatic repair. Settle each reservation from provider-reported usage; missing usage is separately estimated. Amounts are configurable list-price INR estimates, not actual invoices.
5. **Hot path ends after response/stream finalization and accounting.** Trace middleware submits metadata to a bounded in-memory queue without waiting for trace writes. A background spooler writes the durable inbox; consumer moves it to the trace store. Queue overflow/crash before spooling may lose traces.

### Cache correctness
Exact matches first. Semantic matching requires same team, policy, model context, system prompt, generation settings, ordered important-word anchors and configured cosine threshold/TTL. Dynamic/sensitive requests, changed names/numbers/negation, tools, streaming, schema mode and detected PII bypass or miss. Embedding failure falls back to exact-only. This is a conservative heuristic, not a proof of answer equivalence; cache/vector state resets on restart.

### Refund agent
User chooses a synthetic order; model calls get_order and check_refund_eligibility, and optionally issue_refund. All model turns use /v1/chat/completions, not provider SDKs. Explicit confirmation, selected order, team isolation, deterministic policy and integer amounts are enforced in Python. The transaction is idempotent; no actual payment occurs. The UI exposes tool results and trace IDs.

### At 10x traffic
SQLite serialized write contention and provider quota/connections are likely bottlenecks. Measured 50 concurrent synthetic loopback SSE streams completed with 50 traces; Windows p95 overhead 257.294 ms, exceeding 50 ms. Next: profile reservations/settlements, migrate control storage to Postgres and shared atomic rate/budget enforcement to Redis, durable trace queue, vector cache and independently scale stateless gateway/worker replicas. Benchmark real network and provider quota separately.

Render Free can sleep and has ephemeral storage; restart can erase SQLite state and reset local usage limits. Keep provider free-tier quotas and credentials protected. For durable production deployment use persistent shared storage and an always-on scalable runtime. There is no guarantee of continuous availability on the free service.

For full incremental design decisions and caveats, see [docs/architecture.md](docs/architecture.md). For reproduction, see [README.md](README.md).
