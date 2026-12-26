# Architecture decisions (phase one)

## Service boundaries

- **Gateway (data plane):** Authenticating a completion request, enforcing limits and budgets, redacting PII, cache lookup, selecting providers and forwarding results. No admin UI or eval processing on the hot path.
- **Control plane:** Team membership, hashed API keys, policies, pricing snapshots, prompt versions, datasets and promotion. PostgreSQL is the source of truth. Redis will hold gateway-readable policy snapshots and limits.
- **Trace worker:** Consume Redis Streams asynchronously, persist sanitized trace records and aggregate metrics.
- **Eval runner:** Run pinned prompt versions and model combinations on curated datasets; record actual task accuracy, latency and usage.
- **Refund agent:** Separate service, calls the gateway using the team's API key and mock database tools.

## Planned request lifecycle

1. Authenticate bearer key, resolve team and immutable policy snapshot.
2. Atomically check per-key RPM and reserve estimated cost/token ceiling.
3. Redact PII and check team policy.
4. If eligible, perform team-scoped similarity lookup using a generation-configuration fingerprint.
5. Pick provider from policy and health, respecting model/tool/schema requirements.
6. Call provider with bounded timeouts and backoff. Before the first streamed chunk, fallback if appropriate. After a stream starts, never splice together answers from different providers.
7. Settle reservation using provider-reported usage and record cost using an identifiable price version.
8. Enqueue sanitized trace without waiting for trace persistence. Monitor queue failures and local backpressure.

## Correctness decisions to validate

- Circuit breaker: closed → open after threshold of eligible failures; open → half-open after cooldown; only one probe; close on successful probe.
- Cache is opt-in for safe requests only. Partition by team and compatible request context; exclude tool calls and sensitive/dynamic content. Conservative thresholds and TTL, evaluated against a negative-pair dataset.
- Rate limits are per key; budgets per team. Concurrent requests need atomic reservations and idempotent reconciliation.
- Schema repair must happen before response when enabled; streamed schema responses need buffering or explicit policy because a sent chunk cannot be taken back.
- Provider timeout or disconnect with unknown usage must be marked as unknown/estimated, not reported as exact.
- At 10x traffic benchmark provider quotas, long-lived SSE connections, Redis contention, trace lag and DB writes before selecting bottleneck fixes.

## Exact competition hooks (pending implementation)

- POST /api/eval/team accepts optional rpm, budget_inr, blocked_topics and returns api_key.
- GET /api/eval/providers returns providers list with actual provider names.
- X-Tomato-Chaos: fail-provider=<name> applies only to that request.
- Unknown model names, including auto, route by team policy.
- Test hooks disabled by default; enable with TOMATO_ENABLE_EVAL_HOOKS only for competition tests.

## Phase 2 milestone
The gateway currently implements a shared async HTTP client, per-team bearer keys (SHA-256 hashes), per-key sliding-window RPM, configured Groq and Gemini endpoints, routing baseline, request-scoped chaos, retry/fallback, and SSE forwarding. The breaker and keys are per-process, reset on restart, and are not distributed. The cheapest/fastest policy currently prefers Groq and quality currently prefers Gemini; actual cost/latency/quality-based selection is pending. Token and INR reservations, PII guardrails, persistent control plane, semantic cache, traces, and evals are pending. Do not expose the development gateway publicly with unauthenticated team-creation hooks until deployment safeguards are in place.

## Phase 3: durable accounting
The development ledger now persists hashed team keys, policy, RPM, exact cumulative provider token counts, list-price INR charges, and pending reservations in SQLite (WAL). All ledger operations run via asyncio.to_thread; BEGIN IMMEDIATE transactions ensure competing requests cannot reserve the same balance. Each provider attempt reserves a conservative text-length estimate plus a capped generation allowance, then settles it once, using actual prompt/completion token counts if available. Stream usage is requested and read from final provider chunks, including the Groq usage extension. A missing usage report after an accepted request or network read failure remains in a separate estimated-unknown bucket and consumes budget, not exact usage. Explicit provider rejection statuses are treated as uncharged. Abandoned reservations after a crash fail closed until reconciled. A provider's actual token count can exceed our text proxy; subsequent requests are blocked when usage reaches the cap. Real invoices may differ due to caching, billing tiers, reasoning/tool accounting, and currency movements. Single-host SQLite is selected to simplify Windows testing and deployment; multi-host operation requires a shared transactional DB or Redis-backed reservations and reconciliation. Provider circuit state remains per-process.

Default model price snapshots (USD per million input/output tokens): Groq GPT-OSS 20B 0.17/0.36; Gemini 3.5 Flash-Lite 0.30/2.50. Configurable reference INR conversion: 90. These are internal list-price estimates, not amounts actually billed by the providers, and must be updated together if model IDs change.
Sources: https://console.groq.com/docs/models and https://aistudio.google.com/docs/pricing

