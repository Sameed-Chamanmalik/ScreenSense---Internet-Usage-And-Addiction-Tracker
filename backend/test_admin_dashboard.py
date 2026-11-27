"""
test_admin_dashboard.py -- ScreenSense Admin Dashboard Tests
=============================================================
Covers:
  1. Route registration and HTTP availability
  2. Full JSON payload structure and types
  3. RBAC enforcement (401 unauthenticated, 403 parent, 403 child)
  4. Metric sanity checks (non-negative counts, valid ranges)
  5. Internal consistency (total = active+inactive, role sum, device sum)
  6. Backward compatibility of /api/admin/stats (old shape preserved)

Phase: Admin Dashboard (post-Phase-3B)
No schema changes. Temp admin user created and cleaned up per test run.
"""

import os
import sys
import json
import sqlite3
import pytest
from werkzeug.security import generate_password_hash

os.environ.setdefault("SCREENSENSE_ENV", "development")
os.environ.setdefault("SECRET_KEY", "test-admin-dashboard-key-32charslong")

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import app as _app_module

DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "screensense.db")
_TEMP_EMAIL = "_pytest_admin_dashboard@screensense.test"


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def client():
    _app_module.app.config["TESTING"] = True
    with _app_module.app.test_client() as c:
        yield c


@pytest.fixture(scope="module")
def temp_admin_id():
    conn = sqlite3.connect(DB_PATH)
    conn.execute(
        "INSERT OR IGNORE INTO users (name, email, password, role, is_active) VALUES (?, ?, ?, 'admin', 1)",
        ("_PytestAdminDashboard", _TEMP_EMAIL, generate_password_hash("X!pytest99"))
    )
    conn.commit()
    uid = conn.execute("SELECT id FROM users WHERE email=?", (_TEMP_EMAIL,)).fetchone()[0]
    conn.close()
    yield uid
    conn2 = sqlite3.connect(DB_PATH)
    conn2.execute("DELETE FROM users WHERE email=?", (_TEMP_EMAIL,))
    conn2.commit()
    conn2.close()


@pytest.fixture(scope="module")
def parent_id():
    conn = sqlite3.connect(DB_PATH)
    row = conn.execute("SELECT id FROM users WHERE role='parent' AND is_active=1 LIMIT 1").fetchone()
    conn.close()
    return row[0] if row else None


@pytest.fixture(scope="module")
def child_id():
    conn = sqlite3.connect(DB_PATH)
    row = conn.execute("SELECT id FROM users WHERE role='child' AND is_active=1 LIMIT 1").fetchone()
    conn.close()
    return row[0] if row else None


def _set_session(client, uid, role):
    with client.session_transaction() as sess:
        sess["uid"] = uid
        sess["role"] = role


# ---------------------------------------------------------------------------
# Route registration
# ---------------------------------------------------------------------------

def test_admin_dashboard_route_registered():
    rules = [r.rule for r in _app_module.app.url_map.iter_rules()]
    assert "/api/admin/dashboard" in rules

def test_admin_stats_route_still_present():
    rules = [r.rule for r in _app_module.app.url_map.iter_rules()]
    assert "/api/admin/stats" in rules

# ---------------------------------------------------------------------------
# RBAC enforcement
# ---------------------------------------------------------------------------

def test_dashboard_unauthenticated(client):
    r = client.get("/api/admin/dashboard")
    assert r.status_code == 401

def test_dashboard_parent_forbidden(client, parent_id):
    if not parent_id:
        pytest.skip("No parent user in DB")
    _set_session(client, parent_id, "parent")
    r = client.get("/api/admin/dashboard")
    assert r.status_code == 403

def test_dashboard_child_forbidden(client, child_id):
    if not child_id:
        pytest.skip("No child user in DB")
    _set_session(client, child_id, "child")
    r = client.get("/api/admin/dashboard")
    assert r.status_code == 403

# ---------------------------------------------------------------------------
# Payload structure
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def dashboard_data(client, temp_admin_id):
    _set_session(client, temp_admin_id, "admin")
    r = client.get("/api/admin/dashboard")
    assert r.status_code == 200
    return json.loads(r.data)

def test_top_level_keys(dashboard_data):
    assert {"users","devices","data","system","roles","recent"} <= set(dashboard_data.keys())

def test_users_keys(dashboard_data):
    u = dashboard_data["users"]
    for k in ("total","active","inactive","admins","parents","children","researchers"):
        assert k in u

def test_devices_keys(dashboard_data):
    d = dashboard_data["devices"]
    for k in ("total","online","offline"):
        assert k in d

def test_data_keys(dashboard_data):
    d = dashboard_data["data"]
    for k in ("sessions","late_night","late_night_pct","summary_rows",
              "avg_addiction_score","avg_sleep_score","avg_daily_hours","activity_events"):
        assert k in d

def test_system_keys(dashboard_data):
    s = dashboard_data["system"]
    for k in ("engine","python","server_time"):
        assert k in s

# ---------------------------------------------------------------------------
# Sanity / range checks
# ---------------------------------------------------------------------------

def test_user_counts_non_negative(dashboard_data):
    for k, v in dashboard_data["users"].items():
        assert v >= 0

def test_user_total_consistency(dashboard_data):
    u = dashboard_data["users"]
    assert u["total"] == u["active"] + u["inactive"]

def test_user_role_sum(dashboard_data):
    u = dashboard_data["users"]
    assert u["admins"] + u["parents"] + u["children"] + u["researchers"] == u["total"]

def test_device_total_consistency(dashboard_data):
    d = dashboard_data["devices"]
    assert d["total"] == d["online"] + d["offline"]

def test_late_night_pct_range(dashboard_data):
    pct = dashboard_data["data"]["late_night_pct"]
    assert 0.0 <= pct <= 100.0

def test_addiction_score_range(dashboard_data):
    assert 0 <= dashboard_data["data"]["avg_addiction_score"] <= 100

def test_sleep_score_range(dashboard_data):
    assert 0 <= dashboard_data["data"]["avg_sleep_score"] <= 100

def test_avg_daily_hours_non_negative(dashboard_data):
    assert dashboard_data["data"]["avg_daily_hours"] >= 0.0

def test_system_engine_valid(dashboard_data):
    assert dashboard_data["system"]["engine"] in ("SQLite", "PostgreSQL")

def test_system_python_version_format(dashboard_data):
    parts = dashboard_data["system"]["python"].split(".")
    assert len(parts) == 3 and all(p.isdigit() for p in parts)

def test_roles_list_non_empty(dashboard_data):
    roles = dashboard_data["roles"]
    assert isinstance(roles, list) and len(roles) > 0

def test_recent_events_list(dashboard_data):
    recent = dashboard_data["recent"]
    assert isinstance(recent, list) and len(recent) <= 10
    if recent:
        assert "message" in recent[0]
        assert "user_name" in recent[0]

# ---------------------------------------------------------------------------
# Backward compat: old /api/admin/stats shape preserved
# ---------------------------------------------------------------------------

def test_admin_stats_backward_compat(client, temp_admin_id):
    _set_session(client, temp_admin_id, "admin")
    r = client.get("/api/admin/stats")
    assert r.status_code == 200
    data = json.loads(r.data)
    assert "stats" in data and "roles" in data and "recent" in data
    for k in ("users","devices","sessions","late_night","online"):
        assert k in data["stats"]
