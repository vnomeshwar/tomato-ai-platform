"""Manual smoke checks against running gateway; never print credentials or PII."""
import json
import httpx

URL = "http://127.0.0.1:8000"
with httpx.Client(base_url=URL, timeout=75, trust_env=False) as client:
    def team(**options):
        result = client.post("/api/eval/team",json=options)
        result.raise_for_status()
        return {"Authorization":"Bearer "+result.json()["api_key"]}

    def ask(headers, text, **options):
        return client.post("/v1/chat/completions",headers=headers,json={
            "model":"groq","messages":[{"role":"user","content":text}],"max_tokens":512,**options})

    headers = team()
    prompt = "What is the capital of France?"
    first = ask(headers,prompt)
    second = ask(headers,prompt)
    print("CACHE FIRST:",first.status_code,first.headers.get("X-Tomato-Cache"))
    print("CACHE EXACT:", "PASS" if second.headers.get("X-Tomato-Cache-Match")=="exact" else "FAIL")
    paraphrase = ask(headers,"Tell me the capital of France.")
    print("CACHE SEMANTIC:", "PASS" if paraphrase.headers.get("X-Tomato-Cache-Match")=="semantic" else "MISS (embedding service or threshold)")
    isolated = ask(team(),prompt)
    print("TEAM ISOLATION:", "PASS" if isolated.headers.get("X-Tomato-Cache")=="MISS" else "FAIL")
    metrics = client.get("/api/team/usage",headers=headers).json().get("cache",{})
    print("Cache metrics:",json.dumps(metrics))

    # Synthetic example values, not customer records.
    pii = ask(headers,"Rewrite this sentence: contact test@example.com or 9876543210.")
    print("PII REDACTION:", "PASS" if pii.headers.get("X-Tomato-PII-Redactions")=="2" else "FAIL")
    blocked = ask(team(blocked_topics=["politics"]),"Explain politics.")
    print("BLOCKED TOPIC:", "PASS" if blocked.status_code==403 else "FAIL", "(HTTP",blocked.status_code,")")
    schema = {"type":"json_schema","json_schema":{"name":"answer","schema":{"type":"object",
        "properties":{"answer":{"type":"string"}},"required":["answer"],"additionalProperties":False}}}
    structured = ask(headers,"Return the capital of France as the answer.",response_format=schema)
    print("JSON SCHEMA:", "PASS" if structured.status_code==200 else "FAIL", "(HTTP",structured.status_code,")")
