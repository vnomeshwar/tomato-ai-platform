"""Synthetic, team-isolated order database. Refunds are simulations only."""
import sqlite3
import threading
from pathlib import Path
from uuid import uuid4

# All amounts are integer paise. No customer PII is stored.
SAMPLE_ORDERS = [
    ("ORD-1001", "cancelled", 44900, True, "Cancelled before delivery"),
    ("ORD-1002", "delivered", 29900, True, "Verified missing items"),
    ("ORD-1003", "delivered", 59900, False, "Delivered normally; no verified issue"),
    ("ORD-1004", "in_transit", 34900, False, "Order still in transit"),
]

class Orders:
    def __init__(self, path=":memory:"):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.conn = sqlite3.connect(path, isolation_level=None, timeout=5, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript("""
            CREATE TABLE IF NOT EXISTS demo_orders (
                team_id TEXT NOT NULL, order_id TEXT NOT NULL, status TEXT NOT NULL,
                paise INTEGER NOT NULL, eligible INTEGER NOT NULL, reason TEXT NOT NULL,
                refund_id TEXT, PRIMARY KEY(team_id, order_id));
        """)

    def close(self):
        with self.lock:
            self.conn.close()

    def seed(self, team_id):
        with self.lock:
            self.conn.executemany(
                "INSERT OR IGNORE INTO demo_orders(team_id,order_id,status,paise,eligible,reason) VALUES(?,?,?,?,?,?)",
                [(team_id, *row) for row in SAMPLE_ORDERS])

    def get(self, team_id, order_id):
        with self.lock:
            row = self.conn.execute("SELECT order_id,status,paise,eligible,reason,refund_id FROM demo_orders WHERE team_id=? AND order_id=?", (team_id, order_id)).fetchone()
        if row is None:
            return {"found": False, "order_id": order_id}
        return {"found": True, "order_id": row["order_id"], "status": row["status"],
                "amount_inr": row["paise"]/100, "refund_id": row["refund_id"]}

    def eligibility(self, team_id, order_id):
        with self.lock:
            row = self.conn.execute("SELECT * FROM demo_orders WHERE team_id=? AND order_id=?", (team_id, order_id)).fetchone()
        if row is None:
            return {"eligible": False, "reason": "Order not found", "amount_inr": 0}
        return {"eligible": bool(row["eligible"]) and row["refund_id"] is None,
                "reason": "Refund already recorded" if row["refund_id"] else row["reason"],
                "amount_inr": row["paise"]/100 if row["eligible"] and not row["refund_id"] else 0,
                "refund_id": row["refund_id"]}

    def refund(self, team_id, order_id, confirmed):
        """Never trust a model-supplied amount or confirmation. Atomically enforce policy."""
        if not confirmed:
            return {"status": "confirmation_required", "simulated": True}
        with self.lock:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                row = self.conn.execute("SELECT * FROM demo_orders WHERE team_id=? AND order_id=?", (team_id, order_id)).fetchone()
                if row is None or not row["eligible"]:
                    result = {"status":"denied","simulated":True,"reason":"No eligible refund"}
                elif row["refund_id"]:
                    result = {"status":"already_refunded","simulated":True,"refund_id":row["refund_id"],
                              "amount_inr":row["paise"]/100,"order_id":order_id}
                else:
                    refund_id = "SIM-" + uuid4().hex[:12]
                    self.conn.execute("UPDATE demo_orders SET refund_id=? WHERE team_id=? AND order_id=?", (refund_id,team_id,order_id))
                    result = {"status":"simulated_refund","simulated":True,"refund_id":refund_id,
                              "amount_inr":row["paise"]/100,"order_id":order_id}
                self.conn.execute("COMMIT")
                return result
            except BaseException:
                self.conn.execute("ROLLBACK")
                raise
