"""Smoke test a publicly deployed service. Makes several real model requests; do not print keys."""
import argparse
import json
import httpx

def main(url):
    with httpx.Client(base_url=url.rstrip("/"),timeout=120,trust_env=False) as client:
        assert client.get("/healthz").json()["status"]=="ok"
        providers=client.get("/api/eval/providers")
        providers.raise_for_status()
        names=providers.json()["providers"]
        print("PROVIDERS:",names,flush=True)
        assert {"groq","gemini"}.issubset(names)
        team=client.post("/api/eval/team",json={"budget_inr":5,"rpm":60,"cache_enabled":False})
        team.raise_for_status()
        headers={"Authorization":"Bearer "+team.json()["api_key"]}
        body={"model":"auto","messages":[{"role":"user","content":"Respond with the word READY."}],"max_tokens":256}
        for failing,expected in [("groq","gemini"),("gemini","groq")]:
            r=client.post("/v1/chat/completions",headers={**headers,"X-Tomato-Chaos":"fail-provider="+failing},json=body)
            actual=r.headers.get("x-tomato-provider")
            print("CHAOS:",failing,"HTTP",r.status_code,"actual",actual,flush=True)
            assert r.status_code==200 and actual==expected
        with client.stream("POST","/v1/chat/completions",headers=headers,json={**body,"stream":True}) as r:
            done=False
            for line in r.iter_lines():
                if line=="data: [DONE]":done=True;break
                if line.startswith("data: "):assert "error" not in json.loads(line[6:])
            print("SSE:",r.status_code,done,flush=True)
            assert r.status_code==200 and done
        assert client.get("/admin/").status_code==200
        assert client.get("/agent/").status_code==200
        agent=client.post("/agent/api/refund/resolve",headers=headers,json={"order_id":"ORD-1001","confirm_refund":False})
        print("AGENT:",agent.status_code,agent.json().get("status"),flush=True)
        assert agent.status_code==200 and agent.json()["status"]=="confirmation_required"
        print("PUBLIC SMOKE: PASS")

if __name__=="__main__":
    parser=argparse.ArgumentParser();parser.add_argument("url")
    main(parser.parse_args().url)
