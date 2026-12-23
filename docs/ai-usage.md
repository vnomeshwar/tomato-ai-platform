# AI-assisted development record

India AI Open permits AI tools and asks participants to explain their use.

- Phase 1: ChatGPT assisted with the architectural plan, original project scaffolding, configuration, documentation, and smoke tests.
- Participant actions still needed: review the service separation and configuration, run tests locally, establish GitHub identity and provider accounts, and verify later features against the brief.
- No external source repository copied. No performance or provider integration results claimed yet.
- Append concrete changes, test results, mistakes and fixes with each phase.

## Phase 2
- ChatGPT helped implement provider configuration, compatible forwarding, an in-memory key store with RPM checks, retry and fallback, circuit-breaker logic, and SSE forwarding. Automated HTTP mocks exercise both provider paths and failure cases.
- In the participant's smoke checks, Groq generated READY. Gemini 3.8 Flash returned 503 and Helium timed out; native model-list returned HTTP 200. The lighter Gemini model's actual generation and gateway-level live checks still require verification.
- A local health-test failure due to the build environment's SOCKS proxy was fixed by giving tests a mock HTTP transport instead of attempting live network access.
- 17 credential-free tests passed during development. Live results must be recorded separately.

## Phase 3
- AI assisted with SQLite transactions, budget reservations, provider-specific price calculations, settlement and test cases.
- The original local foundation and phase 2 passed on the participant's laptop. The participant reported completing live gateway tests; exact four-result output was not captured.
- 26 local credential-free tests passed (including concurrent reservations, restart persistence, token accounting and zero-budget rejection).
- Pricing defaults are from public provider list prices; INR/USD is a configurable reference rate of 90, not a current exchange-rate quote. Validate actual provider billing separately.

## Phase 4
- The participant's Phase 3 live test returned HTTP 429 for a zero-budget team, HTTP 200 for a live request, identical provider and gateway counts of 114 tokens, and list-price cost INR 0.002429.
- AI helped implement conservative cache eligibility, embedding-based similarity, TTL, team isolation, pattern redaction, topic policy, JSON schema validation and one repair attempt.
- 37 credential-free tests passed locally. The embeddings and schemas were tested via mock provider responses; live semantic retrieval is a separate verification step.

## Phase 5
- AI assisted with the versioned prompt registry, authenticated control-plane endpoints, async metadata-only traces, eval worker and dashboard.
- 42 credential-free automated tests passed. The new tests cover version promotion, strict interpolation, admin authentication, job claiming, trace usage/PII isolation, metrics and fallback-aware scoring.
- Live evaluation results and deployment verification must be recorded separately. The smoke dataset is synthetic and has only one case; no claim of comparative model quality is made.

- The participant subsequently ran the Phase 5 live test: all four pinned model/version comparisons returned the expected label, four traces were persisted, estimated spend was INR 0.009515, and version 2 was promoted. Screenshots supplied by the participant show the dashboard and comparisons; accuracy is one example per pair.

## Phase 6
- AI-assisted implementation of an original reference app, team-isolated synthetic order store, deterministic refund rules, bounded LLM tool loop, admin-provisioned demo team and browser interface.
- 52 credential-free tests passed; the new integration test runs the agent through the actual gateway with a mock provider, then confirms four async traces. Tests cover auth, limits, policy, explicit confirmation, concurrent idempotency, wrong-order isolation and incomplete model workflows.
- Live tool invocation and public deployment still require participant verification. No real payments are implemented.
