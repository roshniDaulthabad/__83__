"""SQLite-to-MongoDB Atlas schema mapping, idempotent migration, and parity verification for KAVACH."""
from __future__ import annotations

import argparse
from contextlib import closing
from pathlib import Path
import sqlite3
from typing import Any

from dotenv import load_dotenv

BACKEND_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = BACKEND_DIR.parent
DEFAULT_SQLITE_DB = BACKEND_DIR / "data" / "aaroh_ops.db"

# Canonical primary key / unique key per SQLite table for idempotent MongoDB upserts
TABLE_COLLECTION_SPECS: dict[str, dict[str, Any]] = {
    "users": {"pk": "user_id", "indexes": [[("username", 1)], [("email", 1)]], "unique_indexes": [[("username", 1)], [("email", 1)]]},
    "refresh_tokens": {"pk": "token_id", "indexes": [[("user_id", 1)]], "unique_indexes": [[("token_hash", 1)]]},
    "alerts": {"pk": "alert_id", "indexes": [[("hazard_category", 1), ("alert_status", 1)], [("data_classification", 1), ("is_demo", 1)]]},
    "alert_review_history": {"pk": "id", "indexes": [[("alert_id", 1)]]},
    "incidents": {"pk": "incident_id", "indexes": [[("status", 1), ("hazard_category", 1)], [("state", 1), ("district", 1)]]},
    "incident_history": {"pk": "id", "indexes": [[("incident_id", 1)]]},
    "geographic_regions": {"pk": "region_id", "indexes": [[("state_name", 1)]]},
    "source_registry": {"pk": "source_id", "indexes": [[("config_status", 1)]]},
    "ingestion_runs": {"pk": "run_id", "indexes": [[("source_id", 1), ("started_at", -1)]]},
    "hazard_events": {"pk": "event_id", "indexes": [[("hazard_type", 1), ("data_classification", 1)], [("state", 1), ("district", 1)], [("published_at", -1), ("ingested_at", -1), ("event_id", 1)]], "unique_indexes": [[("dedup_key", 1)]]},
    "hazard_observations": {"pk": "observation_id", "indexes": [[("source_id", 1), ("observed_at", -1)]]},
    "resources": {"pk": "resource_id", "indexes": [[("availability_status", 1), ("state", 1)]]},
    "resource_assignments": {"pk": "id", "indexes": [[("resource_id", 1)], [("incident_id", 1)]]},
    "response_tasks": {"pk": "task_id", "indexes": [[("incident_id", 1), ("status", 1)]]},
    "task_history": {"pk": "id", "indexes": [[("task_id", 1)]]},
    "field_reports": {"pk": "report_id", "indexes": [[("incident_id", 1), ("verification_status", 1)]]},
    "evidence_metadata": {"pk": "evidence_id", "indexes": [[("report_id", 1)], [("incident_id", 1)]]},
    "notifications": {"pk": "notification_id", "indexes": [[("recipient_user_id", 1), ("is_read", 1)], [("recipient_user_id", 1), ("created_at", -1)], [("recipient_role", 1), ("created_at", -1)], [("recipient_department", 1), ("created_at", -1)], [("idempotency_key", 1)]]},
    "notification_preferences": {"pk": "user_id", "indexes": []},
    "notification_deliveries": {"pk": "delivery_id", "indexes": [[("notification_id", 1)], [("idempotency_key", 1)]]},
    "authority_actions": {"pk": "action_id", "indexes": [[("hazard_type", 1), ("implementation_status", 1)]]},
    "authority_action_history": {"pk": "id", "indexes": [[("action_id", 1)], [("id", 1)]]},
    "location_registry": {"pk": "location_id", "indexes": [[("location_type", 1), ("state", 1)]]},
    "model_registry": {"pk": "model_id", "indexes": [[("hazard_type", 1)]]},
    "historical_dataset_versions": {"pk": "dataset_version_id", "indexes": []},
    "historical_hazard_records": {"pk": "record_id", "indexes": [[("hazard_type", 1), ("state", 1)]], "unique_indexes": [[("dedup_key", 1)]]},
    "historical_weather_observations": {"pk": "weather_obs_id", "indexes": [[("location_id", 1), ("observed_date", -1)]]},
    "historical_nwp_forecast_runs": {"pk": "forecast_row_id", "indexes": [[("location_id", 1), ("issue_time_utc", 1), ("valid_time_utc", 1)]]},
    "unresolved_locations_queue": {"pk": "id", "indexes": [[("source_id", 1)]]},
    "scheduler_locks": {"pk": "lock_name", "indexes": []},
    "schema_migrations": {"pk": "version", "indexes": []},
}


def build_migration_plan(sqlite_path: Path | str = DEFAULT_SQLITE_DB) -> dict[str, Any]:
    """Read-only inspection of SQLite tables and row counts for MongoDB migration planning."""
    src = Path(sqlite_path)
    if not src.is_file():
        raise FileNotFoundError(f"SQLite database not found: {src}")

    counts: dict[str, int] = {}
    with closing(sqlite3.connect(f"file:{src.as_posix()}?mode=ro", uri=True)) as conn:
        existing_tables = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        for table in TABLE_COLLECTION_SPECS:
            if table in existing_tables:
                counts[table] = int(conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0])

    return {
        "sqlite_path": str(src),
        "collections_planned": len(counts),
        "total_documents": sum(counts.values()),
        "table_counts": counts,
    }


