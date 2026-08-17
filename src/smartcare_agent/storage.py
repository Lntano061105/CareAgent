from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Iterable

from .models import AgentRequest, AgentResult, EpisodeEvaluation, HealthMeasurement


SCHEMA_SQL = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    started_at REAL NOT NULL,
    ended_at REAL,
    source TEXT NOT NULL,
    summary TEXT
);
CREATE INDEX IF NOT EXISTS idx_sessions_user_time ON sessions(user_id, started_at);

CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL REFERENCES sessions(id),
    role TEXT NOT NULL CHECK(role IN ('user', 'assistant', 'system')),
    content TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_session_time ON messages(session_id, created_at);

CREATE TABLE IF NOT EXISTS health_profile (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    category TEXT NOT NULL,
    key TEXT NOT NULL,
    value_json TEXT NOT NULL,
    source TEXT,
    updated_at REAL NOT NULL,
    UNIQUE(user_id, category, key)
);

CREATE TABLE IF NOT EXISTS health_facts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    category TEXT NOT NULL,
    content TEXT NOT NULL,
    tags_json TEXT,
    source_session_id TEXT,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_facts_user_time ON health_facts(user_id, created_at);

CREATE TABLE IF NOT EXISTS health_measurements (
    id TEXT PRIMARY KEY,
    event_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    metric_type TEXT NOT NULL,
    primary_value REAL NOT NULL,
    secondary_value REAL,
    unit TEXT NOT NULL,
    context TEXT,
    measured_at REAL NOT NULL,
    recorded_at REAL NOT NULL,
    source TEXT NOT NULL,
    raw_text TEXT,
    note TEXT,
    status TEXT NOT NULL DEFAULT 'valid'
);
CREATE INDEX IF NOT EXISTS idx_measurements_user_type_time
ON health_measurements(user_id, metric_type, measured_at);

CREATE TABLE IF NOT EXISTS medications (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    name TEXT NOT NULL,
    dosage TEXT,
    frequency TEXT,
    reason TEXT,
    active INTEGER NOT NULL DEFAULT 1,
    started_at REAL NOT NULL,
    stopped_at REAL,
    source TEXT
);
CREATE INDEX IF NOT EXISTS idx_medications_user ON medications(user_id, active, name);

