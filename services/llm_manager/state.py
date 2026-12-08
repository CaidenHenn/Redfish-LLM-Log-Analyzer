"""SQLite persistence for durable LLM reasoning jobs and manager settings."""

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path


STATE_PATH = Path(os.getenv("LLM_MANAGER_STATE_PATH", "/data/llm-manager.db"))


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace(
        "+00:00", "Z"
    )


def connect() -> sqlite3.Connection:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    database = sqlite3.connect(STATE_PATH, timeout=30)
    database.row_factory = sqlite3.Row
    database.execute("PRAGMA journal_mode=WAL")
    return database


def initialize() -> None:
    """Create the durable queue and restore interrupted jobs to a retryable state."""
    with closing(connect()) as database, database:
        database.execute(
            "CREATE TABLE IF NOT EXISTS jobs ("
            "job_id TEXT PRIMARY KEY, status TEXT NOT NULL, phase TEXT NOT NULL, "
            "submitted_at TEXT NOT NULL, started_at TEXT NOT NULL DEFAULT '', "
            "finished_at TEXT NOT NULL DEFAULT '', event_json TEXT NOT NULL, "
            "analysis_json TEXT NOT NULL, result_json TEXT NOT NULL DEFAULT '{}', "
            "error TEXT NOT NULL DEFAULT '')"
        )
        database.execute(
            "CREATE TABLE IF NOT EXISTS settings ("
            "key TEXT PRIMARY KEY, value TEXT NOT NULL)"
        )
        database.executemany(
            "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
            (
                ("same_device_optimization_enabled", "false"),
                ("decision_backlog_high", "10"),
                ("decision_backlog_low", "5"),
            ),
        )
        database.execute(
            "UPDATE jobs SET status = 'queued', phase = 'waiting', started_at = '' "
            "WHERE status = 'running'"
        )


def reset_jobs() -> int:
    with closing(connect()) as database, database:
        count = database.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
        database.execute("DELETE FROM jobs")
    return count


def remove_completed_jobs(job_ids: list[str]) -> int:
    identifiers = list(dict.fromkeys(str(item) for item in job_ids if item))
    removed = 0
    with closing(connect()) as database, database:
        for offset in range(0, len(identifiers), 500):
            batch = identifiers[offset:offset + 500]
            placeholders = ",".join("?" for _ in batch)
            removed += database.execute(
                f"DELETE FROM jobs WHERE status IN ('complete', 'unavailable') "
                f"AND job_id IN ({placeholders})",
                batch,
            ).rowcount
    return removed


def optimization_settings() -> dict:
    with closing(connect()) as database:
        values = {
            row["key"]: row["value"]
            for row in database.execute(
                "SELECT key, value FROM settings WHERE key IN (?, ?, ?)",
                (
                    "same_device_optimization_enabled",
                    "decision_backlog_high",
                    "decision_backlog_low",
                ),
            ).fetchall()
        }
    return {
        "enabled": values.get("same_device_optimization_enabled", "false") == "true",
        "high_threshold": int(values.get("decision_backlog_high", "10")),
        "low_threshold": int(values.get("decision_backlog_low", "5")),
    }


def save_optimization_settings(*, enabled: bool, high: int, low: int) -> None:
    with closing(connect()) as database, database:
        database.executemany(
            "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
            (
                ("same_device_optimization_enabled", str(enabled).lower()),
                ("decision_backlog_high", str(high)),
                ("decision_backlog_low", str(low)),
            ),
        )


def decision_backlog() -> int:
    with closing(connect()) as database:
        return database.execute(
            "SELECT COUNT(*) FROM jobs WHERE status IN ('queued', 'running')"
        ).fetchone()[0]


def _event_summary(row: sqlite3.Row) -> dict:
    event = json.loads(row["event_json"])
    return {
        "event_id": row["job_id"],
        "device_id": event.get("device_id", ""),
        "device_name": event.get("device_name", "") or event.get("device_id", ""),
        "severity": event.get("severity", ""),
        "sensor_type": event.get("sensor_type", ""),
        "message": event.get("message", "Redfish event"),
    }


