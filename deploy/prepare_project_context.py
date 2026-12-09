"""Preflight and additive migration; never called implicitly by the build.

Run only against an explicitly selected DB. Migration requires a reviewed schema
fingerprint, an approval reference and a new consistent backup. No data rollback
or service restart is automated here.
"""
from __future__ import annotations

import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
TABLES = (
    "project_contexts", "project_context_revisions", "project_context_read_grants",
    "project_context_audit_events", "project_context_withdrawn_sources",
)
SCHEMA_QUERY = "SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY type,name"


def schema_digest(rows):
    canonical = json.dumps([tuple(row) for row in rows], separators=(",", ":")).encode()
    return hashlib.sha256(canonical).hexdigest()


def schema_state(database_path):
    path = Path(database_path)
    if not path.is_absolute() or path.is_symlink() or not path.is_file():
        raise ValueError("EXISTING_ABSOLUTE_DATABASE_REQUIRED")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("PRAGMA query_only=ON")
        rows = db.execute(SCHEMA_QUERY).fetchall()
        tables = {r[1] for r in rows if r[0] == "table"}
        if not {"users", "robots", "proposed_memories", "memory_items"} <= tables:
            raise ValueError("CANONICAL_MEMORY_SCHEMA_REQUIRED")
        if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise ValueError("DATABASE_INTEGRITY_FAILED")
    return {"database_path": str(path), "schema_sha256": schema_digest(rows),
            "new_tables_present": sorted(name for name in tables if name.startswith("project_context")),
            "memory_rows_read": False}


def migrate(database_path, expected_schema_hash, backup_directory, approval_ref):
    before = schema_state(database_path)
    if before["schema_sha256"] != expected_schema_hash or before["new_tables_present"]:
        raise ValueError("SCHEMA_CHANGED")
    if not isinstance(approval_ref, str) or not approval_ref.strip():
        raise ValueError("OPERATOR_VERIFIED_APPROVAL_REFERENCE_REQUIRED")
    backup_dir = Path(backup_directory)
    if not backup_dir.is_absolute() or backup_dir.is_symlink():
        raise ValueError("ABSOLUTE_BACKUP_DIRECTORY_REQUIRED")
    backup_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    if backup_dir.stat().st_mode & 0o077:
        raise ValueError("PRIVATE_BACKUP_DIRECTORY_REQUIRED")
    backup = backup_dir / ("roboticxs-before-context-" + str(time.time_ns()) + ".sqlite")
    fd = os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.close(fd)
    sys.path.insert(0, str(ROOT))
    from sqlalchemy import create_engine
    from app.memory_recall_contract import FTS_SQL
    from app.models import Base
    engine = create_engine("sqlite:///" + str(Path(database_path)), future=True)
    try:
        with engine.begin() as conn:
            conn.exec_driver_sql("BEGIN IMMEDIATE")
            if schema_digest(conn.exec_driver_sql(SCHEMA_QUERY).fetchall()) != expected_schema_hash:
                raise ValueError("SCHEMA_CHANGED")
            with closing(sqlite3.connect(Path(database_path).as_uri() + "?mode=ro", uri=True)) as source, \
                    closing(sqlite3.connect(backup)) as dest:
                source.backup(dest)
            if schema_state(backup)["schema_sha256"] != expected_schema_hash:
                raise ValueError("BACKUP_SCHEMA_MISMATCH")
            with backup.open("rb") as file:
                os.fsync(file.fileno())
            fd = os.open(backup_dir, os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
            Base.metadata.create_all(conn, tables=[Base.metadata.tables[name] for name in TABLES])
            conn.exec_driver_sql(FTS_SQL)
    finally:
        engine.dispose()
    return {"status": "additive_migration_complete", "before": before,
            "after": schema_state(database_path), "backup_path": str(backup),
            "backup_sha256": hashlib.sha256(backup.read_bytes()).hexdigest(),
            "existing_memory_rows_modified": False, "services_changed": False}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    pre = sub.add_parser("preflight")
    pre.add_argument("--database-path", required=True)
    change = sub.add_parser("migrate")
    for name in ("database-path", "expected-schema-hash", "backup-directory", "approval-ref"):
        change.add_argument("--" + name, required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == 'preflight':
            result = schema_state(args.database_path)
        else:
            result = migrate(args.database_path, args.expected_schema_hash, args.backup_directory, args.approval_ref)
        print(json.dumps(result, indent=2))
        return 0
    except Exception:
        print(json.dumps({"error": "ACTIVATION_CHECK_FAILED"}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
