from __future__ import annotations

import argparse
import json
import re
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any


CONFIRMATION = "DELETE_USER_CONVERSATION"
USER_ID_RE = re.compile(r"[\w.-]{1,64}", re.UNICODE)


def _resolve_database(root: Path, database: Path) -> Path:
    resolved_root = root.resolve(strict=True)
    candidate = database if database.is_absolute() else resolved_root / database
    resolved = candidate.resolve(strict=True)
    if not resolved.is_relative_to(resolved_root):
        raise RuntimeError(f"数据库超出项目范围：{resolved}")
    if resolved.suffix.lower() != ".db" or not resolved.is_file():
        raise RuntimeError(f"目标不是SQLite数据库文件：{resolved}")
    return resolved


def _tables(connection: sqlite3.Connection) -> set[str]:
    return {
        str(row[0])
        for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }


def _counts(connection: sqlite3.Connection, user_id: str) -> dict[str, int]:
    tables = _tables(connection)
    queries = {
        "sessions": "SELECT COUNT(*) FROM sessions WHERE user_id = ?",
        "messages": "SELECT COUNT(*) FROM messages WHERE session_id IN (SELECT id FROM sessions WHERE user_id = ?)",
        "agent_runs": "SELECT COUNT(*) FROM agent_runs WHERE user_id = ?",
        "tool_calls": "SELECT COUNT(*) FROM tool_calls WHERE run_id IN (SELECT id FROM agent_runs WHERE user_id = ?)",
        "agent_episodes": "SELECT COUNT(*) FROM agent_episodes WHERE run_id IN (SELECT id FROM agent_runs WHERE user_id = ?)",
        "episode_evaluations": (
            "SELECT COUNT(*) FROM episode_evaluations WHERE episode_id IN "
            "(SELECT e.id FROM agent_episodes e JOIN agent_runs r ON r.id = e.run_id WHERE r.user_id = ?)"
        ),
    }
    return {
        table: int(connection.execute(query, (user_id,)).fetchone()[0])
        for table, query in queries.items()
        if table in tables
    }


def _backup_database(source: sqlite3.Connection, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    destination = sqlite3.connect(target)
    try:
        source.backup(destination)
    finally:
        destination.close()


def audit_or_clear(
    root: Path,
    database: Path,
    user_id: str,
    clear: bool,
    backup_root: Path | None = None,
) -> dict[str, Any]:
    if not USER_ID_RE.fullmatch(user_id):
        raise RuntimeError("user_id格式无效")
    resolved_root = root.resolve(strict=True)
    resolved_database = _resolve_database(resolved_root, database)
    connection = sqlite3.connect(resolved_database, timeout=10)
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        before = _counts(connection, user_id)
        backup_path: Path | None = None
        if clear and sum(before.values()) > 0:
            if backup_root is None:
                raise RuntimeError("清理模式必须提供备份目录")
            backup_path = backup_root / resolved_database.relative_to(resolved_root)
            _backup_database(connection, backup_path)
            connection.execute("BEGIN IMMEDIATE")
            try:
                connection.execute(
                    "DELETE FROM episode_evaluations WHERE episode_id IN "
                    "(SELECT e.id FROM agent_episodes e JOIN agent_runs r ON r.id = e.run_id WHERE r.user_id = ?)",
                    (user_id,),
                )
                connection.execute(
                    "DELETE FROM agent_episodes WHERE run_id IN (SELECT id FROM agent_runs WHERE user_id = ?)",
                    (user_id,),
                )
                connection.execute(
                    "DELETE FROM tool_calls WHERE run_id IN (SELECT id FROM agent_runs WHERE user_id = ?)",
                    (user_id,),
                )
                connection.execute("DELETE FROM agent_runs WHERE user_id = ?", (user_id,))
                connection.execute(
                    "DELETE FROM messages WHERE session_id IN (SELECT id FROM sessions WHERE user_id = ?)",
                    (user_id,),
                )
                connection.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        return {
            "database": str(resolved_database.relative_to(resolved_root)),
            "user_id": user_id,
            "mode": "clear" if clear else "audit",
            "before": before,
            "after": _counts(connection, user_id),
            "backup": str(backup_path) if backup_path else None,
        }
    finally:
        connection.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="审计或备份后清除指定用户的会话与运行审计")
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--user-id", required=True)
    parser.add_argument("--clear", action="store_true")
    parser.add_argument("--confirm", default="")
    args = parser.parse_args()
    if args.clear and args.confirm != CONFIRMATION:
        parser.error(f"清理模式必须提供 --confirm {CONFIRMATION}")
    backup_root = None
    if args.clear:
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        backup_root = args.root.resolve() / "test_artifacts" / "conversation_reset_backup" / timestamp
    result = audit_or_clear(args.root, args.database, args.user_id, args.clear, backup_root)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
