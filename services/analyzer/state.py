"""SQLite storage and flow-transition persistence for the analyzer."""

from __future__ import annotations

import json
import os
import sqlite3
import time
from pathlib import Path


STATE_PATH = Path(os.getenv("ANALYZER_STATE_PATH", "/data/analyzer.db"))

STATE_MIGRATIONS = {
    "device_id": "ALTER TABLE events ADD COLUMN device_id TEXT NOT NULL DEFAULT ''",
    "analysis_json": "ALTER TABLE events ADD COLUMN analysis_json TEXT NOT NULL DEFAULT ''",
    "llm_job_id": "ALTER TABLE events ADD COLUMN llm_job_id TEXT NOT NULL DEFAULT ''",
    "final_route": "ALTER TABLE events ADD COLUMN final_route TEXT NOT NULL DEFAULT ''",
}


def open_state() -> sqlite3.Connection:
    """Open the writable database and ensure its schema is current."""
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    database = sqlite3.connect(STATE_PATH, timeout=30)
    database.execute("PRAGMA journal_mode=WAL")
    with database:
        database.execute(
            "CREATE TABLE IF NOT EXISTS events ("
            "event_id TEXT PRIMARY KEY, device_id TEXT NOT NULL DEFAULT '', "
            "received_at TEXT NOT NULL, "
            "event_json TEXT NOT NULL, processed INTEGER NOT NULL DEFAULT 0, "
            "analysis_json TEXT NOT NULL DEFAULT '', llm_job_id TEXT NOT NULL DEFAULT '', "
            "final_route TEXT NOT NULL DEFAULT '')"
        )
        database.execute(
            "CREATE TABLE IF NOT EXISTS flow_transitions ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, event_id TEXT NOT NULL, "
            "stage TEXT NOT NULL, occurred_at REAL NOT NULL, "
            "UNIQUE(event_id, stage))"
        )
        database.execute(
            "CREATE TABLE IF NOT EXISTS analyzer_settings ("
            "key TEXT PRIMARY KEY, value TEXT NOT NULL)"
        )
        # Preserve analyzer volumes created before these workflow fields existed.
        columns = {
            row[1] for row in database.execute("PRAGMA table_info(events)").fetchall()
        }
        added_final_route = "final_route" not in columns
        for column, statement in STATE_MIGRATIONS.items():
            if column not in columns:
                database.execute(statement)
        if added_final_route:
            database.execute(
                "UPDATE events SET final_route = 'screened_out' "
                "WHERE event_id IN (SELECT event_id FROM flow_transitions "
                "WHERE stage = 'system_one_screened_out')"
            )
        database.execute(
            "CREATE INDEX IF NOT EXISTS idx_events_pending "
            "ON events (processed, llm_job_id, received_at, event_id)"
        )
        database.execute(
            "CREATE INDEX IF NOT EXISTS idx_events_device_context "
            "ON events (device_id, received_at, event_id)"
        )
        database.execute(
            "CREATE INDEX IF NOT EXISTS idx_events_pending_scoring "
            "ON events (received_at, event_id) "
            "WHERE processed = 0 AND llm_job_id = '' AND analysis_json = ''"
        )
        database.execute(
            "CREATE INDEX IF NOT EXISTS idx_events_system_one_waiting "
            "ON events (received_at, event_id) "
            "WHERE processed = 0 AND llm_job_id = '' AND analysis_json != ''"
        )
        database.execute(
            "CREATE INDEX IF NOT EXISTS idx_events_final_route "
            "ON events (final_route)"
        )
    return database


def read_state() -> sqlite3.Connection:
    """Open the initialized analyzer database without taking schema locks."""
    database = sqlite3.connect(STATE_PATH, timeout=5)
    database.execute("PRAGMA query_only = ON")
    return database


def record_flow_transition(
    database: sqlite3.Connection, event_id: str, stage: str
) -> None:
    """Persist each event's first arrival at a visible pipeline stage."""
    with database:
        cursor = database.execute(
            "INSERT OR IGNORE INTO flow_transitions (event_id, stage, occurred_at) "
            "VALUES (?, ?, ?)",
            (event_id, stage, time.time()),
        )
        if cursor.rowcount and cursor.lastrowid % 500 == 0:
            database.execute(
                "DELETE FROM flow_transitions WHERE id < "
                "(SELECT MAX(id) - 20000 FROM flow_transitions)"
            )


def flow_transitions(after_id: int, limit: int = 500) -> dict:
    """Return a bounded page of pipeline-stage transitions."""
    database = read_state()
    try:
        bounds = database.execute(
            "SELECT COALESCE(MIN(id), 0), COALESCE(MAX(id), 0) FROM flow_transitions"
        ).fetchone()
        rows = database.execute(
            "SELECT id, event_id, stage, occurred_at FROM flow_transitions "
            "WHERE id > ? ORDER BY id LIMIT ?",
            (after_id, limit),
        ).fetchall()
        items = [
            {
                "id": row[0],
                "event_id": row[1],
                "stage": row[2],
                "occurred_at": row[3],
            }
            for row in rows
        ]
        return {
            "items": items,
            "cursor": items[-1]["id"] if items else after_id,
            "oldest_cursor": bounds[0],
            "latest_cursor": bounds[1],
        }
    finally:
        database.close()


def pending_events(
    database: sqlite3.Connection,
    limit: int,
) -> list[tuple[str, str, dict]]:
    """Return events that have not received deterministic scoring yet."""
    rows = database.execute(
        "SELECT event_id, received_at, event_json FROM events "
        "WHERE processed = 0 AND llm_job_id = '' AND analysis_json = '' "
        "ORDER BY received_at, event_id LIMIT ?",
        (max(1, limit),),
    ).fetchall()
    return [
        (event_id, received_at, json.loads(body))
        for event_id, received_at, body in rows
    ]


def waiting_system_one_events(
    database: sqlite3.Connection,
    limit: int,
) -> list[tuple[str, dict, dict]]:
    """Return deterministically scored events still waiting for System 1."""
    rows = database.execute(
        "SELECT event_id, event_json, analysis_json FROM events "
        "WHERE processed = 0 AND llm_job_id = '' AND analysis_json != '' "
        "ORDER BY received_at, event_id LIMIT ?",
        (max(1, limit),),
    ).fetchall()
    return [
        (event_id, json.loads(event), json.loads(analysis))
        for event_id, event, analysis in rows
    ]


def waiting_jobs(database: sqlite3.Connection) -> list[tuple[str, dict, dict]]:
    """Return events waiting for a reasoning job to complete."""
    rows = database.execute(
        "SELECT event_id, event_json, analysis_json FROM events "
        "WHERE processed = 0 AND llm_job_id != '' ORDER BY received_at, event_id"
    ).fetchall()
    return [
        (event_id, json.loads(event), json.loads(analysis))
        for event_id, event, analysis in rows
    ]


def read_context(
    database: sqlite3.Connection,
    received_at: str,
    device_id: str,
    limit: int,
) -> list[dict]:
    """Return nearby events from one device for deterministic scoring context."""
    rows = database.execute(
        "SELECT event_json FROM events WHERE device_id = ? AND received_at <= ? "
        "ORDER BY received_at DESC, event_id DESC LIMIT ?",
        (device_id, received_at, max(1, limit)),
    ).fetchall()
    return [json.loads(row[0]) for row in reversed(rows)]
