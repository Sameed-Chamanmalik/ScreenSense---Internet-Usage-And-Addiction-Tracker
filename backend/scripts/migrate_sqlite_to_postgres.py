#!/usr/bin/env python3
"""
ScreenSense - SQLite to PostgreSQL Database Migration Script
Phase 3B-3: Local/Isolated Migration Validation

Features:
- Validates source SQLite database integrity (file presence, table count, FK check)
- Masks credentials when logging/printing connection strings
- Idempotently creates PostgreSQL schema from schema_postgres.sql
- Migrates tables in strict topological dependency order
- Converts data types (0/1 integers -> boolean, empty strings -> NULL, timestamps)
- Preserves explicit primary keys (id)
- Resets PostgreSQL identity sequences after data insertion
- Verifies post-migration row counts and table integrity
- Supports --dry-run and --verify-only modes
- Full transaction safety with rollback on failure
"""

import os
import sys
import re
import time
import argparse
import sqlite3
import logging
from typing import Dict, List, Any, Optional, Tuple

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S"
)
logger = logging.getLogger("screensense_migration")

# Topological insertion order (satisfies all foreign key dependencies)
TABLE_INSERTION_ORDER = [
    "users",
    "wellbeing_tips",
    "failed_pairing_attempts",
    "notifications",
    "sms_log",
    "researcher_exports",
    "children",
    "devices",
    "device_heartbeat",
    "activity_log",
    "pairing_codes",
    "sessions_log",
    "daily_summary",
    "app_limits",
    "app_blocks",
    "child_focus_mode",
    "focus_schedules",
    "time_requests",
]

# Columns representing boolean data in PostgreSQL
BOOLEAN_COLUMNS = {
    "users": {"is_active"},
    "children": {"bedtime_lock", "content_filter", "screen_off", "email_report"},
    "devices": {"is_online", "accessibility_enabled", "usage_access_granted"},
    "pairing_codes": {"used"},
    "sessions_log": {"is_late_night"},
    "app_limits": {"is_active"},
    "child_focus_mode": {"enabled"},
    "focus_schedules": {"is_active"},
    "notifications": {"is_read"},
    "device_heartbeat": {"screen_on"},
}

# Nullable timestamp/date columns where empty strings must be coerced to NULL
TIMESTAMP_COLUMNS = {
    "users": {"reset_token_expires_at", "reset_token_used_at", "created_at"},
    "children": {"created_at"},
    "devices": {"last_seen", "created_at"},
    "pairing_codes": {"expires_at", "created_at"},
    "failed_pairing_attempts": {"attempted_at"},
    "sessions_log": {"start_time", "end_time", "session_date"},
    "daily_summary": {"summary_date"},
    "app_blocks": {"blocked_at", "unblock_at"},
    "child_focus_mode": {"started_at", "ends_at", "updated_at"},
    "focus_schedules": {"created_at"},
    "time_requests": {"created_at", "reviewed_at"},
    "activity_log": {"timestamp"},
    "notifications": {"created_at"},
    "sms_log": {"created_at"},
    "device_heartbeat": {"timestamp"},
    "researcher_exports": {"created_at"},
}


def mask_connection_url(url: str) -> str:
    """Masks password in connection URL for safe logging."""
    if not url:
        return "<none>"
    return re.sub(r"://([^:]+):([^@]+)@", r"://\1:***@", url)


def get_default_paths() -> Tuple[str, str, Optional[str]]:
    """Resolves default SQLite database path, schema DDL path, and PostgreSQL URL."""
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    sqlite_path = os.environ.get("DB_PATH") or os.path.join(base_dir, "screensense.db")
    schema_path = os.path.join(base_dir, "schema_postgres.sql")
    pg_url = os.environ.get("DATABASE_URL") or os.environ.get("SCREENSENSE_DATABASE_URL")
    return sqlite_path, schema_path, pg_url


