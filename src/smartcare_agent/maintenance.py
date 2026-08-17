from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any


FRESH_START_CONFIRMATION = "DELETE_ALL_SMARTCARE_DATA"
SKILL_RESET_CONFIRMATION = "DELETE_ALL_SMARTCARE_SKILLS"

# Foreign-key dependants must appear before their parents. This list contains
# application data only; the SQLite schema and migration metadata are retained.
ALL_RUNTIME_TABLES_DELETE_ORDER = (
    "episode_evaluations",
    "replay_results",
    "strategy_versions",
    "strategy_candidates",
    "agent_episodes",
    "tool_calls",
    "agent_runs",
    "messages",
    "sessions",
    "capability_build_events",
    "capability_usage",
    "capability_state",
    "scheduled_events",
    "dynamic_capabilities",
    "capability_jobs",
    "notification_deliveries",
    "notifications",
    "care_log",
    "reminders",
    "lifestyle_events",
    "checkups",
    "medications",
    "health_measurements",
    "health_facts",
    "health_profile",
)

# Test-service restarts can reset learned capabilities without discarding
# conversations, health records, durable memory, episodes, or strategies.
SKILL_RUNTIME_TABLES_DELETE_ORDER = (
    "capability_build_events",
    "capability_usage",
    "capability_state",
    "scheduled_events",
    "dynamic_capabilities",
    "capability_jobs",
    "reminders",
)
SKILL_NOTIFICATION_EVENT_TYPES = (
    "capability_created",
    "capability_creation_failed",
    "scheduled_reminder",
    "scheduled_reminder_failed",
    "reminder_schedule_failed",
)


def _table_names(connection: sqlite3.Connection) -> set[str]:
    return {
        str(row[0])
        for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }


def runtime_data_counts(connection: sqlite3.Connection) -> dict[str, int]:
    tables = _table_names(connection)
    return {
        table: int(connection.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0])
        for table in ALL_RUNTIME_TABLES_DELETE_ORDER
        if table in tables
    }


def skill_runtime_data_counts(connection: sqlite3.Connection) -> dict[str, int]:
    tables = _table_names(connection)
    counts = {
        table: int(connection.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0])
        for table in SKILL_RUNTIME_TABLES_DELETE_ORDER
        if table in tables
    }
    if "notifications" in tables:
        placeholders = ",".join("?" for _ in SKILL_NOTIFICATION_EVENT_TYPES)
        counts["skill_notifications"] = int(connection.execute(
            f"SELECT COUNT(*) FROM notifications WHERE event_type IN ({placeholders})",
            SKILL_NOTIFICATION_EVENT_TYPES,
        ).fetchone()[0])
        if "notification_deliveries" in tables:
            counts["skill_notification_deliveries"] = int(connection.execute(
                "SELECT COUNT(*) FROM notification_deliveries WHERE notification_id IN "
                f"(SELECT id FROM notifications WHERE event_type IN ({placeholders}))",
                SKILL_NOTIFICATION_EVENT_TYPES,
            ).fetchone()[0])
    return counts


