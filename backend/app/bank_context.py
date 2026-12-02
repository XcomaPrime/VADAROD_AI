import json
import logging
import sqlite3
from contextlib import closing
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timezone
from time import monotonic
from uuid import UUID, uuid4

from pydantic import TypeAdapter

from app.payment_store import DB_PATH, transaction


logger = logging.getLogger("uvicorn.error")
NO_RESULT = "В этой сессии пока нет банковского результата. Сначала выполните поиск, повтор или прогноз."


@dataclass(frozen=True)
class Turn:
    session_id: str
    client_id: int
    scenario_id: str
    request_id: str
    started_at: float


current_turn: ContextVar[Turn | None] = ContextVar("bank_turn", default=None)


def initialize():
    with closing(sqlite3.connect(DB_PATH)) as db, db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS bank_sessions (
                session_id TEXT PRIMARY KEY,
                client_id INTEGER NOT NULL,
                scenario_id TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS bank_context (
                session_id TEXT NOT NULL,
                slot TEXT NOT NULL,
                value TEXT NOT NULL,
                PRIMARY KEY (session_id, slot),
                FOREIGN KEY (session_id) REFERENCES bank_sessions(session_id)
            );
            CREATE TABLE IF NOT EXISTS bank_audit (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                scenario_id TEXT NOT NULL,
                session_id TEXT NOT NULL,
                payload TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS bank_audit_scenario ON bank_audit(scenario_id, id);
            CREATE INDEX IF NOT EXISTS bank_audit_session ON bank_audit(session_id, id);
        """)


def start_turn(session_id, *, scenario_id=None, independent=False):
    from app.bank_directory import CLIENT_ID

    current_turn.set(None)
    if session_id is None:
        return True
    session_id = str(session_id)
    with transaction() as db:
        row = db.execute("SELECT * FROM bank_sessions WHERE session_id = ?", (session_id,)).fetchone()
        if row and row["client_id"] != CLIENT_ID:
            return False
        active_id = scenario_id or (row["scenario_id"] if row and not independent else str(uuid4()))
        db.execute("""
            INSERT INTO bank_sessions VALUES (?, ?, ?)
            ON CONFLICT(session_id) DO UPDATE SET scenario_id = excluded.scenario_id
        """, (session_id, CLIENT_ID, active_id))
    current_turn.set(Turn(session_id, CLIENT_ID, active_id, str(uuid4()), monotonic()))
    return True


def read_state(session_id, slot):
    from app.bank_directory import CLIENT_ID

    if session_id is None:
        return None
    with closing(sqlite3.connect(DB_PATH)) as db:
        row = db.execute("""
            SELECT c.value FROM bank_context c JOIN bank_sessions s USING(session_id)
            WHERE c.session_id = ? AND c.slot = ? AND s.client_id = ?
        """, (str(session_id), slot, CLIENT_ID)).fetchone()
    return row[0] if row else None


def write_state(session_id, slot, value):
    turn = current_turn.get()
    if turn is None or turn.session_id != str(session_id):
        return
    with transaction() as db:
        if value is None:
            db.execute("DELETE FROM bank_context WHERE session_id = ? AND slot = ?", (turn.session_id, slot))
        else:
            db.execute("""
                INSERT INTO bank_context VALUES (?, ?, ?)
                ON CONFLICT(session_id, slot) DO UPDATE SET value = excluded.value
            """, (turn.session_id, slot, value))


class SessionValues:
    def __init__(self, slot, value_type):
        self.slot = slot
        self.adapter = TypeAdapter(value_type)

    def get(self, session_id, default=None):
        data = read_state(session_id, self.slot)
        return self.adapter.validate_json(data) if data is not None else default

    def __setitem__(self, session_id, value):
        write_state(session_id, self.slot, self.adapter.dump_json(value).decode())

    def pop(self, session_id, default=None):
        value = self.get(session_id, default)
        write_state(session_id, self.slot, None)
        return value


AUDIT_FIELDS = {
    "requestId", "endpoint", "toolName", "status", "resultCount", "documentId",
    "draftVersion", "confirmationDecision", "errorCode", "durationMs", "intent",
    "source", "clientId", "initialBalance", "finalBalance", "minimumBalance", "shortfallDate", "maximumShortfall",
}


def audit(event, **fields):
    turn = current_turn.get()
    if turn is None:
        return
    unexpected = set(fields) - AUDIT_FIELDS
    if unexpected:
        raise ValueError(f"Unrecognized audit fields: {unexpected}")
    timestamp = datetime.now(timezone.utc).isoformat()
    entry = {
        "timestamp": timestamp, "scenarioId": turn.scenario_id, "requestId": turn.request_id,
        "sessionId": turn.session_id, "event": event, "clientId": turn.client_id,
        "durationMs": round((monotonic() - turn.started_at) * 1000), **fields,
    }
    payload = json.dumps(entry, ensure_ascii=False)
    with transaction() as db:
        db.execute("INSERT INTO bank_audit(timestamp, scenario_id, session_id, payload) VALUES (?, ?, ?, ?)",
                   (timestamp, turn.scenario_id, turn.session_id, payload))
    logger.info(payload)


explanations = SessionValues("latest_explanation", str)
explanation_topics = SessionValues("explanation_topics", dict[str, str])


def remember_reason(session_id: UUID | None, reason: str, *, topic=None, amount_source=None):
    if session_id is not None:
        explanations[session_id] = reason
        if topic:
            topics = explanation_topics.get(session_id, {})
            topics[topic] = reason
            if amount_source:
                topics["amount"] = topics[f"{topic}_amount"] = amount_source
            explanation_topics[session_id] = topics


def explain(session_id: UUID | None, subject="latest"):
    if subject == "latest":
        return explanations.get(session_id, NO_RESULT)
    topics = explanation_topics.get(session_id, {})
    return topics.get(subject, "В этой сессии пока нет подходящего результата. Уточните, о каком платеже или расчёте спрашиваете.")


def selected_recipient_source(document_id):
    turn = current_turn.get()
    if turn is None:
        return None
    with closing(sqlite3.connect(DB_PATH)) as db:
        row = db.execute("""
            SELECT json_extract(payload, '$.source') FROM bank_audit
            WHERE session_id = ? AND scenario_id = ?
            AND json_extract(payload, '$.event') = 'payment.recipient.selected'
            AND json_extract(payload, '$.documentId') = ?
            ORDER BY id DESC LIMIT 1
        """, (turn.session_id, turn.scenario_id, document_id)).fetchone()
    return row[0] if row else None
