"""Manual local smoke check of real provider usage and a rejected zero-budget call."""
import httpx

BODY = {"model":"groq", "messages":[{"role":"user","content":"Say READY."}], "max_tokens":256}
with httpx.Client(base_url="http://127.0.0.1:8000", timeout=60, trust_env=False) as client:
    def team(**options):
        response = client.post("/api/eval/team", json=options)
        response.raise_for_status()
        return {"Authorization": "Bearer " + response.json()["api_key"]}

    denied = client.post("/v1/chat/completions", json=BODY, headers=team(budget_inr=0))
    print("ZERO BUDGET:", "PASS" if denied.status_code == 429 else "FAIL", "(HTTP", denied.status_code, ")")
    headers = team(budget_inr=5)
    response = client.post("/v1/chat/completions", json=BODY, headers=headers)
    print("LIVE COMPLETION:", response.status_code)
    if response.status_code == 200:
        usage = client.get("/api/team/usage", headers=headers).json()
        provider_usage = response.json().get("usage") or {}
        print("Provider tokens:", provider_usage.get("total_tokens"))
        print("Gateway tokens:", usage["total_tokens"])
        print("Estimated list-price INR:", usage["spend_inr"])
        print("Token accounting:", "PASS" if usage["total_tokens"] == provider_usage.get("total_tokens") else "FAIL")
