"""
test_admin_clean_database.py -- ScreenSense Clean Database Verification
========================================================================
Verifies the development SQLite database is in clean initial state:
  A. Database target (SQLite, not PostgreSQL)
  B. User counts (1 admin, 0 others)
  C. Device counts (0)
  D. Usage data (0 across all usage tables)
  E. Control data (0 across all control tables)
  F. Pairing data (0)
  G. Static data (wellbeing_tips preserved)
  H. Database integrity (PRAGMA checks)
  I. Admin account security (hashed password, not plaintext)
  J. Admin Dashboard API with correct clean-state values
  K. RBAC enforcement
"""

import os, sys, json, sqlite3, pytest

os.environ.setdefault("SCREENSENSE_ENV", "development")
os.environ.setdefault("SECRET_KEY", "test-clean-db-key-at-least-32chars")

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import app as _app

DB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "screensense.db")
ADMIN_EMAIL = "admin@screensense.dev"


# ---- Fixtures ---------------------------------------------------------------

@pytest.fixture(scope="module")
def conn():
    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row
    yield c
    c.close()

@pytest.fixture(scope="module")
def client():
    _app.app.config["TESTING"] = True
    with _app.app.test_client() as c:
        yield c

@pytest.fixture(scope="module")
def admin_row(conn):
    return conn.execute("SELECT * FROM users WHERE role='admin' LIMIT 1").fetchone()

def _set_session(client, uid, role):
    with client.session_transaction() as sess:
        sess["uid"] = uid
        sess["role"] = role

def _count(conn, table):
    return conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]


# ---- A. Database Target -----------------------------------------------------

def test_db_path_is_screensense_db():
    assert _app.DB_PATH.endswith("screensense.db"), \
        f"DB_PATH does not end with screensense.db: {_app.DB_PATH}"

def test_database_url_not_configured():
    import db as _db
    assert not _db.is_postgres_configured(), \
        "DATABASE_URL is set — test must run against SQLite only"

def test_database_file_exists():
    assert os.path.exists(DB), f"screensense.db not found at {DB}"

def test_database_file_nonzero():
    assert os.path.getsize(DB) > 0, "screensense.db is zero bytes"


# ---- B. User Counts ---------------------------------------------------------

def test_total_users_is_one(conn):
    assert _count(conn, "users") == 1

def test_admin_users_is_one(conn):
    assert conn.execute("SELECT COUNT(*) FROM users WHERE role='admin'").fetchone()[0] == 1

def test_parent_users_is_zero(conn):
    assert conn.execute("SELECT COUNT(*) FROM users WHERE role='parent'").fetchone()[0] == 0

def test_child_users_is_zero(conn):
    assert conn.execute("SELECT COUNT(*) FROM users WHERE role='child'").fetchone()[0] == 0

def test_researcher_users_is_zero(conn):
    assert conn.execute("SELECT COUNT(*) FROM users WHERE role='researcher'").fetchone()[0] == 0


# ---- C. Device Counts -------------------------------------------------------

def test_devices_is_zero(conn):
    assert _count(conn, "devices") == 0


# ---- D. Usage Data ----------------------------------------------------------

def test_sessions_log_is_zero(conn):
    assert _count(conn, "sessions_log") == 0

def test_daily_summary_is_zero(conn):
    assert _count(conn, "daily_summary") == 0

def test_activity_log_is_zero(conn):
    assert _count(conn, "activity_log") == 0

def test_device_heartbeat_is_zero(conn):
    assert _count(conn, "device_heartbeat") == 0

def test_notifications_is_zero(conn):
    assert _count(conn, "notifications") == 0

def test_sms_log_is_zero(conn):
    assert _count(conn, "sms_log") == 0


# ---- E. Control Data --------------------------------------------------------

def test_children_is_zero(conn):
    assert _count(conn, "children") == 0

def test_app_limits_is_zero(conn):
    assert _count(conn, "app_limits") == 0

def test_app_blocks_is_zero(conn):
    assert _count(conn, "app_blocks") == 0

def test_child_focus_mode_is_zero(conn):
    assert _count(conn, "child_focus_mode") == 0

def test_focus_schedules_is_zero(conn):
    assert _count(conn, "focus_schedules") == 0

def test_time_requests_is_zero(conn):
    assert _count(conn, "time_requests") == 0


# ---- F. Pairing Data --------------------------------------------------------

