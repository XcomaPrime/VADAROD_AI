import json
import os
import sqlite3
from datetime import datetime, timezone


DB_DIR = os.path.abspath(os.getenv("DATA_DIR", "data"))
DB_PATH = os.path.join(DB_DIR, "memory.db")
os.makedirs(DB_DIR, exist_ok=True)


class AgentMemory:
    def __init__(self, session_id=None):
        self.session_id = str(session_id) if session_id else ""
        self.conn = sqlite3.connect(DB_PATH if session_id else ":memory:", check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript("""
            CREATE TABLE IF NOT EXISTS session_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                timestamp TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS session_history_latest ON session_history(session_id, id);
            CREATE TABLE IF NOT EXISTS session_memory (
                session_id TEXT NOT NULL,
                slot TEXT NOT NULL,
                value TEXT NOT NULL,
                PRIMARY KEY (session_id, slot)
            );
        """)

    def add(self, role, content):
        if not content or str(content).strip().lower() in ("undefined", "none"):
            return
        content = str(content).strip()
        last = self.get_last_message()
        if last == {"role": role, "content": content}:
            return
        with self.conn:
            self.conn.execute(
                "INSERT INTO session_history (session_id, role, content, timestamp) VALUES (?, ?, ?, ?)",
                (self.session_id, role, content, datetime.now(timezone.utc).isoformat()),
            )
            self.trim_history()

    def get_last_message(self):
        rows = self.get_context(limit=1)
        return rows[0] if rows else None

    def get_context(self, limit=10):
        rows = self.conn.execute(
            "SELECT role, content FROM session_history WHERE session_id = ? ORDER BY id DESC LIMIT ?",
            (self.session_id, limit),
        ).fetchall()
        return [dict(row) for row in reversed(rows)]

    def trim_history(self, limit=10):
        self.conn.execute("""
            DELETE FROM session_history WHERE session_id = ? AND id NOT IN (
                SELECT id FROM session_history WHERE session_id = ? ORDER BY id DESC LIMIT ?
            )
        """, (self.session_id, self.session_id, limit))

    def write(self, slot, value):
        with self.conn:
            self.conn.execute("""
                INSERT INTO session_memory VALUES (?, ?, ?)
                ON CONFLICT(session_id, slot) DO UPDATE SET value = excluded.value
            """, (self.session_id, slot, json.dumps(value, ensure_ascii=False)))

    def read(self, slot):
        row = self.conn.execute("SELECT value FROM session_memory WHERE session_id = ? AND slot = ?",
                                (self.session_id, slot)).fetchone()
        return json.loads(row[0]) if row else None

    def save_json_state(self, json_data):
        self.write("json_state", json_data)

    def get_last_json(self):
        return self.read("json_state")

    def save_payment_data(self, data):
        self.write("payment_data", data)

    def get_payment_data(self):
        return self.read("payment_data")

    def clear(self):
        with self.conn:
            self.conn.execute("DELETE FROM session_history WHERE session_id = ?", (self.session_id,))
            self.conn.execute("DELETE FROM session_memory WHERE session_id = ?", (self.session_id,))

    def close(self):
        self.conn.close()
