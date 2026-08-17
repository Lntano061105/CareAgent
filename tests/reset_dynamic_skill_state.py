from __future__ import annotations

import argparse
import json
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any


SKILL_TABLES_DELETE_ORDER = (
    "capability_build_events",
    "capability_usage",
    "capability_state",
    "scheduled_events",
    "dynamic_capabilities",
    "capability_jobs",
)
CONFIRMATION = "DELETE_DYNAMIC_SKILLS"


def _database_paths(root: Path, database: Path | None = None) -> list[Path]:
    if database is not None:
        candidate = database if database.is_absolute() else root / database
        resolved = candidate.resolve(strict=True)
        if not resolved.is_relative_to(root):
            raise RuntimeError(f"数据库超出项目范围：{resolved}")
        if resolved.suffix.lower() != ".db" or not resolved.is_file():
            raise RuntimeError(f"目标不是SQLite数据库文件：{resolved}")
        return [resolved]
    return sorted(
        path
        for path in root.rglob("*.db")
        if "skill_reset_backup" not in path.parts and path.is_file()
    )


def _counts(connection: sqlite3.Connection) -> dict[str, int]:
    tables = {
        str(row[0])
        for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }
    return {
        table: int(connection.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0])
        for table in SKILL_TABLES_DELETE_ORDER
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
    clear: bool,
    backup_root: Path | None = None,
    database: Path | None = None,
) -> dict[str, Any]:
    resolved_root = root.resolve(strict=True)
    results: list[dict[str, Any]] = []
    for database_path in _database_paths(resolved_root, database):
        resolved_database = database_path.resolve(strict=True)
        if not resolved_database.is_relative_to(resolved_root):
            raise RuntimeError(f"数据库超出项目范围：{resolved_database}")
        connection = sqlite3.connect(resolved_database)
        try:
            before = _counts(connection)
            result: dict[str, Any] = {
                "database": str(resolved_database.relative_to(resolved_root)),
                "before": before,
                "cleared": False,
                "backup": None,
            }
            if clear and sum(before.values()) > 0:
                if backup_root is None:
                    raise RuntimeError("清理模式必须提供备份目录")
                backup_path = backup_root / resolved_database.relative_to(resolved_root)
                _backup_database(connection, backup_path)
                connection.execute("BEGIN IMMEDIATE")
                try:
                    for table in SKILL_TABLES_DELETE_ORDER:
                        if table in before:
                            connection.execute(f'DELETE FROM "{table}"')
                    connection.commit()
                except Exception:
                    connection.rollback()
                    raise
                result["cleared"] = True
                result["backup"] = str(backup_path)
            result["after"] = _counts(connection)
            results.append(result)
        finally:
            connection.close()
    return {
        "root": str(resolved_root),
        "mode": "clear" if clear else "audit",
        "databases_scanned": len(results),
        "databases": results,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="审计或备份后清空SmartCare动态技能状态")
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--database", type=Path, help="只审计或清理根目录内的指定数据库")
    parser.add_argument("--clear", action="store_true")
    parser.add_argument("--confirm", default="")
    args = parser.parse_args()
    if args.clear and args.confirm != CONFIRMATION:
        parser.error(f"清理模式必须提供 --confirm {CONFIRMATION}")
    backup_root = None
    if args.clear:
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        backup_root = args.root.resolve() / "test_artifacts" / "skill_reset_backup" / timestamp
    result = audit_or_clear(args.root, args.clear, backup_root, args.database)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
