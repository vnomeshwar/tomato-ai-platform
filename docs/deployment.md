# Single-host public deployment

The Dockerfile defaults to the combined demo entry point. It runs one gateway ASGI process serving the OpenAI endpoint, mounts the authenticated control plane at /admin/ and the reference agent at /agent/, and starts async trace-draining and evaluation loops. Local Compose keeps independent services. This is a one-instance deployment to share the SQLite WAL database; it is not a distributed production architecture.

## Render web service

1. Push the public repository. Create a Render Web Service connected to the repository, branch main, runtime Docker, repository root as the Docker context. Do not override the Docker start command. Configure the health check path /healthz.
2. Set environment variables in the hosting dashboard (not in Git). Use newly rotated keys. Set GROQ_API_KEY and GEMINI_API_KEY, matching GROQ_MODEL and GEMINI_MODEL if you changed your defaults. Generate a distinct long random TOMATO_ADMIN_KEY. Set TOMATO_ENABLE_EVAL_HOOKS=true for the evaluation period only. Set TOMATO_GLOBAL_BUDGET_INR=50 and TOMATO_EVAL_TEAM_LIMIT=150 as bounded demonstration defaults; monitor provider usage and lower the caps if needed.
3. Prefer an always-on plan and persistent disk at /app/data. The service uses data/tomato.sqlite3 and data/orders.sqlite3 by default. A free instance has an ephemeral filesystem and cold starts; all local database state (including keys, budgets, traces, prompts, refund receipts and lifetime spend/team caps) may reset on restart. It is unsuitable for a guaranteed continuous submission. If you must use free compute, re-provision keys and verify the live deployment before the walkthrough; provider-level spending limits are especially important.
4. Deploy, then open the public HTTPS URL. The root links to /docs, /admin/ and /agent/. Verify /healthz and /api/eval/providers. For testing, create a team using POST /api/eval/team with a small budget; use the returned key as a bearer key. Never publish private keys or admin credentials. If reviewers need dashboard access, share only via the competition's private submission channel.
5. From your terminal run: `python -m tests.deployment_live https://YOUR-SERVICE.onrender.com`. This uses real provider quota; it checks both chaos directions, SSE completion and the hosted agent preview. Save output as evidence only after actual success.

Sources: https://render.com/docs/web-services and https://render.com/docs/free (hosting limitations and ports; check the dashboard for actual plan/charges).

## Security and scope

Evaluation hooks intentionally permit anonymous bounded team creation when explicitly enabled. A lifetime team cap and global estimated generation budget are enforced in the database; these are defense-in-depth, not a complete anti-abuse system. Estimated unknown provider usage consumes reservations; embedding usage is separate. Enforce provider-side spending limits, rotate any leaked credentials, use HTTPS, watch traffic/charges, and disable the evaluation hooks after the event. Do not run multiple instances against separate local SQLite databases. Configure persistent storage to keep the limits effective across restarts.

The provider endpoints and credentials must be supplied by the participant; this repository does not include keys. The refund agent only talks to the gateway and uses synthetic orders. It does not expose a real payment service.
