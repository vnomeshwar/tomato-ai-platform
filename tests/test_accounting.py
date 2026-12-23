import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path

from gateway.accounting import Price, get_usage
from gateway.teams import Teams, TeamOptions


class LedgerTests(unittest.TestCase):
    def test_cost_calculation(self):
        price = Price(Decimal("0.17"), Decimal("0.36"), Decimal("90"))
        self.assertEqual(price.cost(1000, 1000), 47700)

    def test_concurrent_reservations_and_idempotent_settlement(self):
        store = Teams()
        self.addCleanup(store.close)
        key = store.create(TeamOptions(token_budget=100, budget_inr=1))
        team = store.find(key)
        with ThreadPoolExecutor(max_workers=10) as pool:
            attempts = list(pool.map(lambda _: store.reserve(team, 30, 100), range(10)))
        accepted = [hold for hold in attempts if hold is not None]
        self.assertEqual(len(accepted), 3)
        for hold in accepted:
            store.settle(hold, (2, 3), 50)
            store.settle(hold, (2, 3), 50)
        usage = store.usage(team)
        self.assertEqual(usage["total_tokens"], 15)
        self.assertEqual(usage["reserved_tokens"], 0)

    def test_restart_persistence(self):
        with tempfile.TemporaryDirectory() as folder:
            db = str(Path(folder) / "ledger.sqlite3")
            first = Teams(db)
            key = first.create(TeamOptions(token_budget=1000))
            team = first.find(key)
            hold = first.reserve(team, 100, 1000)
            first.settle(hold, (10, 20), 900)
            first.close()
            second = Teams(db)
            try:
                self.assertEqual(second.usage(second.find(key))["total_tokens"], 30)
                self.assertEqual(second.usage(second.find(key))["spend_inr"], 0.0009)
            finally:
                second.close()

    def test_groq_usage_shape(self):
        self.assertEqual(get_usage({"x_groq":{"usage":{"prompt_tokens":7,"completion_tokens":5}}}), (7,5))
        self.assertIsNone(get_usage({"usage":{"prompt_tokens":3}}))