def test_pairing_codes_is_zero(conn):
    assert _count(conn, "pairing_codes") == 0

def test_failed_pairing_attempts_is_zero(conn):
    assert _count(conn, "failed_pairing_attempts") == 0


# ---- G. Static Data ---------------------------------------------------------

def test_wellbeing_tips_table_exists(conn):
    tables = [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='wellbeing_tips'"
    ).fetchall()]
    assert "wellbeing_tips" in tables

def test_wellbeing_tips_not_deleted(conn):
    assert _count(conn, "wellbeing_tips") > 0, "wellbeing_tips were accidentally deleted"


# ---- H. Database Integrity --------------------------------------------------

def test_integrity_check(conn):
    result = conn.execute("PRAGMA integrity_check").fetchone()[0]
    assert result == "ok", f"PRAGMA integrity_check failed: {result}"

def test_foreign_key_check(conn):
    violations = conn.execute("PRAGMA foreign_key_check").fetchall()
    assert len(violations) == 0, f"FK violations: {violations}"

def test_schema_has_all_expected_tables(conn):
    tables = {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
    ).fetchall()}
    required = {
        "users","children","devices","pairing_codes","failed_pairing_attempts",
        "sessions_log","daily_summary","app_limits","app_blocks","child_focus_mode",
        "focus_schedules","time_requests","activity_log","notifications","sms_log",
        "device_heartbeat","researcher_exports","wellbeing_tips"
    }
    missing = required - tables
    assert not missing, f"Missing tables: {missing}"


# ---- I. Admin Account Security ----------------------------------------------

def test_admin_account_exists(admin_row):
    assert admin_row is not None, "No admin account found"

def test_admin_is_active(admin_row):
    assert admin_row["is_active"] == 1

def test_admin_role_exactly(admin_row):
    assert admin_row["role"] == "admin"

def test_admin_password_is_hashed(admin_row):
    pw = admin_row["password"]
    assert pw.startswith("pbkdf2:") or pw.startswith("scrypt:"), \
        "Admin password is not hashed"

def test_admin_password_not_plaintext(admin_row):
    pw = admin_row["password"]
    # Must not contain common plaintext patterns
    for bad in ("Admin", "admin", "password", "123", "dev", "Dev"):
        assert bad not in pw or pw.startswith(("pbkdf2:", "scrypt:")), \
            f"Possible plaintext in password field"
    # Confirm it is a hash format
    assert len(pw) > 50, f"Password too short to be a valid hash: {len(pw)} chars"


# ---- J. Admin Dashboard API (clean state) -----------------------------------

@pytest.fixture(scope="module")
def dashboard(client, admin_row):
    _set_session(client, admin_row["id"], "admin")
    r = client.get("/api/admin/dashboard")
    assert r.status_code == 200, f"Dashboard returned {r.status_code}: {r.data[:300]}"
    return json.loads(r.data)

def test_dashboard_users_total_is_one(dashboard):
    assert dashboard["users"]["total"] == 1

def test_dashboard_users_admins_is_one(dashboard):
    assert dashboard["users"]["admins"] == 1

def test_dashboard_users_parents_is_zero(dashboard):
    assert dashboard["users"]["parents"] == 0

def test_dashboard_users_children_is_zero(dashboard):
    assert dashboard["users"]["children"] == 0

def test_dashboard_devices_total_is_zero(dashboard):
    assert dashboard["devices"]["total"] == 0

def test_dashboard_sessions_is_zero(dashboard):
    assert dashboard["data"]["sessions"] == 0

def test_dashboard_activity_events_is_zero(dashboard):
    assert dashboard["data"]["activity_events"] == 0

def test_dashboard_late_night_is_zero(dashboard):
    assert dashboard["data"]["late_night"] == 0

def test_dashboard_system_engine_sqlite(dashboard):
    assert dashboard["system"]["engine"] == "SQLite"


# ---- K. RBAC ----------------------------------------------------------------

def test_dashboard_unauthenticated(client):
    with client.session_transaction() as sess:
        sess.clear()
    r = client.get("/api/admin/dashboard")
    assert r.status_code == 401

def test_dashboard_no_parent_in_db_skip(conn):
    """Parent RBAC test skipped when no parent exists (clean DB)."""
    parents = conn.execute("SELECT COUNT(*) FROM users WHERE role='parent'").fetchone()[0]
    assert parents == 0  # Confirms clean state; parent RBAC tested in test_admin_dashboard.py