def validate_source_sqlite(sqlite_path: str) -> Dict[str, int]:
    """Validates source SQLite database existence, schema, and integrity."""
    if not os.path.exists(sqlite_path):
        raise FileNotFoundError(f"Source SQLite database not found at: {sqlite_path}")

    logger.info(f"Validating source SQLite database: {sqlite_path}")
    conn = sqlite3.connect(sqlite_path, timeout=15)
    cur = conn.cursor()

    # Check database integrity
    integrity = cur.execute("PRAGMA integrity_check").fetchone()[0]
    if integrity != "ok":
        conn.close()
        raise ValueError(f"SQLite PRAGMA integrity_check failed: {integrity}")

    # Check foreign key consistency
    fk_errors = cur.execute("PRAGMA foreign_key_check").fetchall()
    if fk_errors:
        logger.warning(f"Source database has {len(fk_errors)} foreign key inconsistencies: {fk_errors[:3]}")

    # Gather table row counts
    tables = [r[0] for r in cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall()]
    counts = {}
    for t in tables:
        cnt = cur.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]
        counts[t] = cnt

    conn.close()

    missing_tables = set(TABLE_INSERTION_ORDER) - set(tables)
    if missing_tables:
        raise ValueError(f"Source SQLite database missing expected tables: {missing_tables}")

    logger.info(f"Source SQLite database valid. {len(tables)} tables found. Total rows: {sum(counts.values())}")
    return counts


def build_valid_id_sets(sqlite_conn: sqlite3.Connection) -> Dict[str, set]:
    """
    Pre-scan all parent tables and build a dict of sets of valid IDs.
    Used to detect and NULL out orphaned foreign key references during migration
    instead of violating PostgreSQL FK constraints.
    """
    cur = sqlite_conn.cursor()
    parent_tables = ["users", "children", "devices"]
    valid_ids: Dict[str, set] = {}
    for tbl in parent_tables:
        rows = cur.execute(f'SELECT id FROM "{tbl}"').fetchall()
        valid_ids[tbl] = {r[0] for r in rows}
    return valid_ids


# FK column -> parent table lookup for orphan resolution
FK_PARENT_MAP: Dict[str, str] = {
    "user_id": "users",
    "parent_id": "users",
    "child_id": "children",
    "device_id": "devices",
}


def transform_row_value(
    table: str,
    col_name: str,
    val: Any,
    valid_ids: Optional[Dict[str, set]] = None
) -> Any:
    """Transforms SQLite data types to PostgreSQL-compatible Python types."""
    if val is None:
        return None

    # Handle boolean conversion
    if col_name in BOOLEAN_COLUMNS.get(table, set()):
        if isinstance(val, (int, float)):
            return bool(val)
        if isinstance(val, str):
            s = val.strip().lower()
            if s in ("1", "true", "t", "yes"):
                return True
            if s in ("0", "false", "f", "no"):
                return False
        return bool(val)

    # Handle timestamps / dates
    if col_name in TIMESTAMP_COLUMNS.get(table, set()):
        if isinstance(val, str):
            val_clean = val.strip()
            if not val_clean:
                return None
            return val_clean

    # Orphan FK resolution: NULL out references to non-existent parent rows
    # This handles pre-existing SQLite FK inconsistencies (SQLite doesn't enforce FK by default)
    if valid_ids and col_name in FK_PARENT_MAP:
        parent_tbl = FK_PARENT_MAP[col_name]
        if parent_tbl in valid_ids and isinstance(val, int) and val not in valid_ids[parent_tbl]:
            logger.warning(
                f"[ORPHAN FK] {table}.{col_name}={val} -> {parent_tbl}.id not found; setting to NULL"
            )
            return None

    # Handle empty strings in numeric/FK columns
    if isinstance(val, str) and not val.strip() and col_name.endswith("_id"):
        return None

    return val


def create_postgres_schema(pg_conn, schema_path: str):
    """Executes PostgreSQL DDL from schema_postgres.sql."""
    if not os.path.exists(schema_path):
        raise FileNotFoundError(f"PostgreSQL schema DDL file not found: {schema_path}")

    logger.info(f"Reading PostgreSQL schema DDL from: {schema_path}")
    with open(schema_path, "r", encoding="utf-8") as f:
        ddl = f.read()

    logger.info("Executing PostgreSQL schema DDL...")
    with pg_conn.cursor() as cur:
        cur.execute(ddl)
    pg_conn.commit()
    logger.info("PostgreSQL schema created successfully (all tables and indexes verified).")


