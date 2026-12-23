"""Provision one small-budget demo team without printing the key."""
import os
import httpx
from dotenv import load_dotenv,set_key

def main():
    load_dotenv()
    admin=os.getenv("TOMATO_ADMIN_KEY")
    if not admin:
        raise SystemExit("Configure the admin key first.")
    key=os.getenv("TOMATO_AGENT_DEMO_KEY")
    with httpx.Client(timeout=10,trust_env=False) as c:
        if key:
            response=c.get("http://127.0.0.1:8000/api/team/usage",headers={"Authorization":"Bearer "+key})
            if response.is_success:
                print("Demo team already configured.")
                return
        response=c.post("http://127.0.0.1:8001/api/admin/teams",headers={"Authorization":"Bearer "+admin},
                       json={"rpm":60,"budget_inr":10,"token_budget":100000,"cache_enabled":False,"policy":"fastest"})
        if not response.is_success:
            raise SystemExit(f"Team creation failed: HTTP {response.status_code}")
        set_key(".env","TOMATO_AGENT_DEMO_KEY",response.json()["api_key"])
        print("Refund demo team created. Key saved privately in .env.")

if __name__=="__main__":
    main()
