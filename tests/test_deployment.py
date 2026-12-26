import os
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch
from fastapi.testclient import TestClient
from gateway.teams import Teams,TeamOptions
from deployment.main import create_app

class DeploymentTests(unittest.TestCase):
    def test_global_budget_and_public_team_cap(self):
        with patch.dict(os.environ,{"TOMATO_GLOBAL_BUDGET_INR":"1","TOMATO_EVAL_TEAM_LIMIT":"2"}):
            teams=Teams()
        a=teams.find(teams.create_eval(TeamOptions()))
        b=teams.find(teams.create_eval(TeamOptions()))
        self.assertIsNone(teams.create_eval(TeamOptions()))
        hold=teams.reserve(a,100,750000)
        self.assertIsNotNone(hold)
        self.assertIsNone(teams.reserve(b,100,500000))
        teams.settle(hold,(2,3),500000)
        self.assertIsNotNone(teams.reserve(b,100,500000))

    def test_hosted_routes_and_auth(self):
        with tempfile.TemporaryDirectory() as f, ExitStack() as stack:
            with patch.dict(os.environ,{"TOMATO_DB_PATH":str(Path(f)/"db.sqlite3"),
                           "TOMATO_ORDERS_DB_PATH":str(Path(f)/"orders.sqlite3"),
                           "TOMATO_ADMIN_KEY":"test-admin","TOMATO_ENABLE_EVAL_HOOKS":"true",
                           "TOMATO_EVAL_TEAM_LIMIT":"1","GROQ_API_KEY":"","GEMINI_API_KEY":""}):
                app=create_app()
                stack.callback(app.state.close_resources)
                with TestClient(app) as client:
                    for path in ["/","/healthz","/admin/","/agent/"]:
                        self.assertEqual(client.get(path).status_code,200,path)
                    self.assertEqual(client.get("/admin/api/admin/metrics").status_code,401)
                    self.assertEqual(client.get("/admin/api/admin/metrics",headers={"Authorization":"Bearer test-admin"}).status_code,200)
                    self.assertEqual(client.post("/agent/api/refund/resolve",json={"order_id":"ORD-1001"}).status_code,401)
                    self.assertEqual(client.post("/api/eval/team").status_code,200)
                    self.assertEqual(client.post("/api/eval/team").status_code,429)
