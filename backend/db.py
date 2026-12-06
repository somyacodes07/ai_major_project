"""SQLite persistence: complaints, audit events, draft versions, outbox."""

import json
import os
import sqlite3
import threading
from datetime import datetime, timezone

DB_PATH = os.getenv("DB_PATH", os.path.join(os.path.dirname(__file__), "..", "data", "complaints.db"))
_lock = threading.Lock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS complaints (
  id TEXT PRIMARY KEY,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  customer_name TEXT, customer_email TEXT, customer_category TEXT,
  issue_type_input TEXT, incident_date TEXT, urgency_input TEXT,
  channel TEXT, order_id TEXT, text TEXT,
  status TEXT NOT NULL,
  category TEXT, priority TEXT, priority_score INTEGER,
  sla_due TEXT, sla_breached INTEGER DEFAULT 0,
  classification_json TEXT, priority_json TEXT, response_json TEXT, validation_json TEXT,
  stage_meta_json TEXT, engine TEXT, assignee TEXT
);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  complaint_id TEXT, ts TEXT, actor TEXT, type TEXT, message TEXT, data_json TEXT
);
CREATE TABLE IF NOT EXISTS drafts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  complaint_id TEXT, version INTEGER, created_at TEXT, author TEXT,
  subject TEXT, body TEXT, status TEXT
);
CREATE TABLE IF NOT EXISTS outbox (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  complaint_id TEXT, ts TEXT, channel TEXT, recipient TEXT, subject TEXT, body TEXT
);
CREATE TABLE IF NOT EXISTS automation_runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT, rule TEXT, complaint_id TEXT, result TEXT, detail TEXT
);
CREATE TABLE IF NOT EXISTS settings (
  key TEXT PRIMARY KEY, value TEXT
);
"""

# Columns added after the first version: applied to old databases on start-up.
MIGRATIONS = [
    "ALTER TABLE complaints ADD COLUMN source TEXT DEFAULT 'agent'",
    "ALTER TABLE complaints ADD COLUMN waiting_since TEXT",
    "ALTER TABLE complaints ADD COLUMN reminders_sent INTEGER DEFAULT 0",
    "ALTER TABLE complaints ADD COLUMN portal_token TEXT",
    "ALTER TABLE outbox ADD COLUMN kind TEXT DEFAULT 'reply'",
    "ALTER TABLE outbox ADD COLUMN delivery TEXT DEFAULT 'outbox'",
]

JSON_KEY = {"classification_json": "classification", "priority_json": "prioritisation",
            "response_json": "response", "validation_json": "validation", "stage_meta_json": "stage_meta"}
JSON_COLS = ("classification_json", "priority_json", "response_json", "validation_json", "stage_meta_json")


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def conn():
    os.makedirs(os.path.dirname(os.path.abspath(DB_PATH)), exist_ok=True)
    c = sqlite3.connect(DB_PATH, check_same_thread=False)
    c.row_factory = sqlite3.Row
    return c


_conn = None


def db():
    global _conn
    if _conn is None:
        _conn = conn()
        _conn.executescript(SCHEMA)
        for sql in MIGRATIONS:
            try:
                _conn.execute(sql)
            except sqlite3.OperationalError:  # column already there
                pass
        _conn.commit()
    return _conn


def get_setting(key, default=None):
    rows = query("SELECT value FROM settings WHERE key=?", (key,))
    return json.loads(rows[0]["value"]) if rows else default


def set_setting(key, value):
    execute("INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, json.dumps(value)))


def reset_connection(path: str | None = None):
    """Used by tests to point at a fresh database."""
    global _conn, DB_PATH
    if path:
        DB_PATH = path
    _conn = None


def execute(sql, args=()):
    with _lock:
        cur = db().execute(sql, args)
        db().commit()
        return cur


def query(sql, args=()):
    with _lock:
        return [dict(r) for r in db().execute(sql, args).fetchall()]


def row_to_complaint(r: dict) -> dict:
    for k in JSON_COLS:
        r[JSON_KEY[k]] = json.loads(r.pop(k)) if r.get(k) else None
    return r


def next_id() -> str:
    r = query("SELECT MAX(CAST(SUBSTR(id, 5) AS INTEGER)) AS n FROM complaints")[0]["n"]
    return f"CMP-{(r or 1000) + 1}"


def log(cid, actor, type_, message, data=None):
    execute(
        "INSERT INTO events (complaint_id, ts, actor, type, message, data_json) VALUES (?,?,?,?,?,?)",
        (cid, now(), actor, type_, message, json.dumps(data) if data is not None else None),
    )


def update(cid, **fields):
    for k in list(fields):
        if k in JSON_COLS and not isinstance(fields[k], str) and fields[k] is not None:
            fields[k] = json.dumps(fields[k])
    fields["updated_at"] = now()
    sets = ", ".join(f"{k}=?" for k in fields)
    execute(f"UPDATE complaints SET {sets} WHERE id=?", (*fields.values(), cid))


def get(cid):
    rows = query("SELECT * FROM complaints WHERE id=?", (cid,))
    return row_to_complaint(rows[0]) if rows else None
