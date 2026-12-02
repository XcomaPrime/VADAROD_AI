import json
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from app.agent.memory import DB_DIR


DB_PATH = Path(DB_DIR) / "payments.db"


class PaymentConflict(Exception):
    pass


@contextmanager
def transaction():
    with closing(sqlite3.connect(DB_PATH)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN IMMEDIATE")
        yield db


def initialize():
    with closing(sqlite3.connect(DB_PATH)) as db, db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS payment_previews (
                id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL,
                source_id INTEGER NOT NULL,
                attributes TEXT NOT NULL,
                state TEXT NOT NULL
            );
            CREATE UNIQUE INDEX IF NOT EXISTS one_pending_payment_per_session
                ON payment_previews(session_id) WHERE state = 'pending';
            CREATE TABLE IF NOT EXISTS mock_payment_documents (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                preview_id TEXT NOT NULL UNIQUE,
                status INTEGER NOT NULL DEFAULT 0,
                attributes TEXT NOT NULL DEFAULT '{}'
            );
            CREATE TABLE IF NOT EXISTS payment_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                event TEXT NOT NULL,
                preview_id TEXT NOT NULL,
                document_id INTEGER
            );
        """)


def log_event(db, event: str, preview_id: str, document_id: int | None = None):
    db.execute(
        "INSERT INTO payment_events (timestamp, event, preview_id, document_id) VALUES (?, ?, ?, ?)",
        (datetime.now(timezone.utc).isoformat(), event, preview_id, document_id),
    )


def pending_preview(session_id: str):
    with closing(sqlite3.connect(DB_PATH)) as db:
        db.row_factory = sqlite3.Row
        return db.execute(
            "SELECT * FROM payment_previews WHERE session_id = ? AND state = 'pending'", (session_id,)
        ).fetchone()


def recorded_events(preview_id: str):
    with closing(sqlite3.connect(DB_PATH)) as db:
        return [row[0] for row in db.execute(
            "SELECT event FROM payment_events WHERE preview_id = ? ORDER BY id", (preview_id,)
        )]


def supersede_pending(session_id: str):
    with transaction() as db:
        db.execute("UPDATE payment_previews SET state = 'superseded' WHERE session_id = ? AND state = 'pending'",
                   (session_id,))


def save_preview(session_id: str, source_id: int, attributes: dict, replaces: str | None = None):
    preview_id = str(uuid4())
    with transaction() as db:
        unresolved = db.execute("""
            SELECT 1 FROM payment_previews p
            LEFT JOIN mock_payment_documents d ON d.preview_id = p.id
            WHERE p.session_id = ? AND p.state = 'approved' AND COALESCE(d.status, 0) <> 17020
        """, (session_id,)).fetchone()
        if unresolved:
            raise PaymentConflict("Сначала повторите отправку уже подтверждённого превью.")
        query = "UPDATE payment_previews SET state = 'superseded' WHERE session_id = ? AND state = 'pending'"
        if replaces is None:
            db.execute(query, (session_id,))
        elif db.execute(query + " AND id = ?", (session_id, replaces)).rowcount != 1:
            raise PaymentConflict("Черновик изменился. Откройте его актуальное превью.")
        db.execute("INSERT INTO payment_previews VALUES (?, ?, ?, ?, 'pending')",
                   (preview_id, session_id, source_id, json.dumps(attributes, ensure_ascii=False)))
        log_event(db, "payment.previewed", preview_id)
    return preview_id


def decide(session_id: str, preview_id: str, accept: bool):
    with transaction() as db:
        preview = db.execute("SELECT * FROM payment_previews WHERE id = ? AND session_id = ?",
                             (preview_id, session_id)).fetchone()
        state = "approved" if accept else "declined"
        if preview is not None and preview["state"] == "approved" and not accept:
            return preview
        if preview is None or preview["state"] not in ("pending", state):
            raise PaymentConflict("Это превью больше недоступно для такого действия.")
        if preview["state"] == "pending":
            db.execute("UPDATE payment_previews SET state = ? WHERE id = ?", (state, preview_id))
            log_event(db, f"payment.{state}", preview_id)
        return preview


def mock_document(db, preview_id: str, document_id: int | None = None):
    document = db.execute("SELECT * FROM mock_payment_documents WHERE preview_id = ?", (preview_id,)).fetchone()
    if document_id is not None and (document is None or document["id"] != document_id):
        raise PaymentConflict("The document does not belong to this preview")
    return document


def approved_attributes(db, preview_id: str):
    row = db.execute("SELECT attributes FROM payment_previews WHERE id = ? AND state = 'approved'",
                     (preview_id,)).fetchone()
    if row is None:
        raise PaymentConflict("The preview must be approved before writing a payment")
    return json.loads(row["attributes"])
