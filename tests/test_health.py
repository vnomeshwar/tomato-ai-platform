"""Smoke tests for service entry points, independent of providers."""
import unittest
from fastapi.testclient import TestClient
import httpx
from gateway.main import create_app

gateway = create_app([], transport=httpx.MockTransport(lambda r: httpx.Response(503)), eval_enabled=False)
from control_plane.main import app as control_plane


class HealthTests(unittest.TestCase):
    def test_gateway_liveness(self):
        with TestClient(gateway) as client:
            response = client.get("/healthz")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), {"status": "ok", "service": "gateway"})

    def test_control_plane_liveness(self):
        with TestClient(control_plane) as client:
            response = client.get("/healthz")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), {"status": "ok", "service": "control-plane"})

    def test_invalid_completion_does_not_fake_success(self):
        with TestClient(gateway) as client:
            self.assertIn(client.post("/v1/chat/completions", json={}).status_code, (400, 401))