def migrate_sqlite_to_mongodb(
    sqlite_path: Path | str,
    mongo_uri: str,
    db_name: str = "kavach_ops",
    dry_run: bool = True,
    batch_size: int = 1000,
    mongo_client: Any | None = None,
) -> dict[str, Any]:
    """Migrate SQLite tables into MongoDB Atlas collections idempotently without modifying SQLite."""
    plan = build_migration_plan(sqlite_path)
    if dry_run:
        return {"mode": "dry_run", **plan}

    if not mongo_uri and mongo_client is None:
        raise RuntimeError("KAVACH_MONGODB_URI is required when dry_run=False.")

    try:
        from pymongo.errors import PyMongoError  # type: ignore[import-not-found]
    except ImportError:
        class PyMongoError(Exception):  # type: ignore[no-redef]
            pass

    if mongo_client is None:
        from pymongo import MongoClient, ReplaceOne  # type: ignore[import-not-found]
        try:
            client = MongoClient(mongo_uri, serverSelectionTimeoutMS=15000)
        except PyMongoError as exc:
            raise RuntimeError(
                f"MongoDB connection failed ({type(exc).__name__}). Verify KAVACH_MONGODB_URI, network access, and credentials."
            ) from None
        close_client = True
    else:
        from pymongo import ReplaceOne  # type: ignore[import-not-found]
        client = mongo_client
        close_client = False

    migrated_counts: dict[str, int] = {}
    try:
        try:
            client.admin.command("ping")
        except PyMongoError as exc:
            raise RuntimeError(
                f"MongoDB connection failed ({type(exc).__name__}). Verify KAVACH_MONGODB_URI, network access, and credentials."
            ) from None

        db = client[db_name]
        src = Path(sqlite_path)
        with closing(sqlite3.connect(f"file:{src.as_posix()}?mode=ro", uri=True)) as conn:
            conn.row_factory = sqlite3.Row
            for table, expected_cnt in plan["table_counts"].items():
                spec = TABLE_COLLECTION_SPECS[table]
                pk = spec["pk"]
                coll = db[table]
                try:
                    for idx_fields in spec.get("indexes", []):
                        coll.create_index(idx_fields)
                    for uidx_fields in spec.get("unique_indexes", []):
                        coll.create_index(uidx_fields, unique=True)
                except PyMongoError as exc:
                    raise RuntimeError(
                        f"MongoDB index creation failed on collection '{table}' ({type(exc).__name__})."
                    ) from None

                cur = conn.execute(f'SELECT * FROM "{table}"')
                ops_batch: list[Any] = []
                written = 0
                while True:
                    rows = cur.fetchmany(batch_size)
                    if not rows:
                        break
                    for r in rows:
                        doc = dict(r)
                        doc["_id"] = doc[pk]
                        ops_batch.append(ReplaceOne({"_id": doc["_id"]}, doc, upsert=True))
                    if ops_batch:
                        try:
                            coll.bulk_write(ops_batch, ordered=False)
                        except PyMongoError as exc:
                            raise RuntimeError(
                                f"MongoDB bulk write failed on collection '{table}' ({type(exc).__name__})."
                            ) from None
                        written += len(ops_batch)
                        ops_batch = []
                try:
                    migrated_counts[table] = int(coll.count_documents({}))
                except PyMongoError as exc:
                    raise RuntimeError(
                        f"MongoDB count verification failed on collection '{table}' ({type(exc).__name__})."
                    ) from None
                if migrated_counts[table] < expected_cnt:
                    raise RuntimeError(
                        f"Parity mismatch on '{table}': SQLite={expected_cnt}, Mongo={migrated_counts[table]}"
                    )
    finally:
        if close_client:
            client.close()

    return {
        "mode": "executed",
        "database": db_name,
        "collections_migrated": len(migrated_counts),
        "sqlite_counts": plan["table_counts"],
        "mongo_counts": migrated_counts,
        "parity_verified": plan["table_counts"] == migrated_counts,
    }


def verify_sqlite_schema_alignment(sqlite_path: Path | str = DEFAULT_SQLITE_DB) -> dict[str, Any]:
    """Verify every SQLite table and primary key matches TABLE_COLLECTION_SPECS."""
    src = Path(sqlite_path)
    if not src.is_file():
        raise FileNotFoundError(f"SQLite database not found: {src}")

    mismatches: list[dict[str, Any]] = []
    with closing(sqlite3.connect(f"file:{src.as_posix()}?mode=ro", uri=True)) as conn:
        db_tables = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name != 'sqlite_sequence'"
            ).fetchall()
        }
        missing = sorted(db_tables - set(TABLE_COLLECTION_SPECS))
        for t in sorted(db_tables & set(TABLE_COLLECTION_SPECS)):
            cols = conn.execute(f'PRAGMA table_info("{t}")').fetchall()
            col_names = {c[1] for c in cols}
            spec_pk = TABLE_COLLECTION_SPECS[t]["pk"]
            if spec_pk not in col_names:
                mismatches.append({"table": t, "spec_pk": spec_pk, "reason": "pk_column_missing"})

    return {
        "sqlite_path": str(src),
        "missing_tables": missing,
        "pk_mismatches": mismatches,
        "schema_aligned": (not missing and not mismatches),
    }


if __name__ == "__main__":
    import json
    import os
    load_dotenv(PROJECT_ROOT / ".env", override=False)
    parser = argparse.ArgumentParser(description="Migrate KAVACH SQLite database to MongoDB Atlas.")
    parser.add_argument("--sqlite", default=str(DEFAULT_SQLITE_DB))
    parser.add_argument("--db-name", default=os.getenv("KAVACH_MONGODB_DB", "kavach_ops"))
    parser.add_argument("--execute", action="store_true", help="Perform actual migration (default is dry-run).")
    args = parser.parse_args()

    res = migrate_sqlite_to_mongodb(
        sqlite_path=args.sqlite,
        mongo_uri=os.getenv("KAVACH_MONGODB_URI", "").strip(),
        db_name=args.db_name,
        dry_run=not args.execute,
    )
    print(json.dumps(res, indent=2))