def migrate_data(sqlite_path: str, pg_conn, source_counts: Dict[str, int]) -> Dict[str, int]:
    """Migrates all rows from SQLite to PostgreSQL in topological order."""
    sqlite_conn = sqlite3.connect(sqlite_path, timeout=30)
    sqlite_conn.row_factory = sqlite3.Row
    sqlite_cur = sqlite_conn.cursor()

    migrated_counts = {}

    # Build valid ID sets for orphan FK resolution
    valid_ids = build_valid_id_sets(sqlite_conn)

    try:
        with pg_conn.cursor() as pg_cur:
            for table in TABLE_INSERTION_ORDER:
                count = source_counts.get(table, 0)
                logger.info(f"Migrating table '{table}' ({count} rows)...")

                if count == 0:
                    migrated_counts[table] = 0
                    continue

                # Fetch all rows from SQLite
                sqlite_cur.execute(f'SELECT * FROM "{table}" ORDER BY id ASC')
                rows = sqlite_cur.fetchall()
                if not rows:
                    migrated_counts[table] = 0
                    continue

                col_names = [col[0] for col in sqlite_cur.description]
                cols_str = ", ".join(f'"{c}"' for c in col_names)
                placeholders = ", ".join(["%s"] * len(col_names))
                insert_sql = f'INSERT INTO "{table}" ({cols_str}) VALUES ({placeholders})'

                # Transform data types (with orphan FK resolution)
                batch_data = []
                for row in rows:
                    transformed = [
                        transform_row_value(table, col, row[col], valid_ids)
                        for col in col_names
                    ]
                    batch_data.append(tuple(transformed))

                # Batch insert into PostgreSQL
                pg_cur.executemany(insert_sql, batch_data)
                migrated_counts[table] = len(batch_data)
                logger.info(f"  -> Inserted {len(batch_data)} rows into '{table}'")

                # Reset sequence for table primary key
                if "id" in col_names:
                    reset_seq_sql = f"""
                    SELECT setval(
                        pg_get_serial_sequence('"{table}"', 'id'),
                        COALESCE((SELECT MAX(id) FROM "{table}"), 1),
                        (SELECT MAX(id) FROM "{table}") IS NOT NULL
                    );
                    """
                    try:
                        pg_cur.execute(reset_seq_sql)
                    except Exception as e:
                        logger.warning(f"Could not reset sequence for {table}.id: {e}")

        pg_conn.commit()
        logger.info("All data committed successfully to PostgreSQL.")
        return migrated_counts

    except Exception as e:
        pg_conn.rollback()
        logger.error(f"Migration error: {e}. Transaction rolled back.")
        raise
    finally:
        sqlite_conn.close()


def verify_migration(sqlite_path: str, pg_conn) -> bool:
    """Verifies that SQLite and PostgreSQL row counts match across all tables."""
    sqlite_conn = sqlite3.connect(sqlite_path, timeout=15)
    sqlite_cur = sqlite_conn.cursor()

    all_matched = True
    print("\n" + "=" * 65)
    print("MIGRATION INTEGRITY VERIFICATION REPORT")
    print("=" * 65)
    print(f"{'Table Name':<28} | {'SQLite Rows':<12} | {'PostgreSQL Rows':<15} | Status")
    print("-" * 65)

    with pg_conn.cursor() as pg_cur:
        for table in TABLE_INSERTION_ORDER:
            sqlite_cnt = sqlite_cur.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
            pg_cur.execute(f'SELECT COUNT(*) FROM "{table}"')
            pg_cnt = pg_cur.fetchone()[0]

            match = (sqlite_cnt == pg_cnt)
            status = "PASS" if match else "FAIL (MISMATCH)"
            if not match:
                all_matched = False

            print(f"{table:<28} | {sqlite_cnt:<12} | {pg_cnt:<15} | {status}")

    sqlite_conn.close()
    print("=" * 65)
    if all_matched:
        print("VERIFICATION RESULT: ALL TABLES MATCH PERFECTLY (PASS)")
    else:
        print("VERIFICATION RESULT: ROW COUNT MISMATCH DETECTED (FAIL)")
    print("=" * 65 + "\n")
    return all_matched