def public_job(
    row: sqlite3.Row,
    default_model: str,
    *,
    include_result: bool = False,
) -> dict:
    result = json.loads(row["result_json"] or "{}")
    value = {
        "job_id": row["job_id"],
        "status": row["status"],
        "phase": row["phase"],
        "model": result.get("model", default_model),
        "submitted_at": row["submitted_at"],
        "started_at": row["started_at"],
        "finished_at": row["finished_at"],
        "event": _event_summary(row),
        "error": row["error"],
    }
    if include_result:
        value["result"] = result
    return value


def queue_job(job_id: str, event: dict, analysis: dict, default_model: str) -> dict:
    with closing(connect()) as database, database:
        database.execute(
            "INSERT OR IGNORE INTO jobs "
            "(job_id, status, phase, submitted_at, event_json, analysis_json) "
            "VALUES (?, 'queued', 'waiting', ?, ?, ?)",
            (job_id, utc_now(), json.dumps(event), json.dumps(analysis)),
        )
        row = database.execute(
            "SELECT * FROM jobs WHERE job_id = ?", (job_id,)
        ).fetchone()
    return public_job(row, default_model, include_result=True)


def get_job(job_id: str, default_model: str) -> dict | None:
    with closing(connect()) as database:
        row = database.execute(
            "SELECT * FROM jobs WHERE job_id = ?", (job_id,)
        ).fetchone()
    return public_job(row, default_model, include_result=True) if row else None


def job_snapshot(default_model: str) -> dict:
    with closing(connect()) as database:
        running = database.execute(
            "SELECT * FROM jobs WHERE status = 'running' ORDER BY started_at LIMIT 1"
        ).fetchone()
        queued = database.execute(
            "SELECT * FROM jobs WHERE status = 'queued' ORDER BY submitted_at LIMIT 50"
        ).fetchall()
        recent = database.execute(
            "SELECT * FROM jobs WHERE status IN ('complete','unavailable') "
            "ORDER BY finished_at DESC LIMIT 10"
        ).fetchall()
        counts = {
            row["status"]: row["count"]
            for row in database.execute(
                "SELECT status, COUNT(*) AS count FROM jobs GROUP BY status"
            ).fetchall()
        }
    return {
        "worker": "busy" if running else "idle",
        "counts": {
            name: counts.get(name, 0)
            for name in ("queued", "running", "complete", "unavailable")
        },
        "current": public_job(running, default_model) if running else None,
        "queued": [public_job(row, default_model) for row in queued],
        "recent": [public_job(row, default_model) for row in recent],
    }


def claim_next() -> dict | None:
    with closing(connect()) as database, database:
        database.execute("BEGIN IMMEDIATE")
        row = database.execute(
            "SELECT * FROM jobs WHERE status = 'queued' ORDER BY submitted_at LIMIT 1"
        ).fetchone()
        if not row:
            database.commit()
            return None
        database.execute(
            "UPDATE jobs SET status = 'running', phase = ?, "
            "started_at = ? WHERE job_id = ? AND status = 'queued'",
            ("reasoning analysis", utc_now(), row["job_id"]),
        )
        database.commit()
    return {
        "job_id": row["job_id"],
        "event": json.loads(row["event_json"]),
        "analysis": json.loads(row["analysis_json"]),
    }


def finish(
    job_id: str,
    status: str,
    result: dict | None = None,
    error: str = "",
) -> None:
    with closing(connect()) as database, database:
        database.execute(
            "UPDATE jobs SET status = ?, phase = ?, finished_at = ?, "
            "result_json = ?, error = ? WHERE job_id = ?",
            (
                status,
                "finished" if status == "complete" else "failed",
                utc_now(),
                json.dumps(result or {}),
                error,
                job_id,
            ),
        )
