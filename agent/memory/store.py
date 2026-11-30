"""SQLite Agent state. Legacy memory_store remains readable under its old scope."""
from contextlib import contextmanager
from dataclasses import dataclass
import json
import os
import sqlite3
import time
from uuid import uuid4

from agent.rag.embeddings import Embedder
from agent.rag.vector_index import flat_index
from agent.tools.db_tools import DB_PATH


@dataclass
class StoreError(RuntimeError):
    category: str


class MemoryStore:
    def __init__(self, db_path=DB_PATH):
        self.db_path = db_path
        with self.connection() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS memory_store (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, content TEXT,
                    embedding BLOB, kind TEXT DEFAULT 'chat', created_at DATETIME DEFAULT CURRENT_TIMESTAMP
                );
                CREATE INDEX IF NOT EXISTS idx_memory_session ON memory_store(session_id);
                CREATE TABLE IF NOT EXISTS agent_facts (
                    scope TEXT NOT NULL, name TEXT NOT NULL, value TEXT NOT NULL,
                    version INTEGER NOT NULL, updated REAL NOT NULL, expires REAL NOT NULL,
                    PRIMARY KEY(scope, name)
                );
                CREATE TABLE IF NOT EXISTS agent_runs (
                    scope TEXT NOT NULL, request_key TEXT NOT NULL, digest TEXT NOT NULL,
                    lease TEXT NOT NULL, expires REAL NOT NULL, result TEXT,
                    PRIMARY KEY(scope, request_key)
                );
                CREATE INDEX IF NOT EXISTS idx_agent_runs_expiry ON agent_runs(expires);
            """)

    @contextmanager
    def connection(self):
        conn = sqlite3.connect(self.db_path, timeout=2)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def claim(self, scope, key, digest, lease_for):
        now = time.time()
        lease = uuid4().hex
        with self.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("DELETE FROM agent_runs WHERE expires <= ?", (now,))
            row = conn.execute("SELECT * FROM agent_runs WHERE scope=? AND request_key=?", (scope, key)).fetchone()
            if row:
                if row["digest"] != digest:
                    raise StoreError("idempotency_conflict")
                if row["result"] is None:
                    raise StoreError("request_in_progress")
                return None, json.loads(row["result"])
            conn.execute("INSERT INTO agent_runs VALUES (?,?,?,?,?,NULL)",
                         (scope, key, digest, lease, now + lease_for))
        return lease, None

    def abandon(self, scope, key, lease):
        with self.connection() as conn:
            conn.execute("DELETE FROM agent_runs WHERE scope=? AND request_key=? AND lease=? AND result IS NULL",
                         (scope, key, lease))

    def complete(self, scope, key, lease, result, entries):
        with self.connection() as conn:
            saved = conn.execute("""UPDATE agent_runs SET result=?, expires=?
                WHERE scope=? AND request_key=? AND lease=? AND expires>? AND result IS NULL""",
                (json.dumps(result, ensure_ascii=False), time.time() + 86400,
                 scope, key, lease, time.time()))
            if saved.rowcount != 1:
                raise StoreError("lease_lost")
            conn.executemany("""INSERT INTO memory_store(session_id,content,kind,created_at)
                VALUES(?,?,?,?)""", [(scope, text, kind, int(time.time())) for text, kind in entries])

    def history(self, scope, limit=50):
        with self.connection() as conn:
            rows = conn.execute("""SELECT id, content, kind, CAST(created_at AS TEXT) created_at
                FROM memory_store WHERE session_id=? ORDER BY id DESC LIMIT ?""", (scope, limit)).fetchall()
        return [dict(row) for row in reversed(rows)]

    def recall(self, scope, query, k=3, *, exclude_recent=0):
        if not scope:
            raise ValueError("Memory recall requires a scope")
        records = self.history(scope, 80)
        if exclude_recent:
            records = records[:-exclude_recent]
        seen = set()
        candidates = []
        cutoff = time.time() - int(os.getenv("AGENT_HISTORY_RECALL_DAYS", "30")) * 86400
        for row in reversed(records):
            text = row["content"] or ""
            if (row["kind"] == "chat" and text.startswith("用户:") and text not in seen
                    and row["created_at"].isdigit() and int(row["created_at"]) >= cutoff):
                candidates.append(row)
                seen.add(text)
        if not candidates:
            return []
        embedder = Embedder.instance()
        vectors = embedder.encode([query, *(row["content"][:1500] for row in candidates)])
        index = flat_index(vectors[1:])
        scores, indices = index.search(vectors[:1], min(k, len(candidates)))
        floor = .25 if embedder.is_fallback else .60
        return [candidates[i] for score, i in zip(scores[0], indices[0]) if score >= floor]

    def facts(self, scope):
        with self.connection() as conn:
            rows = conn.execute("""SELECT name,value,version,updated,expires FROM agent_facts
                WHERE scope=? AND expires>? ORDER BY updated DESC LIMIT 20""", (scope, time.time())).fetchall()
        return [dict(row) for row in rows]

    def set_fact(self, scope, name, value, expected_version, ttl_days):
        now = time.time()
        with self.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM agent_facts WHERE scope=? AND name=?", (scope, name)).fetchone()
            version = row["version"] if row else 0
            if version != expected_version:
                raise StoreError("fact_version_conflict")
            if row and row["value"] == value and row["expires"] > now:
                return version
            expires = now + ttl_days * 86400
            conn.execute("""INSERT INTO agent_facts VALUES (?,?,?,?,?,?)
                ON CONFLICT(scope,name) DO UPDATE SET value=excluded.value, version=excluded.version,
                updated=excluded.updated, expires=excluded.expires""",
                (scope, name, value, version + 1, now, expires))
            return version + 1

    def delete(self, scope, name=None):
        with self.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if name is not None:
                conn.execute("DELETE FROM agent_facts WHERE scope=? AND name=?", (scope, name))
            else:
                conn.execute("DELETE FROM agent_facts WHERE scope=?", (scope,))
                conn.execute("DELETE FROM memory_store WHERE session_id=?", (scope,))
                conn.execute("DELETE FROM agent_runs WHERE scope=?", (scope,))
