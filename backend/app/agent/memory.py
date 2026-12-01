# backend/app/agent/memory.py
import sqlite3
import os
import json
from datetime import datetime
from typing import List, Dict, Optional

DB_DIR = os.path.abspath(os.getenv("DATA_DIR", "data"))
DB_PATH = os.path.join(DB_DIR, "memory.db")
os.makedirs(DB_DIR, exist_ok=True)

class AgentMemory:
    def __init__(self):
        self.conn = sqlite3.connect(DB_PATH, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.create_tables()

    def create_tables(self):
        self.conn.execute("""
        CREATE TABLE IF NOT EXISTS chat_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            role TEXT,
            content TEXT,
            timestamp DATETIME
        )
        """)
        self.conn.execute("""
        CREATE TABLE IF NOT EXISTS agent_state (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            json_state TEXT,
            updated_at DATETIME
        )
        """)
        # Отдельная таблица для накопленных данных платежа
        self.conn.execute("""
        CREATE TABLE IF NOT EXISTS payment_data (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            data TEXT,
            updated_at DATETIME
        )
        """)
        self.conn.commit()

    def add(self, role: str, content: str):
        if not content or str(content).strip().lower() in ("undefined", "none"):
            return
        content = str(content).strip()
        # basic dedupe last
        last = self.get_last_message()
        if last and last["role"] == role and last["content"] == content:
            return
        self.conn.execute(
            "INSERT INTO chat_history (role, content, timestamp) VALUES (?, ?, ?)",
            (role, content, datetime.utcnow())
        )
        self.conn.commit()
        self.trim_history(limit=200)

    def get_last_message(self) -> Optional[Dict]:
        cursor = self.conn.execute("SELECT role, content FROM chat_history ORDER BY id DESC LIMIT 1")
        row = cursor.fetchone()
        if row:
            return {"role": row["role"], "content": row["content"]}
        return None

    def get_context(self, limit: int = 10) -> List[Dict[str, str]]:
        cursor = self.conn.execute(
            "SELECT role, content FROM chat_history ORDER BY id DESC LIMIT ?",
            (limit,)
        )
        rows = cursor.fetchall()
        return [{"role": r["role"], "content": r["content"]} for r in reversed(rows)]

    def trim_history(self, limit: int = 200):
        self.conn.execute("""
        DELETE FROM chat_history
        WHERE id NOT IN (
            SELECT id FROM chat_history ORDER BY id DESC LIMIT ?
        )
        """, (limit,))
        self.conn.commit()

    # JSON state methods
    def save_json_state(self, json_data: dict):
        self.conn.execute("""
            INSERT INTO agent_state (id, json_state, updated_at)
            VALUES (1, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                json_state = excluded.json_state,
                updated_at = excluded.updated_at
        """, (json.dumps(json_data, ensure_ascii=False), datetime.utcnow()))
        self.conn.commit()

    def get_last_json(self) -> dict | None:
        cursor = self.conn.execute("SELECT json_state FROM agent_state WHERE id = 1")
        row = cursor.fetchone()
        if row and row["json_state"]:
            try:
                return json.loads(row["json_state"])
            except:
                return None
        return None

    def update_json_field(self, field_name: str, value):
        current = self.get_last_json()
        if not current:
            return False
        params = current.get("parameters", {})
        if field_name in params:
            params[field_name] = value
            current["parameters"] = params
            self.save_json_state(current)
            return True
        return False

    # Методы для накопленных данных платежа
    def save_payment_data(self, data: dict):
        """Сохраняет накопленные данные платежа (не перезаписывается clarification)"""
        self.conn.execute("""
            INSERT INTO payment_data (id, data, updated_at)
            VALUES (1, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                data = excluded.data,
                updated_at = excluded.updated_at
        """, (json.dumps(data, ensure_ascii=False), datetime.utcnow()))
        self.conn.commit()

    def get_payment_data(self) -> dict | None:
        """Получает накопленные данные платежа"""
        cursor = self.conn.execute("SELECT data FROM payment_data WHERE id = 1")
        row = cursor.fetchone()
        if row and row["data"]:
            try:
                return json.loads(row["data"])
            except:
                return None
        return None

    def update_payment_field(self, field_name: str, value):
        """Обновляет одно поле в накопленных данных"""
        current = self.get_payment_data()
        if not current:
            current = {
                "intent": None,
                "action": None,
                "entity": None,
                "parameters": {
                    "account": None,
                    "amount": None,
                    "currency": None,
                    "recipient": None,
                    "period": None,
                    "extra": None
                }
            }
        
        if field_name in ["intent", "action", "entity"]:
            current[field_name] = value
        else:
            params = current.get("parameters", {})
            params[field_name] = value
            current["parameters"] = params
        
        self.save_payment_data(current)
        return True

    def clear_payment_data(self):
        """Очищает накопленные данные платежа"""
        self.conn.execute("DELETE FROM payment_data")
        self.conn.commit()

    def clear_history(self):
        self.conn.execute("DELETE FROM chat_history")
        self.conn.commit()

    def clear_json_state(self):
        self.conn.execute("DELETE FROM agent_state")
        self.conn.commit()

    def clear(self):
        """Очищает всю память: историю, JSON-стейт и данные платежа"""
        self.clear_history()
        self.clear_json_state()
        self.clear_payment_data()

    def close(self):
        self.conn.close()