CREATE TABLE IF NOT EXISTS checkups (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    report_text TEXT NOT NULL,
    report_date TEXT,
    hospital TEXT,
    structured_json TEXT,
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS lifestyle_events (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    category TEXT NOT NULL,
    value_json TEXT NOT NULL,
    occurred_at REAL NOT NULL,
    source TEXT
);
CREATE INDEX IF NOT EXISTS idx_lifestyle_user_time ON lifestyle_events(user_id, occurred_at);

CREATE TABLE IF NOT EXISTS reminders (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    title TEXT NOT NULL,
    schedule TEXT NOT NULL,
    reminder_type TEXT NOT NULL,
    note TEXT,
    status TEXT NOT NULL DEFAULT 'active',
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS dynamic_capabilities (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    template_name TEXT NOT NULL,
    version INTEGER NOT NULL,
    config_json TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at REAL NOT NULL,
    activated_at REAL,
    error TEXT
);

CREATE TABLE IF NOT EXISTS capability_jobs (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    requirement TEXT NOT NULL,
    capability_name TEXT NOT NULL,
    template_name TEXT NOT NULL,
    config_json TEXT NOT NULL,
    status TEXT NOT NULL,
    error TEXT,
    created_at REAL NOT NULL,
    completed_at REAL
);
CREATE INDEX IF NOT EXISTS idx_capability_jobs_status_time ON capability_jobs(status, created_at);

CREATE TABLE IF NOT EXISTS capability_build_events (
    id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL,
    stage TEXT NOT NULL,
    status TEXT NOT NULL,
    detail_json TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_capability_build_events_job ON capability_build_events(job_id, created_at);

CREATE TABLE IF NOT EXISTS capability_usage (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    capability_name TEXT NOT NULL,
    version INTEGER NOT NULL,
    action TEXT NOT NULL,
    success INTEGER NOT NULL,
    feedback TEXT,
    detail_json TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_capability_usage_name_time ON capability_usage(capability_name, created_at);

CREATE TABLE IF NOT EXISTS capability_state (
    user_id TEXT NOT NULL,
    capability_name TEXT NOT NULL,
    state_key TEXT NOT NULL,
    value_json TEXT NOT NULL,
    updated_at REAL NOT NULL,
    PRIMARY KEY(user_id, capability_name, state_key)
);
CREATE INDEX IF NOT EXISTS idx_capability_state_user ON capability_state(user_id, capability_name);

CREATE TABLE IF NOT EXISTS scheduled_events (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    capability_name TEXT NOT NULL,
    source_id TEXT,
    run_at REAL NOT NULL,
    repeat_seconds REAL,
    payload_json TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at REAL NOT NULL,
    fired_at REAL,
    error TEXT
);
CREATE INDEX IF NOT EXISTS idx_scheduled_events_due ON scheduled_events(status, run_at);

CREATE TABLE IF NOT EXISTS notifications (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    channel TEXT NOT NULL,
    event_type TEXT NOT NULL,
    content TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at REAL NOT NULL,
    delivered_at REAL,
    error TEXT
);
CREATE INDEX IF NOT EXISTS idx_notifications_user_time ON notifications(user_id, created_at);

CREATE TABLE IF NOT EXISTS notification_deliveries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    notification_id TEXT NOT NULL REFERENCES notifications(id) ON DELETE CASCADE,
    channel TEXT NOT NULL,
    status TEXT NOT NULL,
    queued_at REAL NOT NULL,
    delivered_at REAL,
    error TEXT,
    UNIQUE(notification_id, channel)
);
CREATE INDEX IF NOT EXISTS idx_notification_deliveries_notification
    ON notification_deliveries(notification_id, channel);

CREATE TABLE IF NOT EXISTS care_log (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    care_type TEXT NOT NULL,
    topic TEXT NOT NULL,
    content TEXT,
    triggered_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_care_user_type_time ON care_log(user_id, care_type, triggered_at);

CREATE TABLE IF NOT EXISTS agent_runs (
    id TEXT PRIMARY KEY,
    request_id TEXT NOT NULL,
    session_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    intent TEXT NOT NULL,
    status TEXT NOT NULL,
    risk_level TEXT NOT NULL,
    answer TEXT NOT NULL,
    latency_ms REAL NOT NULL,
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS tool_calls (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES agent_runs(id),
    tool_name TEXT NOT NULL,
    arguments_json TEXT NOT NULL,
    success INTEGER NOT NULL,
    result_json TEXT,
    error TEXT,
    duration_ms REAL NOT NULL,
    sequence_no INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS agent_episodes (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES agent_runs(id),
    user_query TEXT NOT NULL,
    intent TEXT NOT NULL,
    plan_json TEXT NOT NULL,
    evidence_json TEXT NOT NULL,
    final_answer TEXT NOT NULL,
    task_status TEXT NOT NULL,
    failures_json TEXT NOT NULL,
    safety_violation INTEGER NOT NULL DEFAULT 0,
    latency_ms REAL NOT NULL,
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS episode_evaluations (
    id TEXT PRIMARY KEY,
    episode_id TEXT NOT NULL REFERENCES agent_episodes(id),
    total_score REAL NOT NULL,
    metrics_json TEXT NOT NULL,
    failures_json TEXT NOT NULL,
    safety_violation INTEGER NOT NULL,
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS strategy_candidates (
    id TEXT PRIMARY KEY,
    strategy_key TEXT NOT NULL,
    content_json TEXT NOT NULL,
    source_episode_ids_json TEXT NOT NULL,
    support_rate REAL NOT NULL,
    status TEXT NOT NULL,
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS replay_results (
    id TEXT PRIMARY KEY,
    candidate_id TEXT NOT NULL REFERENCES strategy_candidates(id),
    baseline_score REAL NOT NULL,
    candidate_score REAL NOT NULL,
    safety_violations INTEGER NOT NULL,
    metrics_json TEXT NOT NULL,
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS strategy_versions (
    id TEXT PRIMARY KEY,
    strategy_key TEXT NOT NULL,
    version INTEGER NOT NULL,
    content_json TEXT NOT NULL,
    candidate_id TEXT REFERENCES strategy_candidates(id),
    status TEXT NOT NULL,
    created_at REAL NOT NULL,
    UNIQUE(strategy_key, version)
);
CREATE INDEX IF NOT EXISTS idx_strategy_active ON strategy_versions(strategy_key, status, version);
"""


class HealthRepository:
    """Thread-safe SQLite repository shared by the agent, tools and evolution loop."""

    def __init__(self, database_path: str | Path):
        self.path = Path(database_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False, timeout=10)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.executescript(SCHEMA_SQL)
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _fetchall(self, sql: str, params: Iterable[Any] = ()) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(sql, tuple(params)).fetchall()
        return [dict(row) for row in rows]

    def _fetchone(self, sql: str, params: Iterable[Any] = ()) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(sql, tuple(params)).fetchone()
        return dict(row) if row else None

    def ensure_session(
        self,
        user_id: str,
        session_id: str | None,
        source: str,
        started_at: float | None = None,
    ) -> str:
        if session_id:
            existing = self._fetchone("SELECT id FROM sessions WHERE id = ?", (session_id,))
            if existing:
                return session_id
        new_id = session_id or f"{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:8]}"
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO sessions(id, user_id, started_at, source) VALUES (?, ?, ?, ?)",
                (new_id, user_id, float(started_at if started_at is not None else time.time()), source),
            )
        return new_id

    def append_message(
        self,
        session_id: str,
        role: str,
        content: str,
        created_at: float | None = None,
    ) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO messages(session_id, role, content, created_at) VALUES (?, ?, ?, ?)",
                (
                    session_id,
                    role,
                    content,
                    float(created_at if created_at is not None else time.time()),
                ),
            )

    def get_messages(self, session_id: str, limit: int = 20) -> list[dict[str, Any]]:
        rows = self._fetchall(
            "SELECT role, content, created_at FROM messages WHERE session_id = ? "
            "ORDER BY created_at DESC LIMIT ?",
            (session_id, limit),
        )
        return list(reversed(rows))

    def list_sessions(self, user_id: str, limit: int = 20) -> list[dict[str, Any]]:
        return self._fetchall(
            """SELECT s.id, s.user_id, s.started_at, s.ended_at, s.source, s.summary,
                      COUNT(m.id) AS message_count,
                      COALESCE(MAX(m.created_at), s.started_at) AS last_activity_at
                 FROM sessions s
                 LEFT JOIN messages m ON m.session_id = s.id
                WHERE s.user_id = ?
                GROUP BY s.id
                ORDER BY last_activity_at DESC
                LIMIT ?""",
            (user_id, limit),
        )

    def upsert_profile(
        self,
        user_id: str,
        category: str,
        key: str,
        value: Any,
        source: str = "agent",
    ) -> None:
        payload = json.dumps(value, ensure_ascii=False)
        with self._lock, self._conn:
            self._conn.execute(
                """INSERT INTO health_profile(user_id, category, key, value_json, source, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?)
                   ON CONFLICT(user_id, category, key) DO UPDATE SET
                     value_json = excluded.value_json,
                     source = excluded.source,
                     updated_at = excluded.updated_at""",
                (user_id, category, key, payload, source, time.time()),
            )

    def get_profile(self, user_id: str) -> dict[str, dict[str, Any]]:
        rows = self._fetchall(
            "SELECT category, key, value_json FROM health_profile WHERE user_id = ? "
            "ORDER BY category, key",
            (user_id,),
        )
        profile: dict[str, dict[str, Any]] = {}
        for row in rows:
            profile.setdefault(row["category"], {})[row["key"]] = json.loads(row["value_json"])
        return profile

    def add_fact(
        self,
        user_id: str,
        category: str,
        content: str,
        tags: list[str] | None = None,
        session_id: str | None = None,
    ) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO health_facts(user_id, category, content, tags_json, source_session_id, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (user_id, category, content, json.dumps(tags or [], ensure_ascii=False), session_id, time.time()),
            )

    def get_recent_facts(self, user_id: str, limit: int = 10) -> list[dict[str, Any]]:
        return self._fetchall(
            "SELECT id, category, content, tags_json, created_at FROM health_facts "
            "WHERE user_id = ? ORDER BY created_at DESC LIMIT ?",
            (user_id, limit),
        )

    def add_measurements(self, measurements: list[HealthMeasurement]) -> list[str]:
        if not measurements:
            return []
        ids: list[str] = []
        with self._lock, self._conn:
            for item in measurements:
                record = item.as_dict()
                self._conn.execute(
                    """INSERT INTO health_measurements(
                         id, event_id, user_id, metric_type, primary_value, secondary_value,
                         unit, context, measured_at, recorded_at, source, raw_text, note
                       ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        record["id"], record["event_id"], record["user_id"], record["metric_type"],
                        record["primary_value"], record["secondary_value"], record["unit"],
                        record["context"], record["measured_at"], record["recorded_at"],
                        record["source"], record["raw_text"], record["note"],
                    ),
                )
                ids.append(record["id"])
        return ids

    def get_measurements(
        self,
        user_id: str,
        metric_type: str | None = None,
        limit: int = 30,
    ) -> list[dict[str, Any]]:
        if metric_type:
            return self._fetchall(
                "SELECT * FROM health_measurements WHERE user_id = ? AND metric_type = ? "
                "AND status = 'valid' ORDER BY measured_at DESC LIMIT ?",
                (user_id, metric_type, limit),
            )
        return self._fetchall(
            "SELECT * FROM health_measurements WHERE user_id = ? AND status = 'valid' "
            "ORDER BY measured_at DESC LIMIT ?",
            (user_id, limit),
        )

    def add_medication(
        self,
        user_id: str,
        name: str,
        dosage: str = "",
        frequency: str = "",
        reason: str = "",
        source: str = "text",
    ) -> str:
        medication_id = uuid.uuid4().hex
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO medications(id, user_id, name, dosage, frequency, reason, started_at, source) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (medication_id, user_id, name, dosage, frequency, reason, time.time(), source),
            )
        return medication_id

    def list_medications(self, user_id: str, active_only: bool = True) -> list[dict[str, Any]]:
        if active_only:
            return self._fetchall(
                "SELECT * FROM medications WHERE user_id = ? AND active = 1 ORDER BY started_at DESC",
                (user_id,),
            )
        return self._fetchall(
            "SELECT * FROM medications WHERE user_id = ? ORDER BY started_at DESC",
            (user_id,),
        )

    def add_checkup(
        self,
        user_id: str,
        report_text: str,
        report_date: str = "",
        hospital: str = "",
        structured: dict[str, Any] | None = None,
    ) -> str:
        checkup_id = uuid.uuid4().hex
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO checkups(id, user_id, report_text, report_date, hospital, structured_json, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    checkup_id, user_id, report_text, report_date, hospital,
                    json.dumps(structured or {}, ensure_ascii=False), time.time(),
                ),
            )
        return checkup_id

    def add_lifestyle_event(self, user_id: str, category: str, value: Any, source: str = "text") -> str:
        event_id = uuid.uuid4().hex
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO lifestyle_events(id, user_id, category, value_json, occurred_at, source) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (event_id, user_id, category, json.dumps(value, ensure_ascii=False), time.time(), source),
            )
        return event_id

    def add_reminder(
        self,
        user_id: str,
        title: str,
        schedule: str,
        reminder_type: str = "health",
        note: str = "",
    ) -> str:
        reminder_id = uuid.uuid4().hex
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO reminders(id, user_id, title, schedule, reminder_type, note, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (reminder_id, user_id, title, schedule, reminder_type, note, time.time()),
            )
        return reminder_id

    def list_reminders(self, user_id: str, active_only: bool = True) -> list[dict[str, Any]]:
        if active_only:
            return self._fetchall(
                "SELECT * FROM reminders WHERE user_id = ? AND status = 'active' ORDER BY created_at DESC",
                (user_id,),
            )
        return self._fetchall(
            "SELECT * FROM reminders WHERE user_id = ? ORDER BY created_at DESC",
            (user_id,),
        )

    def create_capability_job(
        self,
        user_id: str,
        requirement: str,
        capability_name: str,
        template_name: str,
        config: dict[str, Any],
    ) -> str:
        job_id = uuid.uuid4().hex
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO capability_jobs(id, user_id, requirement, capability_name, template_name, "
                "config_json, status, created_at) VALUES (?, ?, ?, ?, ?, ?, 'pending', ?)",
                (
                    job_id, user_id, requirement, capability_name, template_name,
                    json.dumps(config, ensure_ascii=False), time.time(),
                ),
            )
        return job_id

    def update_capability_job(self, job_id: str, status: str, error: str | None = None) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE capability_jobs SET status = ?, error = ?, completed_at = ? WHERE id = ?",
                (status, error, time.time(), job_id),
            )

    def update_capability_job_config(self, job_id: str, config: dict[str, Any]) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE capability_jobs SET config_json = ? WHERE id = ?",
                (json.dumps(config, ensure_ascii=False), job_id),
            )

    def add_capability_build_event(
        self,
        job_id: str,
        stage: str,
        status: str,
        detail: dict[str, Any] | None = None,
    ) -> str:
        event_id = uuid.uuid4().hex
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO capability_build_events(id, job_id, stage, status, detail_json, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (event_id, job_id, stage, status, json.dumps(detail or {}, ensure_ascii=False), time.time()),
            )
        return event_id

    def list_capability_build_events(self, job_id: str) -> list[dict[str, Any]]:
        rows = self._fetchall(
            "SELECT * FROM capability_build_events WHERE job_id = ? ORDER BY created_at",
            (job_id,),
        )
        for row in rows:
            row["detail"] = json.loads(row.pop("detail_json"))
        return rows

    def add_capability_usage(
        self,
        user_id: str,
        capability_name: str,
        version: int,
        action: str,
        success: bool,
        detail: dict[str, Any] | None = None,
        feedback: str | None = None,
    ) -> str:
        usage_id = uuid.uuid4().hex
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO capability_usage(id, user_id, capability_name, version, action, success, "
                "feedback, detail_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    usage_id, user_id, capability_name, version, action, int(success), feedback,
                    json.dumps(detail or {}, ensure_ascii=False), time.time(),
                ),
            )
        return usage_id

    def list_capability_usage(self, capability_name: str, limit: int = 100) -> list[dict[str, Any]]:
        rows = self._fetchall(
            "SELECT * FROM capability_usage WHERE capability_name = ? ORDER BY created_at DESC LIMIT ?",
            (capability_name, limit),
        )
        for row in rows:
            row["detail"] = json.loads(row.pop("detail_json"))
        return rows

    def list_capability_usage_for_user(self, user_id: str, limit: int = 100) -> list[dict[str, Any]]:
        rows = self._fetchall(
            "SELECT * FROM capability_usage WHERE user_id = ? ORDER BY created_at DESC LIMIT ?",
            (user_id, limit),
        )
        for row in rows:
            row["detail"] = json.loads(row.pop("detail_json"))
        return rows

    def get_capability_job(self, job_id: str) -> dict[str, Any] | None:
        row = self._fetchone("SELECT * FROM capability_jobs WHERE id = ?", (job_id,))
        if row:
            row["config"] = json.loads(row.pop("config_json"))
        return row

    def list_capability_jobs(self, user_id: str, limit: int = 50) -> list[dict[str, Any]]:
        rows = self._fetchall(
            "SELECT * FROM capability_jobs WHERE user_id = ? ORDER BY created_at DESC LIMIT ?",
            (user_id, limit),
        )
        for row in rows:
            row["config"] = json.loads(row.pop("config_json"))
        return rows

    def summarize_capability_demands(self, limit: int = 50) -> list[dict[str, Any]]:
        return self._fetchall(
            """SELECT template_name, capability_name, status, COUNT(*) AS request_count,
                      MAX(created_at) AS last_requested_at
                 FROM capability_jobs
                GROUP BY template_name, capability_name, status
                ORDER BY request_count DESC, last_requested_at DESC
                LIMIT ?""",
            (limit,),
        )

    def get_capability_state(
        self,
        user_id: str,
        capability_name: str,
        state_key: str,
        default: Any = None,
    ) -> Any:
        row = self._fetchone(
            "SELECT value_json FROM capability_state WHERE user_id = ? AND capability_name = ? AND state_key = ?",
            (user_id, capability_name, state_key),
        )
        return json.loads(row["value_json"]) if row else default

    def upsert_capability_state(
        self,
        user_id: str,
        capability_name: str,
        state_key: str,
        value: Any,
    ) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                """INSERT INTO capability_state(user_id, capability_name, state_key, value_json, updated_at)
                   VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT(user_id, capability_name, state_key) DO UPDATE SET
                     value_json = excluded.value_json,
                     updated_at = excluded.updated_at""",
                (user_id, capability_name, state_key, json.dumps(value, ensure_ascii=False), time.time()),
            )

    def delete_capability_state(
        self,
        user_id: str,
        capability_name: str,
        state_key: str,
    ) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "DELETE FROM capability_state WHERE user_id = ? AND capability_name = ? AND state_key = ?",
                (user_id, capability_name, state_key),
            )

    def activate_dynamic_capability(
        self,
        name: str,
        template_name: str,
        config: dict[str, Any],
    ) -> int:
        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT id, version FROM dynamic_capabilities WHERE name = ?",
                (name,),
            ).fetchone()
            version = int(row["version"]) + 1 if row else 1
            capability_id = str(row["id"]) if row else uuid.uuid4().hex
            self._conn.execute(
                """INSERT INTO dynamic_capabilities(
                     id, name, template_name, version, config_json, status, created_at, activated_at, error
                   ) VALUES (?, ?, ?, ?, ?, 'active', ?, ?, NULL)
                   ON CONFLICT(name) DO UPDATE SET
                     template_name = excluded.template_name,
                     version = excluded.version,
                     config_json = excluded.config_json,
                     status = 'active',
                     activated_at = excluded.activated_at,
                     error = NULL""",
                (
                    capability_id, name, template_name, version,
                    json.dumps(config, ensure_ascii=False), time.time(), time.time(),
                ),
            )
        return version

    def list_active_capabilities(self) -> list[dict[str, Any]]:
        rows = self._fetchall(
            "SELECT * FROM dynamic_capabilities WHERE status = 'active' ORDER BY activated_at",
        )
        for row in rows:
            row["config"] = json.loads(row.pop("config_json"))
        return rows

    def deactivate_dynamic_capability(self, name: str, error: str) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE dynamic_capabilities SET status = 'inactive', error = ? WHERE name = ?",
                (str(error)[:1000], name),
            )

    def add_scheduled_event(
        self,
        user_id: str,
        capability_name: str,
        run_at: float,
        payload: dict[str, Any],
        source_id: str | None = None,
        repeat_seconds: float | None = None,
    ) -> str:
        event_id = uuid.uuid4().hex
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO scheduled_events(id, user_id, capability_name, source_id, run_at, repeat_seconds, "
                "payload_json, status, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?)",
                (
                    event_id, user_id, capability_name, source_id, run_at, repeat_seconds,
                    json.dumps(payload, ensure_ascii=False), time.time(),
                ),
            )
        return event_id

    def claim_due_events(self, now: float, limit: int = 20) -> list[dict[str, Any]]:
        with self._lock, self._conn:
            rows = self._conn.execute(
                "SELECT * FROM scheduled_events WHERE status = 'pending' AND run_at <= ? "
                "ORDER BY run_at LIMIT ?",
                (now, limit),
            ).fetchall()
            ids = [str(row["id"]) for row in rows]
            if ids:
                placeholders = ",".join("?" for _ in ids)
                self._conn.execute(
                    f"UPDATE scheduled_events SET status = 'processing' WHERE id IN ({placeholders})",
                    ids,
                )
        claimed = [dict(row) for row in rows]
        for row in claimed:
            row["payload"] = json.loads(row.pop("payload_json"))
        return claimed

    def complete_scheduled_event(
        self,
        event_id: str,
        repeat_seconds: float | None = None,
        previous_run_at: float | None = None,
    ) -> None:
        with self._lock, self._conn:
            if repeat_seconds and previous_run_at is not None:
                next_run = max(previous_run_at + repeat_seconds, time.time() + 0.1)
                self._conn.execute(
                    "UPDATE scheduled_events SET status = 'pending', run_at = ?, fired_at = ? WHERE id = ?",
                    (next_run, time.time(), event_id),
                )
            else:
                self._conn.execute(
                    "UPDATE scheduled_events SET status = 'fired', fired_at = ? WHERE id = ?",
                    (time.time(), event_id),
                )

    def fail_scheduled_event(self, event_id: str, error: str) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE scheduled_events SET status = 'failed', error = ?, fired_at = ? WHERE id = ?",
                (error, time.time(), event_id),
            )

    def list_scheduled_events(self, user_id: str) -> list[dict[str, Any]]:
        rows = self._fetchall(
            "SELECT * FROM scheduled_events WHERE user_id = ? ORDER BY created_at",
            (user_id,),
        )
        for row in rows:
            row["payload"] = json.loads(row.pop("payload_json"))
        return rows

    def add_notification(self, user_id: str, channel: str, event_type: str, content: str) -> str:
        notification_id = uuid.uuid4().hex
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO notifications(id, user_id, channel, event_type, content, status, created_at) "
                "VALUES (?, ?, ?, ?, ?, 'queued', ?)",
                (notification_id, user_id, channel, event_type, content, time.time()),
            )
        return notification_id

    def add_notification_delivery(self, notification_id: str, channel: str) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT OR IGNORE INTO notification_deliveries("
                "notification_id, channel, status, queued_at) VALUES (?, ?, 'queued', ?)",
                (notification_id, channel, time.time()),
            )

    def update_notification_channel_delivery(
        self,
        notification_id: str,
        channel: str,
        status: str,
        error: str | None = None,
    ) -> None:
        now = time.time()
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT OR IGNORE INTO notification_deliveries("
                "notification_id, channel, status, queued_at) VALUES (?, ?, 'queued', ?)",
                (notification_id, channel, now),
            )
            self._conn.execute(
                "UPDATE notification_deliveries SET status = ?, delivered_at = ?, error = ? "
                "WHERE notification_id = ? AND channel = ?",
                (status, now if status in {"delivered", "failed"} else None, error, notification_id, channel),
            )

    def mark_notification_displayed(self, notification_id: str, user_id: str) -> dict[str, Any] | None:
        now = time.time()
        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT * FROM notifications WHERE id = ? AND user_id = ?",
                (notification_id, user_id),
            ).fetchone()
            if row is None:
                return None
            self._conn.execute(
                "INSERT OR IGNORE INTO notification_deliveries("
                "notification_id, channel, status, queued_at) VALUES (?, 'text', 'queued', ?)",
                (notification_id, now),
            )
            self._conn.execute(
                "UPDATE notification_deliveries "
                "SET status = 'delivered', delivered_at = ?, error = NULL "
                "WHERE notification_id = ? AND channel = 'text'",
                (now, notification_id),
            )
            self._conn.execute(
                "UPDATE notifications SET status = 'delivered', delivered_at = ?, error = NULL WHERE id = ?",
                (now, notification_id),
            )
        return self.get_notification(notification_id, user_id)

    def update_notification_delivery(self, notification_id: str, status: str, error: str | None = None) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE notifications SET status = ?, delivered_at = ?, error = ? WHERE id = ?",
                (status, time.time(), error, notification_id),
            )

    def list_notifications(self, user_id: str, limit: int = 50) -> list[dict[str, Any]]:
        rows = self._fetchall(
            "SELECT * FROM notifications WHERE user_id = ? ORDER BY created_at DESC LIMIT ?",
            (user_id, limit),
        )
        for row in rows:
            row["deliveries"] = self._fetchall(
                "SELECT channel, status, queued_at, delivered_at, error "
                "FROM notification_deliveries WHERE notification_id = ? ORDER BY id",
                (row["id"],),
            )
        return rows

    def get_notification(self, notification_id: str, user_id: str) -> dict[str, Any] | None:
        row = self._fetchone(
            "SELECT * FROM notifications WHERE id = ? AND user_id = ?",
            (notification_id, user_id),
        )
        if row is not None:
            row["deliveries"] = self._fetchall(
                "SELECT channel, status, queued_at, delivered_at, error "
                "FROM notification_deliveries WHERE notification_id = ? ORDER BY id",
                (notification_id,),
            )
        return row

    def last_care_time(self, user_id: str, care_type: str) -> float | None:
        row = self._fetchone(
            "SELECT triggered_at FROM care_log WHERE user_id = ? AND care_type = ? "
            "ORDER BY triggered_at DESC LIMIT 1",
            (user_id, care_type),
        )
        return float(row["triggered_at"]) if row else None

    def log_care(self, user_id: str, care_type: str, topic: str, content: str) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO care_log(id, user_id, care_type, topic, content, triggered_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (uuid.uuid4().hex, user_id, care_type, topic, content, time.time()),
            )

    def record_run(self, request: AgentRequest, result: AgentResult) -> str:
        run_id = uuid.uuid4().hex
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO agent_runs(id, request_id, session_id, user_id, intent, status, risk_level, "
                "answer, latency_ms, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    run_id, request.request_id, result.session_id or "", request.user_id,
                    result.intent.value, result.status, result.risk_level.value, result.answer,
                    result.latency_ms, time.time(),
                ),
            )
            for index, (call, evidence) in enumerate(zip(result.tool_calls, result.evidence), start=1):
                self._conn.execute(
                    "INSERT INTO tool_calls(id, run_id, tool_name, arguments_json, success, result_json, "
                    "error, duration_ms, sequence_no) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        uuid.uuid4().hex, run_id, call.name,
                        json.dumps(call.arguments, ensure_ascii=False), int(evidence.success),
                        json.dumps(evidence.data, ensure_ascii=False), evidence.error,
                        evidence.duration_ms, index,
                    ),
                )
        return run_id

    def list_agent_runs(self, user_id: str, limit: int = 50) -> list[dict[str, Any]]:
        return self._fetchall(
            "SELECT * FROM agent_runs WHERE user_id = ? ORDER BY created_at DESC LIMIT ?",
            (user_id, limit),
        )

    def list_tool_calls(self, run_id: str) -> list[dict[str, Any]]:
        rows = self._fetchall(
            "SELECT * FROM tool_calls WHERE run_id = ? ORDER BY sequence_no",
            (run_id,),
        )
        for row in rows:
            row["arguments"] = json.loads(row.pop("arguments_json"))
            result_json = row.pop("result_json")
            row["result"] = json.loads(result_json) if result_json else None
        return rows

    def add_episode(
        self,
        run_id: str,
        request: AgentRequest,
        result: AgentResult,
        failures: list[str],
        safety_violation: bool,
    ) -> str:
        episode_id = uuid.uuid4().hex
        with self._lock, self._conn:
            self._conn.execute(
                """INSERT INTO agent_episodes(
                     id, run_id, user_query, intent, plan_json, evidence_json, final_answer,
                     task_status, failures_json, safety_violation, latency_ms, created_at
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    episode_id, run_id, request.text, result.intent.value,
                    json.dumps([{"name": c.name, "arguments": c.arguments} for c in result.tool_calls], ensure_ascii=False),
                    json.dumps([{"tool": e.tool_name, "success": e.success, "data": e.data, "error": e.error} for e in result.evidence], ensure_ascii=False),
                    result.answer, result.status, json.dumps(failures, ensure_ascii=False),
                    int(safety_violation), result.latency_ms, time.time(),
                ),
            )
        return episode_id

    def add_episode_evaluation(self, episode_id: str, evaluation: EpisodeEvaluation) -> None:
        metrics = {
            "completion": evaluation.completion_score,
            "tool": evaluation.tool_score,
            "evidence": evaluation.evidence_score,
            "memory": evaluation.memory_score,
            "clarity": evaluation.clarity_score,
            "efficiency": evaluation.efficiency_score,
        }
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO episode_evaluations(id, episode_id, total_score, metrics_json, failures_json, "
                "safety_violation, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    uuid.uuid4().hex, episode_id, evaluation.total_score,
                    json.dumps(metrics, ensure_ascii=False), json.dumps(evaluation.failures, ensure_ascii=False),
                    int(evaluation.safety_violation), time.time(),
                ),
            )

    def recent_episodes(self, intent: str, limit: int = 100) -> list[dict[str, Any]]:
        rows = self._fetchall(
            """SELECT e.*, v.total_score, v.safety_violation AS evaluation_safety_violation
               FROM agent_episodes e
               JOIN episode_evaluations v ON v.episode_id = e.id
               WHERE e.intent = ? ORDER BY e.created_at DESC LIMIT ?""",
            (intent, limit),
        )
        for row in rows:
            row["plan"] = json.loads(row.pop("plan_json"))
            row["evidence"] = json.loads(row.pop("evidence_json"))
            row["failures"] = json.loads(row.pop("failures_json"))
        return rows

    def list_episodes_for_user(self, user_id: str, limit: int = 50) -> list[dict[str, Any]]:
        rows = self._fetchall(
            """SELECT e.*, r.risk_level,
                      v.total_score,
                      v.metrics_json AS evaluation_metrics_json,
                      v.failures_json AS evaluation_failures_json,
                      v.safety_violation AS evaluation_safety_violation
                 FROM agent_episodes e
                 JOIN agent_runs r ON r.id = e.run_id
                 LEFT JOIN episode_evaluations v ON v.episode_id = e.id
                WHERE r.user_id = ?
                ORDER BY e.created_at DESC
                LIMIT ?""",
            (user_id, limit),
        )
        for row in rows:
            row["plan"] = json.loads(row.pop("plan_json"))
            row["evidence"] = json.loads(row.pop("evidence_json"))
            row["failures"] = json.loads(row.pop("failures_json"))
            metrics_json = row.pop("evaluation_metrics_json")
            evaluation_failures_json = row.pop("evaluation_failures_json")
            row["evaluation_metrics"] = json.loads(metrics_json) if metrics_json else {}
            row["evaluation_failures"] = (
                json.loads(evaluation_failures_json) if evaluation_failures_json else []
            )
        return rows

    def list_strategy_candidates(self, limit: int = 50) -> list[dict[str, Any]]:
        rows = self._fetchall(
            "SELECT * FROM strategy_candidates ORDER BY created_at DESC LIMIT ?",
            (limit,),
        )
        for row in rows:
            row["content"] = json.loads(row.pop("content_json"))
            row["source_episode_ids"] = json.loads(row.pop("source_episode_ids_json"))
        return rows

    def list_replay_results(self, limit: int = 50) -> list[dict[str, Any]]:
        rows = self._fetchall(
            "SELECT * FROM replay_results ORDER BY created_at DESC LIMIT ?",
            (limit,),
        )
        for row in rows:
            row["metrics"] = json.loads(row.pop("metrics_json"))
        return rows

    def list_strategy_versions(self, limit: int = 50) -> list[dict[str, Any]]:
        rows = self._fetchall(
            "SELECT * FROM strategy_versions ORDER BY created_at DESC LIMIT ?",
            (limit,),
        )
        for row in rows:
            row["content"] = json.loads(row.pop("content_json"))
        return rows

    def dashboard_counts(self, user_id: str) -> dict[str, int]:
        tables = {
            "sessions": ("sessions", "user_id"),
            "messages": ("messages JOIN sessions ON sessions.id = messages.session_id", "sessions.user_id"),
            "runs": ("agent_runs", "user_id"),
            "episodes": ("agent_episodes JOIN agent_runs ON agent_runs.id = agent_episodes.run_id", "agent_runs.user_id"),
            "measurements": ("health_measurements", "user_id"),
            "facts": ("health_facts", "user_id"),
            "capability_jobs": ("capability_jobs", "user_id"),
            "capability_usage": ("capability_usage", "user_id"),
            "scheduled_events": ("scheduled_events", "user_id"),
            "notifications": ("notifications", "user_id"),
        }
        counts: dict[str, int] = {}
        for name, (table, user_column) in tables.items():
            row = self._fetchone(
                f"SELECT COUNT(*) AS count FROM {table} WHERE {user_column} = ?",
                (user_id,),
            )
            counts[name] = int(row["count"]) if row else 0
        active = self._fetchone(
            "SELECT COUNT(*) AS count FROM dynamic_capabilities WHERE status = 'active'"
        )
        counts["active_capabilities"] = int(active["count"]) if active else 0
        return counts

    def add_strategy_candidate(
        self,
        strategy_key: str,
        content: dict[str, Any],
        source_episode_ids: list[str],
        support_rate: float,
    ) -> str:
        candidate_id = uuid.uuid4().hex
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO strategy_candidates(id, strategy_key, content_json, source_episode_ids_json, "
                "support_rate, status, created_at) VALUES (?, ?, ?, ?, ?, 'candidate', ?)",
                (
                    candidate_id, strategy_key, json.dumps(content, ensure_ascii=False),
                    json.dumps(source_episode_ids, ensure_ascii=False), support_rate, time.time(),
                ),
            )
        return candidate_id

    def add_replay_result(
        self,
        candidate_id: str,
        baseline_score: float,
        candidate_score: float,
        safety_violations: int,
        metrics: dict[str, Any],
    ) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO replay_results(id, candidate_id, baseline_score, candidate_score, "
                "safety_violations, metrics_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    uuid.uuid4().hex, candidate_id, baseline_score, candidate_score,
                    safety_violations, json.dumps(metrics, ensure_ascii=False), time.time(),
                ),
            )

    def reject_candidate(self, candidate_id: str) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE strategy_candidates SET status = 'rejected' WHERE id = ?",
                (candidate_id,),
            )

    def promote_candidate(self, candidate_id: str, strategy_key: str, content: dict[str, Any]) -> int:
        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT COALESCE(MAX(version), 0) AS version FROM strategy_versions WHERE strategy_key = ?",
                (strategy_key,),
            ).fetchone()
            version = int(row["version"]) + 1
            self._conn.execute(
                "UPDATE strategy_versions SET status = 'retired' WHERE strategy_key = ? AND status = 'active'",
                (strategy_key,),
            )
            self._conn.execute(
                "INSERT INTO strategy_versions(id, strategy_key, version, content_json, candidate_id, status, created_at) "
                "VALUES (?, ?, ?, ?, ?, 'active', ?)",
                (uuid.uuid4().hex, strategy_key, version, json.dumps(content, ensure_ascii=False), candidate_id, time.time()),
            )
            self._conn.execute(
                "UPDATE strategy_candidates SET status = 'promoted' WHERE id = ?",
                (candidate_id,),
            )
        return version

    def get_active_strategy(self, strategy_key: str) -> dict[str, Any] | None:
        row = self._fetchone(
            "SELECT id, version, content_json, created_at FROM strategy_versions "
            "WHERE strategy_key = ? AND status = 'active' ORDER BY version DESC LIMIT 1",
            (strategy_key,),
        )
        if not row:
            return None
        row["content"] = json.loads(row.pop("content_json"))
        return row
