"""Durable SQLite development ledger with atomic budget reservations."""
import hashlib
import os
import secrets
import sqlite3
import threading
import time
from dataclasses import dataclass
from decimal import Decimal, ROUND_FLOOR
from pathlib import Path
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, Field
from .accounting import MICRO


class TeamOptions(BaseModel):
    rpm: int = Field(default=60, ge=1, le=100000)
    budget_inr: float = Field(default=100.0, ge=0, le=100_000_000, allow_inf_nan=False)
    token_budget: int = Field(default=1_000_000, ge=0, le=100_000_000_000)
    blocked_topics: list[str] = Field(default_factory=list)
    cache_enabled: bool = True
    cache_threshold: float = Field(default=0.90, ge=0.70, le=1.0)
    cache_ttl_seconds: int = Field(default=300, ge=1, le=86400)
    policy: Literal["cheapest", "fastest", "best quality"] = "fastest"


@dataclass(frozen=True)
class Team:
    id: str
    key_hash: str
    options: TeamOptions


@dataclass(frozen=True)
class Reservation:
    id: str
    team_id: str
    tokens: int
    cost: int


class Teams:
    def __init__(self, database: str = ":memory:") -> None:
        if database != ":memory:":
            Path(database).parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        global_cap = os.getenv("TOMATO_GLOBAL_BUDGET_INR")
        self.global_cap = int(Decimal(global_cap) * MICRO) if global_cap else None
        self.eval_limit = int(os.getenv("TOMATO_EVAL_TEAM_LIMIT","0"))
        self.conn = sqlite3.connect(database, timeout=5, check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA busy_timeout=5000")
        self.conn.executescript("""
            CREATE TABLE IF NOT EXISTS teams (
                id TEXT PRIMARY KEY, key_hash TEXT UNIQUE NOT NULL, options TEXT NOT NULL,
                prompt_tokens INTEGER NOT NULL DEFAULT 0,
                completion_tokens INTEGER NOT NULL DEFAULT 0,
                spend INTEGER NOT NULL DEFAULT 0,
                unknown_tokens INTEGER NOT NULL DEFAULT 0,
                unknown_spend INTEGER NOT NULL DEFAULT 0,
                reserved_tokens INTEGER NOT NULL DEFAULT 0,
                reserved_spend INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS eval_created (id INTEGER PRIMARY KEY CHECK(id=1), count INTEGER NOT NULL);
            INSERT OR IGNORE INTO eval_created VALUES(1,0);
            CREATE TABLE IF NOT EXISTS requests (key_hash TEXT NOT NULL, at REAL NOT NULL);
            CREATE INDEX IF NOT EXISTS requests_key_at ON requests(key_hash, at);
            CREATE TABLE IF NOT EXISTS reservations (
                id TEXT PRIMARY KEY, team_id TEXT NOT NULL, tokens INTEGER NOT NULL, cost INTEGER NOT NULL
            );
        """)

    def close(self):
        with self.lock:
            self.conn.close()

    @staticmethod
    def digest(key: str) -> str:
        return hashlib.sha256(key.encode()).hexdigest()

    def create(self, options: TeamOptions) -> str:
        key = "tomato_" + secrets.token_urlsafe(32)
        with self.lock:
            self.conn.execute("INSERT INTO teams(id,key_hash,options) VALUES(?,?,?)",
                              (str(uuid4()), self.digest(key), options.model_dump_json()))
        return key

    def create_eval(self, options: TeamOptions) -> str | None:
        # Atomic lifetime cap for publicly exposed competition team-creation hook.
        with self.lock:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                count=self.conn.execute("SELECT count FROM eval_created WHERE id=1").fetchone()[0]
                if self.eval_limit and count >= self.eval_limit:
                    self.conn.execute("COMMIT")
                    return None
                key=self.create(options)
                self.conn.execute("UPDATE eval_created SET count=count+1 WHERE id=1")
                self.conn.execute("COMMIT")
                return key
            except BaseException:
                self.conn.execute("ROLLBACK")
                raise

    def find(self, key: str) -> Team | None:
        with self.lock:
            row = self.conn.execute("SELECT id,key_hash,options FROM teams WHERE key_hash=?",
                                    (self.digest(key),)).fetchone()
        return None if row is None else Team(row["id"], row["key_hash"], TeamOptions.model_validate_json(row["options"]))

    def take_request(self, team: Team) -> bool:
        # Use epoch time so limits survive process restarts.
        now = time.time()
        with self.lock:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                self.conn.execute("DELETE FROM requests WHERE key_hash=? AND at<=?", (team.key_hash, now - 60))
                count = self.conn.execute("SELECT COUNT(*) FROM requests WHERE key_hash=?", (team.key_hash,)).fetchone()[0]
                if count >= team.options.rpm:
                    self.conn.execute("COMMIT")
                    return False
                self.conn.execute("INSERT INTO requests VALUES(?,?)", (team.key_hash, now))
                self.conn.execute("COMMIT")
                return True
            except BaseException:
                self.conn.execute("ROLLBACK")
                raise

    def reserve(self, team: Team, tokens: int, cost: int) -> Reservation | None:
        if tokens < 0 or cost < 0:
            raise ValueError("negative reservation")
        limit = int((Decimal(str(team.options.budget_inr)) * MICRO).to_integral_value(rounding=ROUND_FLOOR))
        with self.lock:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                row = self.conn.execute("SELECT * FROM teams WHERE id=?", (team.id,)).fetchone()
                used = row["prompt_tokens"] + row["completion_tokens"] + row["unknown_tokens"] + row["reserved_tokens"]
                spent = row["spend"] + row["unknown_spend"] + row["reserved_spend"]
                global_denied = False
                if self.global_cap is not None:
                    global_spend = self.conn.execute("SELECT COALESCE(SUM(spend+unknown_spend+reserved_spend),0) FROM teams").fetchone()[0]
                    global_denied = global_spend + cost > self.global_cap or self.global_cap <= 0
                if global_denied or used + tokens > team.options.token_budget or spent + cost > limit or limit == 0:
                    self.conn.execute("COMMIT")
                    return None
                reservation = Reservation(str(uuid4()), team.id, tokens, cost)
                self.conn.execute("INSERT INTO reservations VALUES(?,?,?,?)",
                                  (reservation.id, team.id, tokens, cost))
                self.conn.execute("UPDATE teams SET reserved_tokens=reserved_tokens+?,reserved_spend=reserved_spend+? WHERE id=?",
                                  (tokens, cost, team.id))
                self.conn.execute("COMMIT")
                return reservation
            except BaseException:
                self.conn.execute("ROLLBACK")
                raise

    def settle(self, reservation: Reservation, usage: tuple[int, int] | None = None,
               cost: int = 0, unknown: bool = False) -> None:
        """Reconcile at most once. Unknown usage remains separate from exact usage."""
        with self.lock:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                row = self.conn.execute("SELECT * FROM reservations WHERE id=?", (reservation.id,)).fetchone()
                if row is not None:
                    prompt, completion = usage or (0, 0)
                    self.conn.execute("""UPDATE teams SET
                        reserved_tokens=reserved_tokens-?, reserved_spend=reserved_spend-?,
                        prompt_tokens=prompt_tokens+?, completion_tokens=completion_tokens+?, spend=spend+?,
                        unknown_tokens=unknown_tokens+?, unknown_spend=unknown_spend+? WHERE id=?""",
                        (row["tokens"], row["cost"], prompt, completion, cost,
                         row["tokens"] if unknown else 0, row["cost"] if unknown else 0, row["team_id"]))
                    self.conn.execute("DELETE FROM reservations WHERE id=?", (reservation.id,))
                self.conn.execute("COMMIT")
            except BaseException:
                self.conn.execute("ROLLBACK")
                raise

    def usage(self, team: Team) -> dict:
        with self.lock:
            row = self.conn.execute("SELECT * FROM teams WHERE id=?", (team.id,)).fetchone()
        return {
            "team_id": team.id, "budget_inr": team.options.budget_inr, "token_budget": team.options.token_budget,
            "prompt_tokens": row["prompt_tokens"], "completion_tokens": row["completion_tokens"],
            "total_tokens": row["prompt_tokens"] + row["completion_tokens"],
            "spend_inr": row["spend"] / MICRO, "estimated_unknown_tokens": row["unknown_tokens"],
            "estimated_unknown_spend_inr": row["unknown_spend"] / MICRO,
            "reserved_tokens": row["reserved_tokens"], "reserved_inr": row["reserved_spend"] / MICRO,
        }

    def list(self) -> list[dict]:
        with self.lock:
            rows = self.conn.execute("SELECT id,options,prompt_tokens,completion_tokens,spend FROM teams ORDER BY id").fetchall()
        return [{"team_id":r["id"],"policy":TeamOptions.model_validate_json(r["options"]).policy,
                 "rpm":TeamOptions.model_validate_json(r["options"]).rpm,
                 "budget_inr":TeamOptions.model_validate_json(r["options"]).budget_inr,
                 "token_budget":TeamOptions.model_validate_json(r["options"]).token_budget,
                 "tokens":r["prompt_tokens"]+r["completion_tokens"],"spend_inr":r["spend"]/MICRO}
                for r in rows]
