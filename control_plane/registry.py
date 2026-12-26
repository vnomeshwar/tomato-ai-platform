"""SQLite prompt registry and durable evaluation job queue."""
import json
import re
import sqlite3
import string
import threading
import time
from pathlib import Path
from uuid import uuid4

NAME = re.compile(r"^[a-zA-Z0-9_-]{1,80}$")


def variables_in(template: str) -> list[str]:
    fields = []
    for _, field, spec, conversion in string.Formatter().parse(template):
        if field is not None:
            if not NAME.fullmatch(field) or spec or conversion:
                raise ValueError("Use simple template variables such as {topic}")
            fields.append(field)
    return sorted(set(fields))


class Registry:
    def __init__(self, path: str = ":memory:"):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.conn = sqlite3.connect(path, timeout=5, isolation_level=None, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA busy_timeout=5000")
        self.conn.executescript("""
        CREATE TABLE IF NOT EXISTS prompt_versions(
          name TEXT, version INTEGER, template TEXT NOT NULL, created_at REAL NOT NULL,
          PRIMARY KEY(name, version));
        CREATE TABLE IF NOT EXISTS prompt_active(name TEXT PRIMARY KEY, version INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS eval_datasets(id TEXT PRIMARY KEY,name TEXT NOT NULL,cases TEXT NOT NULL,created_at REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS eval_jobs(id TEXT PRIMARY KEY,status TEXT NOT NULL,config TEXT NOT NULL,
          result TEXT,created_at REAL NOT NULL,updated_at REAL NOT NULL);
        """)

    def close(self):
        with self.lock:
            self.conn.close()

    def add_version(self, name: str, template: str) -> int:
        if not NAME.fullmatch(name) or not 1 <= len(template) <= 16000:
            raise ValueError("Invalid prompt name or template size")
        variables_in(template)
        with self.lock:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                version = self.conn.execute("SELECT COALESCE(MAX(version),0)+1 FROM prompt_versions WHERE name=?", (name,)).fetchone()[0]
                self.conn.execute("INSERT INTO prompt_versions VALUES(?,?,?,?)",(name,version,template,time.time()))
                self.conn.execute("INSERT OR IGNORE INTO prompt_active VALUES(?,?)",(name,version))
                self.conn.execute("COMMIT")
                return version
            except BaseException:
                self.conn.execute("ROLLBACK")
                raise

    def promote(self, name: str, version: int) -> None:
        with self.lock:
            row = self.conn.execute("SELECT 1 FROM prompt_versions WHERE name=? AND version=?",(name,version)).fetchone()
            if row is None:
                raise KeyError("Prompt version not found")
            self.conn.execute("INSERT INTO prompt_active VALUES(?,?) ON CONFLICT(name) DO UPDATE SET version=excluded.version",(name,version))

    def render(self, name: str, version: int | None, variables: dict[str,str]) -> tuple[int,str]:
        with self.lock:
            if version is None:
                row = self.conn.execute("SELECT version FROM prompt_active WHERE name=?",(name,)).fetchone()
                if row is None:
                    raise KeyError("Prompt not found")
                version = row["version"]
            row = self.conn.execute("SELECT template FROM prompt_versions WHERE name=? AND version=?",(name,version)).fetchone()
        if row is None:
            raise KeyError("Prompt version not found")
        needed = variables_in(row["template"])
        if set(variables) != set(needed) or any(not isinstance(val,str) for val in variables.values()):
            raise ValueError("Template variables do not match")
        result = row["template"].format_map(variables)
        if len(result)>32000:
            raise ValueError("Rendered prompt too large")
        return version,result

    def prompts(self):
        with self.lock:
            rows=self.conn.execute("""SELECT v.*,a.version AS active_version FROM prompt_versions v
                JOIN prompt_active a ON a.name=v.name ORDER BY v.name,v.version""").fetchall()
        return [dict(r) for r in rows]

    def dataset(self,name,cases):
        dataset_id=uuid4().hex
        with self.lock:
            self.conn.execute("INSERT INTO eval_datasets VALUES(?,?,?,?)",(dataset_id,name,json.dumps(cases),time.time()))
        return dataset_id

    def get_dataset(self,dataset_id):
        with self.lock:
            row=self.conn.execute("SELECT * FROM eval_datasets WHERE id=?",(dataset_id,)).fetchone()
        if row is None:
            raise KeyError("Dataset not found")
        return {**dict(row),"cases":json.loads(row["cases"])}

    def datasets(self):
        with self.lock:
            rows=self.conn.execute("SELECT id,name,created_at FROM eval_datasets ORDER BY created_at DESC").fetchall()
        return [dict(r) for r in rows]

    def queue(self,config):
        self.get_dataset(config["dataset_id"])
        # Validate all pinned versions before starting.
        with self.lock:
            for version in config["versions"]:
                if self.conn.execute("SELECT 1 FROM prompt_versions WHERE name=? AND version=?",(config["prompt_name"],version)).fetchone() is None:
                    raise KeyError("Prompt version not found")
            run_id=uuid4().hex
            now=time.time()
            self.conn.execute("INSERT INTO eval_jobs VALUES(?,?,?,?,?,?)",(run_id,"queued",json.dumps(config),None,now,now))
        return run_id

    def claim(self):
        with self.lock:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                row=self.conn.execute("SELECT id,config FROM eval_jobs WHERE status='queued' ORDER BY created_at LIMIT 1").fetchone()
                if row:
                    self.conn.execute("UPDATE eval_jobs SET status='running',updated_at=? WHERE id=?",(time.time(),row["id"]))
                self.conn.execute("COMMIT")
                return None if row is None else (row["id"],json.loads(row["config"]))
            except BaseException:
                self.conn.execute("ROLLBACK")
                raise

    def finish(self,run_id,result,status="completed"):
        with self.lock:
            self.conn.execute("UPDATE eval_jobs SET status=?,result=?,updated_at=? WHERE id=?",(status,json.dumps(result),time.time(),run_id))

    def job(self,run_id):
        with self.lock:
            row=self.conn.execute("SELECT * FROM eval_jobs WHERE id=?",(run_id,)).fetchone()
        if row is None:
            raise KeyError("Run not found")
        return {**dict(row),"config":json.loads(row["config"]),"result":json.loads(row["result"]) if row["result"] else None}

    def jobs(self):
        with self.lock:
            ids=[r[0] for r in self.conn.execute("SELECT id FROM eval_jobs ORDER BY created_at DESC LIMIT 50").fetchall()]
        return [self.job(i) for i in ids]
