"""Real local reference-agent test. Makes several LLM requests via the gateway."""
import os
import httpx
from dotenv import load_dotenv

def main():
    load_dotenv()
    key=os.getenv("TOMATO_AGENT_DEMO_KEY")
    if not key:
        raise SystemExit("Run python -m refund_agent.setup_demo first.")
    with httpx.Client(base_url="http://127.0.0.1:8002",timeout=300,trust_env=False) as c:
        r=c.post("/api/refund/resolve",headers={"Authorization":"Bearer "+key},json={
            "order_id":"ORD-1001","customer_message":"Please check my cancelled order refund.","confirm_refund":False})
        print("AGENT HTTP:",r.status_code)
        data=r.json()
        if not r.is_success:
            print("Agent error:",data.get("error","request failed"))
            raise SystemExit(1)
        print("ORDER:",data["order"]["order_id"])
        print("RESULT:",data["status"])
        for tool in data["tools"]:
            print("TOOL:",tool["name"])
        for turn in data["gateway_calls"]:
            print("GATEWAY:",turn["provider"],"trace:",turn["trace_id"],"HTTP",turn["status"])
        assert data["status"]=="confirmation_required", "Use a fresh unrefunded demo order."
        assert {"get_order","check_refund_eligibility"}.issubset({x["name"] for x in data["tools"]})
        assert all(turn["trace_id"] for turn in data["gateway_calls"])
        print("LIVE AGENT: PASS")

if __name__=="__main__":
    main()
