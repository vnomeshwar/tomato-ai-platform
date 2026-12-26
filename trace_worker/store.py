"""Durable SQLite trace inbox and trace store; metadata only."""
import json
import math
import sqlite3
import threading
from pathlib import Path
from collections import defaultdict


def percentile(values, p):
    if not values:
        return 0.0
    values=sorted(values)
    return values[max(0,math.ceil(len(values)*p)-1)]


class TraceStore:
    def __init__(self,path=":memory:"):
        if path!=":memory:":
            Path(path).parent.mkdir(parents=True,exist_ok=True)
        self.lock=threading.RLock()
        self.conn=sqlite3.connect(path,timeout=5,check_same_thread=False,isolation_level=None)
        self.conn.row_factory=sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA busy_timeout=5000")
        self.conn.executescript("""
          CREATE TABLE IF NOT EXISTS trace_inbox(id TEXT PRIMARY KEY,body TEXT NOT NULL);
          CREATE TABLE IF NOT EXISTS traces(id TEXT PRIMARY KEY,created_at REAL NOT NULL,team_id TEXT,body TEXT NOT NULL);
          CREATE INDEX IF NOT EXISTS trace_time ON traces(created_at DESC);
        """)

    def close(self):
        with self.lock:
            self.conn.close()

    def enqueue(self,events):
        with self.lock:
            self.conn.executemany("INSERT OR IGNORE INTO trace_inbox VALUES(?,?)",[(e["id"],json.dumps(e)) for e in events])

    def drain(self,limit=100):
        with self.lock:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                rows=self.conn.execute("SELECT * FROM trace_inbox LIMIT ?",(limit,)).fetchall()
                for row in rows:
                    event=json.loads(row["body"])
                    self.conn.execute("INSERT OR IGNORE INTO traces VALUES(?,?,?,?)",
                                      (event["id"],event["created_at"],event.get("team_id"),row["body"]))
                    self.conn.execute("DELETE FROM trace_inbox WHERE id=?",(row["id"],))
                self.conn.execute("COMMIT")
                return len(rows)
            except BaseException:
                self.conn.execute("ROLLBACK")
                raise

    def list(self,limit=100,team_id=None):
        with self.lock:
            if team_id:
                rows=self.conn.execute("SELECT body FROM traces WHERE team_id=? ORDER BY created_at DESC LIMIT ?",(team_id,limit)).fetchall()
            else:
                rows=self.conn.execute("SELECT body FROM traces ORDER BY created_at DESC LIMIT ?",(limit,)).fetchall()
        return [json.loads(r["body"]) for r in rows]

    def metrics(self,limit=10000):
        records=self.list(limit)
        latency=[r["latency_ms"] for r in records]
        grouped=defaultdict(lambda:{"requests":0,"spend_inr":0.0,"tokens":0,"errors":0})
        for r in records:
            group=grouped[r.get("team_id") or "unauthenticated"]
            group["requests"]+=1
            group["spend_inr"]+=r["cost_inr"]
            group["tokens"]+=r["prompt_tokens"]+r["completion_tokens"]
            group["errors"]+=int(r["status"]>=400)
        n=len(records)
        return {"requests":n,"p50_ms":percentile(latency,.5),"p95_ms":percentile(latency,.95),
                "error_rate":sum(r["status"]>=400 for r in records)/n if n else 0,
                "spend_inr":sum(r["cost_inr"] for r in records),
                "cache_hit_rate":sum(r["cache"]=="HIT" for r in records)/n if n else 0,
                "by_team":[{"team_id":k,**v} for k,v in grouped.items()]}