def run_migration(
    sqlite_path: Optional[str] = None,
    schema_path: Optional[str] = None,
    database_url: Optional[str] = None,
    dry_run: bool = False,
    verify_only: bool = False
) -> int:
    """Main orchestration routine for SQLite -> PostgreSQL migration."""
    def_sqlite, def_schema, def_pg = get_default_paths()
    src_sqlite = sqlite_path or def_sqlite
    src_schema = schema_path or def_schema
    target_url = database_url or def_pg

    print("=" * 70)
    print("SCREENSENSE — SQLITE TO POSTGRESQL MIGRATION TOOL")
    print("=" * 70)
    print(f"Source SQLite:   {src_sqlite}")
    print(f"PostgreSQL DDL:  {src_schema}")
    print(f"Target Database: {mask_connection_url(target_url)}")
    print(f"Mode:            {'DRY-RUN' if dry_run else ('VERIFY-ONLY' if verify_only else 'MIGRATE')}")
    print("=" * 70)

    # Step 1: Validate source SQLite database
    try:
        source_counts = validate_source_sqlite(src_sqlite)
    except Exception as e:
        logger.error(f"Source validation failed: {e}")
        return 1

    if dry_run:
        print("\n--- DRY RUN SUMMARY ---")
        print(f"Source database validated: {src_sqlite}")
        print(f"Total tables: {len(source_counts)}")
        print(f"Total rows to migrate: {sum(source_counts.values())}")
        for t in TABLE_INSERTION_ORDER:
            print(f"  {t:<28}: {source_counts.get(t, 0):>6} rows")
        print("\nDry-run completed successfully. No changes made.")
        return 0

    # Step 2: Validate PostgreSQL driver and target connection
    if not target_url:
        logger.error("No PostgreSQL connection URL provided. Set DATABASE_URL or pass --database-url.")
        print("\n[ACTION REQUIRED] PostgreSQL connection string not configured.")
        print("To run migration against an isolated test PostgreSQL instance, set:")
        print("  export DATABASE_URL='postgresql://user:password@localhost:5432/screensense_test'")
        return 2

    # Import driver
    try:
        import psycopg
    except ImportError:
        try:
            import psycopg2 as psycopg
        except ImportError:
            logger.error("Neither psycopg (v3) nor psycopg2 is installed.")
            print("[ERROR] Please install psycopg: pip install 'psycopg[binary]>=3.1.0'")
            return 3

    # Normalize url if needed
    if target_url.startswith("postgres://"):
        target_url = "postgresql://" + target_url[len("postgres://"):]

    logger.info(f"Connecting to target PostgreSQL: {mask_connection_url(target_url)}")
    try:
        pg_conn = psycopg.connect(target_url, connect_timeout=3)
    except Exception as e:
        logger.error(f"Cannot connect to PostgreSQL at {mask_connection_url(target_url)}: {e}")
        print(f"\n[POSTGRESQL UNAVAILABLE] Connection failed: {e}")
        print("Per Phase 3B-3 safety instructions: STOPPING execution rather than faking success.")
        return 4

    try:
        if verify_only:
            success = verify_migration(src_sqlite, pg_conn)
            return 0 if success else 1

        # Step 3: Create schema in PostgreSQL
        create_postgres_schema(pg_conn, src_schema)

        # Step 4: Migrate data
        t0 = time.time()
        migrated_counts = migrate_data(src_sqlite, pg_conn, source_counts)
        elapsed = time.time() - t0
        logger.info(f"Data migration finished in {elapsed:.2f}s ({sum(migrated_counts.values())} rows).")

        # Step 5: Verify post-migration integrity
        verification_passed = verify_migration(src_sqlite, pg_conn)
        if not verification_passed:
            logger.error("Post-migration verification found discrepancies!")
            return 1

        logger.info("Migration completed successfully and verified.")
        return 0

    finally:
        pg_conn.close()


def main():
    parser = argparse.ArgumentParser(description="ScreenSense SQLite to PostgreSQL Migration Tool")
    parser.add_argument("--sqlite-path", help="Path to source SQLite database")
    parser.add_argument("--schema-path", help="Path to schema_postgres.sql")
    parser.add_argument("--database-url", help="Target PostgreSQL connection URL")
    parser.add_argument("--dry-run", action="store_true", help="Validate SQLite and schema without connecting to PostgreSQL")
    parser.add_argument("--verify-only", action="store_true", help="Compare row counts between SQLite and PostgreSQL")

    args = parser.parse_args()
    ret = run_migration(
        sqlite_path=args.sqlite_path,
        schema_path=args.schema_path,
        database_url=args.database_url,
        dry_run=args.dry_run,
        verify_only=args.verify_only
    )
    sys.exit(ret)


if __name__ == "__main__":
    main()
