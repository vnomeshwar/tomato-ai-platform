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
