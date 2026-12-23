"""Manual live smoke test. Keep keys and prompts out of the output."""
import json
import sys
import httpx

URL = "http://127.0.0.1:8000"
BODY = {"model": "auto", "messages": [{"role": "user", "content": "Reply with the single word READY."}],
        "max_tokens": 256}


def main():
    failures = 0
    with httpx.Client(base_url=URL, timeout=75, trust_env=False) as client:
        available = client.get("/api/eval/providers")
        if available.status_code != 200:
            print("Enable TOMATO_ENABLE_EVAL_HOOKS=true in .env and restart the server.")
            return 1
        providers = available.json()["providers"]
        print("Configured providers:", ", ".join(providers))
        if not {"groq", "gemini"}.issubset(providers):
            print("FAIL: Both real providers must be configured.")
            return 1

        team = client.post("/api/eval/team", json={})
        if team.status_code != 200:
            print("FAIL: Team creation HTTP", team.status_code)
            return 1
        headers = {"Authorization": "Bearer " + team.json()["api_key"]}

        for name in ("groq", "gemini"):
            r = client.post("/v1/chat/completions", headers=headers, json={**BODY, "model": name})
            actual = r.headers.get("X-Tomato-Provider")
            passed = r.status_code == 200 and actual == name
            print(f"{name.upper()} normal: {'PASS' if passed else 'FAIL'} (HTTP {r.status_code}, served by {actual})")
            failures += not passed

        r = client.post("/v1/chat/completions", headers={**headers, "X-Tomato-Chaos": "fail-provider=groq"},
                        json=BODY)
        passed = r.status_code == 200 and r.headers.get("X-Tomato-Provider") == "gemini"
        print(f"CHAOS fail-provider=groq: {'PASS' if passed else 'FAIL'} (HTTP {r.status_code})")
        failures += not passed

        with client.stream("POST", "/v1/chat/completions", headers=headers,
                           json={**BODY, "model": "groq", "stream": True}) as response:
            done, chunks = False, 0
            if response.status_code == 200:
                for line in response.iter_lines():
                    if line.startswith("data:"):
                        data = line[5:].strip()
                        if data == "[DONE]":
                            done = True
                            break
                        if "error" in json.loads(data):
                            break
                        chunks += 1
            passed = response.status_code == 200 and done and chunks > 0
            print(f"STREAM: {'PASS' if passed else 'FAIL'} ({chunks} chunks, completed={done})")
            failures += not passed
    return int(bool(failures))


if __name__ == "__main__":
    try:
        sys.exit(main())
    except httpx.HTTPError as exc:
        print("Live test connection failed:", type(exc).__name__)
        sys.exit(1)