## Phase 4: semantic cache and guardrails
Semantic lookup uses Gemini text embedding vectors (256 dimensions) and cosine similarity, with an in-process bounded LRU/TTL cache. Each team can configure a similarity threshold (default 0.90), TTL (default 300s) and enable/disable. A hit additionally requires identical team, policy, model configuration, full system context, generation settings and ordered important-word anchors. Exact matches are tried first and require no embedding call. The vector matcher intentionally sacrifices recall for precision; altered entities, numbers, negation and dynamic/personal questions miss or bypass. Tool calls, multi-turn conversations, schema requests, high-temperature prompts and detected PII are excluded. No cache under chaos. Responses with known PII patterns or incomplete/tool outputs are not inserted. Cache hits use zero provider chat tokens; hit, miss, semantic-hit and embedding-call metrics are reported per team. If embedding API is unavailable within three seconds, the cache falls back to exact-match-only. Embedding API calls may consume provider quota/charges, are reported separately by call count and are not included in chat-token accounting; the provider does not return comparable chat usage. Cache storage and metrics reset when the gateway restarts and are not shared across replicas.

Regex-based Indian phone, email, Aadhaar and PAN redaction runs recursively on request values before any generation or embedding. Topic policy matches normalized user-input terms with word boundaries; it is intentionally deterministic, not a comprehensive semantic moderation system. No prompts or raw provider response bodies are written to logs. For JSON schema requests, the gateway provides a schema instruction and validates with Draft 2020-12; an invalid response gets one repair attempt, both generation attempts settle their own usage. If schema streaming is requested, the full response is buffered and validated before OpenAI SSE is emitted. Schemas with references and schemas over 32 KB are rejected. Output PII filtering for arbitrary streamed text is not implemented; inbound pattern redaction does not guarantee detection of every form of sensitive text.

## Phase 5: control plane, evaluation and traces

Admin requests use a separate bearer secret (unset means no authorized admin access). Team keys remain hashed. The registry stores immutable versions, a mutable active-version pointer, and strict simple named template variables. Rendering uses the shared database before redaction and topic validation; version promotion requires no restart. Cache context incorporates the rendered system prompt. Eval datasets and job configurations persist in SQLite; the worker atomically claims queued jobs, calls the gateway with explicit provider and prompt versions, disables cache, uses a dedicated bounded-budget team, and records per-case trace IDs, status, requested/actual provider, latency and cumulative settled cost delta. Exact-match accuracy counts provider failures and fallback responses as incorrect. The run status is partial if any case was not completed on its intended model. This is deterministic task scoring, not a general LLM judge. A process crash during a running evaluation requires manual resubmission; no lease/recovery mechanism yet.

A pure ASGI middleware creates metadata traces and adds a correlation ID. The hot path ends with request streaming and accounting; the trace emitter performs only a non-blocking enqueue. A bounded in-process queue (2048 events) feeds a background batch spooler, then a separate trace process atomically transfers the SQLite inbox to the trace table. Full queues or spool errors drop events rather than blocking users; a crash before spooling can lose events. No raw prompt, model output, key or PII is recorded in traces. Costs include the provider-reported usage of repair attempts; unknown cost estimates are separate. The dashboard shows the last 10,000 stored traces and lifetime team ledger spend. A shared SQLite WAL volume is a single-host deployment compromise, not a multi-host data plane. At 10x traffic, SQLite write contention and provider quota are likely bottlenecks; measure both before moving to Postgres/Redis Streams and independently scaled trace workers.

## Phase 6: reference agent and deterministic tool boundary

The reference app is a separate FastAPI service on port 8002, with its own SQLite mock order database. It receives a gateway team bearer key, authenticates via the gateway usage endpoint, and calls only the gateway's /v1/chat/completions for inference. No provider client or provider key belongs in the reference app. The agent uses a bounded eight-turn tool loop. Every invocation is constrained to the selected order and a small allowlist. Eligibility is deterministic, seeded data is isolated by authenticated team ID, and an actual simulation requires explicit request-level confirmation. Refund amount is derived from integer paise in the database. An atomic transaction both checks eligibility and records a SIM-prefixed receipt; a repeated call returns an existing receipt. Model text cannot grant eligibility, cross order/team boundaries, or move money. Tool results and per-turn gateway trace IDs make the execution auditable. The result's verified status is authoritative, separate from the LLM's explanation. Some models may fail to follow the tool protocol; bounded retries and explicit errors prevent false success. This reference app intentionally does not implement customer authentication, live fulfilment data or real payments.

## Phase 7: benchmark and hosted topology

The synthetic 50-stream load harness sends real HTTP requests to a loopback server with delayed SSE chunks. The gateway records end-to-end and upstream interval; their difference is an approximation of observed gateway overhead, not a separate distributed trace span. All 50 completed with persisted trace IDs, but p95 overhead missed 50 ms (427.599 ms in the final development run). The burst co-locates the driver and provider stub and includes SQLite IO, thread scheduling and settlement. No claim that provider latency or production 10x throughput has been validated.

The Docker default starts a single hosted gateway with control and agent applications mounted under dedicated paths and background eval/trace loops; local Compose demonstrates independent services. Single-host SQLite requires persistent local storage and one replica, and is the main scale tradeoff. On the public demo optional atomic lifetime caps protect generation budgets and anonymous team creation across teams; caps do not cover all hosting costs or embedding calls, and lose state if storage is ephemeral. Rotate credentials, cap provider spend externally, keep admin protected and disable test hooks outside evaluation.