def _backup_database(source: sqlite3.Connection, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        raise RuntimeError(f"备份文件已存在，拒绝覆盖：{target}")
    destination = sqlite3.connect(target)
    try:
        source.backup(destination)
    finally:
        destination.close()


def backup_and_clear_runtime_data(database: Path, backup: Path) -> dict[str, Any]:
    resolved_database = database.resolve(strict=True)
    if resolved_database.suffix.lower() != ".db" or not resolved_database.is_file():
        raise RuntimeError(f"目标不是SQLite数据库文件：{resolved_database}")
    resolved_backup = backup.resolve(strict=False)
    if resolved_backup == resolved_database:
        raise RuntimeError("备份文件不能与原数据库相同")

    connection = sqlite3.connect(resolved_database, timeout=10)
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        before = runtime_data_counts(connection)
        _backup_database(connection, resolved_backup)
        connection.execute("BEGIN IMMEDIATE")
        try:
            for table in ALL_RUNTIME_TABLES_DELETE_ORDER:
                if table in before:
                    connection.execute(f'DELETE FROM "{table}"')
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        after = runtime_data_counts(connection)
        return {
            "database": str(resolved_database),
            "backup": str(resolved_backup),
            "before": before,
            "after": after,
            "rows_cleared": sum(before.values()) - sum(after.values()),
        }
    finally:
        connection.close()


def prepare_fresh_dashboard_database(
    root: Path,
    database: Path,
    backup_root: Path | None = None,
) -> dict[str, Any]:
    resolved_root = root.resolve(strict=True)
    candidate = database if database.is_absolute() else resolved_root / database
    resolved_parent = candidate.parent.resolve(strict=True)
    resolved_database = resolved_parent / candidate.name
    if not resolved_database.is_relative_to(resolved_root):
        raise RuntimeError(f"数据库超出项目范围：{resolved_database}")
    if resolved_database.suffix.lower() != ".db":
        raise RuntimeError(f"目标不是.db数据库：{resolved_database}")
    if not resolved_database.exists():
        return {
            "database": str(resolved_database),
            "backup": None,
            "before": {},
            "after": {},
            "rows_cleared": 0,
        }

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    base = backup_root or resolved_root / "test_artifacts" / "full_reset_backup" / timestamp
    resolved_backup_root = base.resolve(strict=False)
    if not resolved_backup_root.is_relative_to(resolved_root):
        raise RuntimeError(f"备份目录超出项目范围：{resolved_backup_root}")
    backup = resolved_backup_root / resolved_database.relative_to(resolved_root)
    return backup_and_clear_runtime_data(resolved_database, backup)


def clear_skill_runtime_data(database: Path) -> dict[str, Any]:
    resolved_database = database.resolve(strict=True)
    if resolved_database.suffix.lower() != ".db" or not resolved_database.is_file():
        raise RuntimeError(f"目标不是SQLite数据库文件：{resolved_database}")

    connection = sqlite3.connect(resolved_database, timeout=10)
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        before = skill_runtime_data_counts(connection)
        tables = _table_names(connection)
        connection.execute("BEGIN IMMEDIATE")
        try:
            if "notifications" in tables:
                placeholders = ",".join("?" for _ in SKILL_NOTIFICATION_EVENT_TYPES)
                if "notification_deliveries" in tables:
                    connection.execute(
                        "DELETE FROM notification_deliveries WHERE notification_id IN "
                        f"(SELECT id FROM notifications WHERE event_type IN ({placeholders}))",
                        SKILL_NOTIFICATION_EVENT_TYPES,
                    )
                connection.execute(
                    f"DELETE FROM notifications WHERE event_type IN ({placeholders})",
                    SKILL_NOTIFICATION_EVENT_TYPES,
                )
            for table in SKILL_RUNTIME_TABLES_DELETE_ORDER:
                if table in tables:
                    connection.execute(f'DELETE FROM "{table}"')
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        after = skill_runtime_data_counts(connection)
        return {
            "database": str(resolved_database),
            "before": before,
            "after": after,
            "rows_cleared": sum(before.values()) - sum(after.values()),
        }
    finally:
        connection.close()


def prepare_skill_reset_database(root: Path, database: Path) -> dict[str, Any]:
    resolved_root = root.resolve(strict=True)
    candidate = database if database.is_absolute() else resolved_root / database
    resolved_parent = candidate.parent.resolve(strict=True)
    resolved_database = resolved_parent / candidate.name
    if not resolved_database.is_relative_to(resolved_root):
        raise RuntimeError(f"数据库超出项目范围：{resolved_database}")
    if resolved_database.suffix.lower() != ".db":
        raise RuntimeError(f"目标不是.db数据库：{resolved_database}")
    if not resolved_database.exists():
        return {
            "database": str(resolved_database),
            "before": {},
            "after": {},
            "rows_cleared": 0,
        }
    return clear_skill_runtime_data(resolved_database)
