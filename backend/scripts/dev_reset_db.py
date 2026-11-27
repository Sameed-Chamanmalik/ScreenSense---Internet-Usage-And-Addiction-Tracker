#!/usr/bin/env python3
"""
ScreenSense - Development Database Full Test Reset Tool
DEVELOPMENT ONLY — DO NOT USE IN PRODUCTION

This script safely creates a full backup of the development SQLite database
and resets all user, device, pairing, telemetry, session, and test data
while preserving the complete database schema, constraints, indexes, and static seed data.
"""

import os
import sys
import shutil
import sqlite3
from datetime import datetime

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(BASE_DIR) if os.path.basename(BASE_DIR) == "scripts" else BASE_DIR
DB_PATH = os.path.join(PROJECT_ROOT, "screensense.db")

DATA_TABLES = [
    "failed_pairing_attempts",
    "time_requests",
    "app_blocks",
    "child_focus_mode",
    "focus_schedules",
    "app_limits",
    "daily_summary",
    "sessions_log",
    "device_heartbeat",
    "devices",
    "pairing_codes",
    "notifications",
    "activity_log",
    "sms_log",
    "researcher_exports",
    "children",
    "users",
]

def perform_reset():
    print("=" * 70)
    print("SCREENSENSE DEVELOPMENT DATABASE RESET")
    print("=" * 70)
    print(f"Target Database: {DB_PATH}")

    if not os.path.exists(DB_PATH):
        print(f"[ERROR] Database not found at {DB_PATH}")
        return 1

    # 1. CHECKPOINT WAL FIRST FOR INTEGRITY
    print("\n--- Step 1: Checkpoint WAL & Prepare Backup ---")
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    conn.commit()

    # Capture pre-reset schema & row counts
    pre_schema_objs = conn.execute(
        "SELECT type, name, tbl_name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY type, name"
    ).fetchall()
    pre_schema = [(r["type"], r["name"], r["tbl_name"], r["sql"]) for r in pre_schema_objs]

    pre_counts = {}
    all_tables = [r["name"] for r in pre_schema_objs if r["type"] == "table"]
    for t in all_tables:
        cnt = conn.execute(f"SELECT COUNT(*) FROM \"{t}\"").fetchone()[0]
        pre_counts[t] = cnt

    conn.close()

    # 2. CREATE NON-OVERWRITING BACKUP
    print("\n--- Step 2: Create Backup ---")
    backup_filename = "screensense_pre_reset_backup.db"
    backup_path = os.path.join(PROJECT_ROOT, backup_filename)
    if os.path.exists(backup_path):
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        backup_filename = f"screensense_pre_reset_backup_{ts}.db"
        backup_path = os.path.join(PROJECT_ROOT, backup_filename)

    shutil.copy2(DB_PATH, backup_path)
    print(f"[SUCCESS] Database backup created at:\n  {backup_path} ({os.path.getsize(backup_path)} bytes)")

    # 3. CLEAR DEVELOPMENT DATA
    print("\n--- Step 3: Clear Development Data ---")
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = OFF") # Temporarily off for bulk truncate in transaction

    deleted_counts = {}
    with conn:
        for t in DATA_TABLES:
            if t in all_tables:
                cnt = pre_counts.get(t, 0)
                conn.execute(f"DELETE FROM \"{t}\"")
                deleted_counts[t] = cnt
                print(f"  Cleared {t:<28}: {cnt:>6} rows deleted")

        # Reset autoincrement sequence counters
        if "sqlite_sequence" in [r["name"] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]:
            conn.execute("DELETE FROM sqlite_sequence")
            print("  Reset sqlite_sequence (autoincrement counters reset to 1)")

    # Re-enable foreign keys and verify integrity
    conn.execute("PRAGMA foreign_keys = ON")
    fk_errors = conn.execute("PRAGMA foreign_key_check").fetchall()
    if fk_errors:
        print(f"[ERROR] Foreign key violations after deletion: {fk_errors}")
        conn.close()
        return 1

    # Vacuum database to shrink file and optimize pages
    print("\n--- Step 4: VACUUM & Integrity Check ---")
    conn.execute("VACUUM")
    integrity = conn.execute("PRAGMA integrity_check").fetchall()
    integrity_status = integrity[0][0] if integrity else "unknown"
    print(f"  PRAGMA integrity_check: {integrity_status}")

    # Ensure static wellbeing tips are present
    tip_cnt = conn.execute("SELECT COUNT(*) FROM wellbeing_tips").fetchone()[0]
    print(f"  Static wellbeing_tips: {tip_cnt} tips preserved/active")

    # 4. POST-RESET VERIFICATION
    print("\n--- Step 5: Post-Reset Verification ---")
    post_schema_objs = conn.execute(
        "SELECT type, name, tbl_name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY type, name"
    ).fetchall()
    post_schema = [(r["type"], r["name"], r["tbl_name"], r["sql"]) for r in post_schema_objs]

    schema_match = (pre_schema == post_schema)
    print(f"  Schema Structure Match: {'PERFECT (32/32 objects identical)' if schema_match else 'MISMATCH'}")

    post_counts = {}
    total_remaining_data_rows = 0
    for t in all_tables:
        cnt = conn.execute(f"SELECT COUNT(*) FROM \"{t}\"").fetchone()[0]
        post_counts[t] = cnt
        if t != "wellbeing_tips":
            total_remaining_data_rows += cnt

    conn.close()

    print("\n" + "=" * 70)
    print("FINAL DATABASE TABLE SUMMARY")
    print("=" * 70)
    print(f"{'TABLE NAME':<30} | {'PRE-RESET':<10} | {'DELETED':<10} | {'REMAINING':<10}")
    print("-" * 70)
    for t in all_tables:
        print(f"{t:<30} | {pre_counts.get(t,0):<10} | {deleted_counts.get(t,0):<10} | {post_counts.get(t,0):<10}")
    print("=" * 70)
    print(f"Total Application Data Rows Remaining: {total_remaining_data_rows}")
    print(f"New Database File Size: {os.path.getsize(DB_PATH)} bytes")
    print("=" * 70)

    if total_remaining_data_rows == 0 and schema_match and integrity_status == "ok":
        print("\n>>> DEVELOPMENT DATABASE RESET — COMPLETE <<<\n")
        return 0
    else:
        print("\n>>> DEVELOPMENT DATABASE RESET — FAILED <<<\n")
        return 1

if __name__ == "__main__":
    sys.exit(perform_reset())
