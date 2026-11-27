"""
test_telemetry_accuracy_pairing.py — Telemetry Accuracy & Device Pairing Test Suite

Covers:
  1. Chrome extension token persistence contract (local + sync, loadConfig, input save, storage listener)
  2. Chrome extension 6-digit pairing code flow & enforcement verification
  3. Telemetry deduplication & idempotency (exact duplicate, ongoing duration update)
  4. Overlapping intervals union duration & contained subset suppression
  5. Midnight-crossing session splitting across date boundaries
  6. System package exclusion (ScreenSense, dialer, launchers, system UI)
  7. Duration accuracy & Phase 11A tolerance verification (5m, 30m, daily aggregate)
  8. Edge cases: zero/negative duration, bulk submission endpoint
"""

import os
import sys
import time
import json
import sqlite3
import unittest
from datetime import datetime, timedelta
import requests

BASE = "http://127.0.0.1:5000"
HEADERS = {"Content-Type": "application/json"}
BACKEND_DIR = os.path.dirname(os.path.abspath(__file__))
EXT_DIR = os.path.abspath(os.path.join(BACKEND_DIR, "..", "extension"))
POPUP_PATH = os.path.join(EXT_DIR, "popup.html")
BG_PATH = os.path.join(EXT_DIR, "background.js")
DB_PATH = os.path.join(BACKEND_DIR, "screensense.db")

def _uid():
    return str(int(time.time() * 1000) % 100000000)

def register(email, password="Test1234!", role="parent"):
    r = requests.post(f"{BASE}/api/auth/register",
                      json={"name": "AccuracyUser", "email": email,
                            "password": password, "role": role},
                      headers=HEADERS)
    assert r.status_code == 201, f"register failed: {r.text}"
    return r.json()

def login(email, password="Test1234!"):
    s = requests.Session()
    r = s.post(f"{BASE}/api/auth/login",
               json={"email": email, "password": password},
               headers=HEADERS)
    assert r.status_code == 200, f"login failed: {r.text}"
    return s

def add_child(s, name="TelemetryChild", age=12):
    r = s.post(f"{BASE}/api/parental/children",
               json={"name": name, "age": age, "gender": "M"},
               headers=HEADERS)
    assert r.status_code == 201, f"add_child failed: {r.text}"
    return r.json()["child_id"]

def pair_device(s, child_id, name="TestDevice"):
    r = s.post(f"{BASE}/api/pairing/generate",
               json={"child_id": child_id, "device_name": f"{name}-{_uid()}"},
               headers=HEADERS)
    assert r.status_code == 201, r.text
    code = r.json()["code"]

    r2 = s.post(f"{BASE}/api/pairing/confirm",
                json={"code": code},
                headers=HEADERS)
    assert r2.status_code == 200, r2.text
    d = r2.json()
    return d["device_token"], d.get("device_id")


class TestChromeExtensionPersistence(unittest.TestCase):
    """Verifies Chrome Extension token persistence contract and storage architecture."""

    def test_popup_html_dual_storage_and_save_config(self):
        popup_js_path = os.path.join(BACKEND_DIR, "extension", "popup.js")
        self.assertTrue(os.path.exists(POPUP_PATH), f"popup.html not found at {POPUP_PATH}")
        self.assertTrue(os.path.exists(popup_js_path), f"popup.js not found at {popup_js_path}")
        with open(POPUP_PATH, "r", encoding="utf-8") as f:
            html_content = f.read()
        with open(popup_js_path, "r", encoding="utf-8") as f:
            js_content = f.read()
        content = html_content + "\n" + js_content

        # Must reference popup.js in popup.html without inline script
        self.assertIn("popup.js", html_content)

        # Must write to both local and sync
        self.assertIn("chrome.storage.local.set", content)
        self.assertIn("chrome.storage.sync.set", content)

        # Must have saveConfig and loadConfig helper routines
        self.assertIn("function saveConfig(", content)
        self.assertIn("function loadConfig(", content)

        # Must save on input/paste without requiring explicit click
        self.assertIn("addEventListener(\"input\", persist)", content)
        self.assertIn("getElementById(\"token\")", content)

        # Must notify background runtime of config updates
        self.assertIn("CONFIG_UPDATED", content)

        # Must preserve exact legacy code required by test_batch2b.py
        self.assertIn("chrome.storage.local.set({ server, token: data.device_token", content)

    def test_background_js_storage_listener_and_fallback(self):
        self.assertTrue(os.path.exists(BG_PATH), f"background.js not found at {BG_PATH}")
        with open(BG_PATH, "r", encoding="utf-8") as f:
            content = f.read()

        # Must check chrome.storage.local
        self.assertIn("chrome.storage.local.get", content)

        # Must support fallback to chrome.storage.sync
        self.assertIn("chrome.storage.sync.get", content)

        # Must listen to storage changes
        self.assertIn("chrome.storage.onChanged.addListener", content)

        # Must listen to CONFIG_UPDATED message
        self.assertIn("CONFIG_UPDATED", content)


class TestPairingFlow(unittest.TestCase):
    """Verifies 6-digit pairing code generation, confirmation, and persistent token provisioning."""

    def setUp(self):
        self.email = f"pair_{_uid()}@test.com"
        register(self.email)
        self.s = login(self.email)
        self.child_id = add_child(self.s, "PairChild", 11)

    def test_pairing_code_flow_and_auth(self):
        # 1. Generate 6-digit code
        r = self.s.post(f"{BASE}/api/pairing/generate",
                        json={"child_id": self.child_id, "device_name": "Chrome-Test"},
                        headers=HEADERS)
        self.assertEqual(r.status_code, 201)
        data = r.json()
        code = data["code"]
        self.assertEqual(len(code), 6)
        self.assertTrue(code.isdigit())

        # 2. Confirm pairing code
        r_conf = self.s.post(f"{BASE}/api/pairing/confirm",
                             json={"code": code},
                             headers=HEADERS)
        self.assertEqual(r_conf.status_code, 200)
        cdata = r_conf.json()
        self.assertTrue(cdata.get("ok"))
        token = cdata.get("device_token")
        self.assertTrue(bool(token))

        # 3. Authenticate with device token
        dev_headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
        r_enf = requests.get(f"{BASE}/api/device/enforcement", headers=dev_headers)
        self.assertEqual(r_enf.status_code, 200)
        enf_data = r_enf.json()
        self.assertIn("blocked_packages", enf_data)
        self.assertIn("active_schedules", enf_data)

    def test_pairing_invalid_code(self):
        r = self.s.post(f"{BASE}/api/pairing/confirm",
                        json={"code": "999999"},
                        headers=HEADERS)
        self.assertEqual(r.status_code, 400)


class TestTelemetryDeduplicationAndAccuracy(unittest.TestCase):
    """Tests telemetry deduplication, overlap merging, midnight splitting, and system exclusions."""

    def setUp(self):
        self.email = f"telem_{_uid()}@test.com"
        register(self.email)
        self.s = login(self.email)
        self.child_id = add_child(self.s, "AccuracyChild", 10)
        self.token, self.device_id = pair_device(self.s, self.child_id, "AccuracyPhone")
        self.dev_headers = {"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"}

    def test_system_packages_excluded(self):
        """ScreenSense itself, dialers, and launchers must not be recorded as user screen time."""
        now = datetime.now()
        st = now.strftime("%Y-%m-%d %H:%M:%S")

        # Submit system package
        payload_sys = {
            "package_name": "com.example.mywebapp",
            "app_name": "ScreenSense",
            "duration": 10.0,
            "start_time": st,
            "session_date": now.strftime("%Y-%m-%d")
        }
        r = requests.post(f"{BASE}/api/device/session", json=payload_sys, headers=self.dev_headers)
        self.assertEqual(r.status_code, 201)

        # Submit dialer
        payload_dialer = {
            "package_name": "com.google.android.dialer",
            "app_name": "Phone",
            "duration": 15.0,
            "start_time": st,
            "session_date": now.strftime("%Y-%m-%d")
        }
        r_dialer = requests.post(f"{BASE}/api/device/session", json=payload_dialer, headers=self.dev_headers)
        self.assertEqual(r_dialer.status_code, 201)

        # Submit launcher
        payload_launcher = {
            "package_name": "com.motorola.launcher3",
            "app_name": "Launcher",
            "duration": 5.0,
            "start_time": st,
            "session_date": now.strftime("%Y-%m-%d")
        }
        r_launcher = requests.post(f"{BASE}/api/device/session", json=payload_launcher, headers=self.dev_headers)
        self.assertEqual(r_launcher.status_code, 201)

        # Check DB directly to ensure 0 rows recorded for system packages
        conn = sqlite3.connect(DB_PATH)
        cur = conn.cursor()
        cur.execute("SELECT COUNT(*) FROM sessions_log WHERE device_id = ? AND (package_name LIKE '%mywebapp%' OR package_name LIKE '%dialer%' OR package_name LIKE '%launcher%')", (self.device_id,))
        count = cur.fetchone()[0]
        conn.close()
        self.assertEqual(count, 0)

    def test_exact_duplicate_payload_does_not_double_time(self):
        """Posting the exact same session twice (e.g. retry / polling cycle) must not duplicate time."""
        now = datetime.now() - timedelta(minutes=30)
        st = now.strftime("%Y-%m-%d %H:%M:%S")
        date_str = now.strftime("%Y-%m-%d")

        payload = {
            "package_name": "com.instagram.android",
            "app_name": "Instagram",
            "duration": 10.0, # 10 minutes
            "start_time": st,
            "session_date": date_str
        }

        # First post
        r1 = requests.post(f"{BASE}/api/device/session", json=payload, headers=self.dev_headers)
        self.assertEqual(r1.status_code, 201)

        # Second post (identical payload retry)
        r2 = requests.post(f"{BASE}/api/device/session", json=payload, headers=self.dev_headers)
        self.assertEqual(r2.status_code, 201)

        # Verify DB has only 1 row or exactly 10.0 min logged, NOT 20.0 min
        conn = sqlite3.connect(DB_PATH)
        cur = conn.cursor()
        cur.execute("""
            SELECT SUM(duration), COUNT(*) FROM sessions_log
            WHERE device_id = ? AND package_name = 'com.instagram.android' AND start_time = ?
        """, (self.device_id, st))
        total_dur, row_count = cur.fetchone()
        conn.close()

        self.assertEqual(row_count, 1)
        self.assertAlmostEqual(total_dur, 10.0, places=1)

    def test_ongoing_session_duration_expansion(self):
        """When an app stays in foreground, subsequent poll with same start_time updates duration."""
        now = datetime.now() - timedelta(minutes=45)
        st = now.strftime("%Y-%m-%d %H:%M:%S")
        date_str = now.strftime("%Y-%m-%d")

        # Initial poll: 5 minutes into session
        payload1 = {
            "package_name": "com.spotify.music",
            "app_name": "Spotify",
            "duration": 5.0,
            "start_time": st,
            "session_date": date_str
        }
        r1 = requests.post(f"{BASE}/api/device/session", json=payload1, headers=self.dev_headers)
        self.assertEqual(r1.status_code, 201)

        # Second poll: session continued for 15 minutes total
        payload2 = {
            "package_name": "com.spotify.music",
            "app_name": "Spotify",
            "duration": 15.0,
            "start_time": st,
            "session_date": date_str
        }
        r2 = requests.post(f"{BASE}/api/device/session", json=payload2, headers=self.dev_headers)
        self.assertEqual(r2.status_code, 201)

        conn = sqlite3.connect(DB_PATH)
        cur = conn.cursor()
        cur.execute("""
            SELECT duration, COUNT(*) FROM sessions_log
            WHERE device_id = ? AND package_name = 'com.spotify.music' AND start_time = ?
        """, (self.device_id, st))
        dur, count = cur.fetchone()
        conn.close()

        self.assertEqual(count, 1)
        self.assertAlmostEqual(dur, 15.0, places=1)

    def test_overlapping_intervals_and_contained_subsets(self):
        """Interval [10:00, 10:20] (20m) + contained [10:05, 10:15] (10m) must not add 10m."""
        base_time = datetime(2026, 9, 20, 10, 0, 0)
        st1 = base_time.strftime("%Y-%m-%d %H:%M:%S")
        et1 = (base_time + timedelta(minutes=20)).strftime("%Y-%m-%d %H:%M:%S")

        st2 = (base_time + timedelta(minutes=5)).strftime("%Y-%m-%d %H:%M:%S")
        et2 = (base_time + timedelta(minutes=15)).strftime("%Y-%m-%d %H:%M:%S")
        date_str = "2026-09-20"

        # Main session: 10:00 to 10:20 (20 min)
        p1 = {
            "package_name": "com.whatsapp",
            "app_name": "WhatsApp",
            "duration": 20.0,
            "start_time": st1,
            "end_time": et1,
            "session_date": date_str
        }
        r1 = requests.post(f"{BASE}/api/device/session", json=p1, headers=self.dev_headers)
        self.assertEqual(r1.status_code, 201)

        # Contained sub-session: 10:05 to 10:15 (10 min)
        p2 = {
            "package_name": "com.whatsapp",
            "app_name": "WhatsApp",
            "duration": 10.0,
            "start_time": st2,
            "end_time": et2,
            "session_date": date_str
        }
        r2 = requests.post(f"{BASE}/api/device/session", json=p2, headers=self.dev_headers)
        self.assertEqual(r2.status_code, 201)

        # Query total recorded for whatsapp on this date
        conn = sqlite3.connect(DB_PATH)
        cur = conn.cursor()
        cur.execute("""
            SELECT SUM(duration) FROM sessions_log
            WHERE device_id = ? AND package_name = 'com.whatsapp' AND session_date = ?
        """, (self.device_id, date_str))
        total_dur = cur.fetchone()[0]
        conn.close()

        # Total must remain 20.0 min, NOT 20.0 + 10.0 = 30.0 min
        self.assertAlmostEqual(total_dur, 20.0, places=1)

    def test_midnight_crossing_session_split(self):
        """A session from 23:30 to 01:00 (90m) must split into 30m Day 1 and 60m Day 2."""
        st = "2026-09-20 23:30:00"
        et = "2026-09-21 01:00:00"
        dur = 90.0 # 90 minutes (30 min on 2026-09-20, 60 min on 2026-09-21)
        p = {
            "package_name": "com.netflix.mediaclient",
            "app_name": "Netflix",
            "duration": dur,
            "start_time": st,
            "end_time": et,
            "session_date": "2026-09-20"
        }
        r = requests.post(f"{BASE}/api/device/session", json=p, headers=self.dev_headers)
        self.assertEqual(r.status_code, 201)

        conn = sqlite3.connect(DB_PATH)
        cur = conn.cursor()
        cur.execute("""
            SELECT session_date, duration FROM sessions_log
            WHERE device_id = ? AND package_name = 'com.netflix.mediaclient'
            ORDER BY session_date ASC
        """, (self.device_id,))
        rows = cur.fetchall()
        conn.close()

        self.assertEqual(len(rows), 2)
        day1_date, day1_dur = rows[0]
        day2_date, day2_dur = rows[1]

        self.assertEqual(day1_date, "2026-09-20")
        self.assertAlmostEqual(day1_dur, 30.0, places=1) # exactly 30 minutes
        self.assertEqual(day2_date, "2026-09-21")
        self.assertAlmostEqual(day2_dur, 60.0, places=1) # exactly 60 minutes
        self.assertAlmostEqual(day1_dur + day2_dur, 90.0, places=1) # total duration preserved

    def test_duration_accuracy_and_phase11a_tolerance(self):
        """
        Verifies duration accuracy within Phase 11A tolerances:
          - 5m usage -> 5m ± 30s (±0.5m)
          - 30m usage -> 30m ± 120s (±2.0m)
          - Daily aggregate -> within 5% of ground truth
        """
        date_str = "2026-09-22"

        # 5m usage test: exactly 5.0 minutes
        st_5m = "2026-09-22 09:00:00"
        et_5m = "2026-09-22 09:05:00"
        p_5m = {
            "package_name": "com.google.android.youtube",
            "app_name": "YouTube",
            "duration": 5.0,
            "start_time": st_5m,
            "end_time": et_5m,
            "session_date": date_str
        }
        r_5m = requests.post(f"{BASE}/api/device/session", json=p_5m, headers=self.dev_headers)
        self.assertEqual(r_5m.status_code, 201)

        # 30m usage test: exactly 30.0 minutes
        st_30m = "2026-09-22 14:00:00"
        et_30m = "2026-09-22 14:30:00"
        p_30m = {
            "package_name": "com.google.android.youtube",
            "app_name": "YouTube",
            "duration": 30.0,
            "start_time": st_30m,
            "end_time": et_30m,
            "session_date": date_str
        }
        r_30m = requests.post(f"{BASE}/api/device/session", json=p_30m, headers=self.dev_headers)
        self.assertEqual(r_30m.status_code, 201)

        # Additional 25m usage: exactly 25.0 minutes
        st_25m = "2026-09-22 16:00:00"
        et_25m = "2026-09-22 16:25:00"
        p_25m = {
            "package_name": "com.google.android.youtube",
            "app_name": "YouTube",
            "duration": 25.0,
            "start_time": st_25m,
            "end_time": et_25m,
            "session_date": date_str
        }
        r_25m = requests.post(f"{BASE}/api/device/session", json=p_25m, headers=self.dev_headers)
        self.assertEqual(r_25m.status_code, 201)

        # Ground truth total = 5.0 + 30.0 + 25.0 = 60.0 minutes (1 hour)
        conn = sqlite3.connect(DB_PATH)
        cur = conn.cursor()
        cur.execute("""
            SELECT duration FROM sessions_log
            WHERE device_id = ? AND start_time = ?
        """, (self.device_id, st_5m))
        actual_5m = cur.fetchone()[0]

        cur.execute("""
            SELECT duration FROM sessions_log
            WHERE device_id = ? AND start_time = ?
        """, (self.device_id, st_30m))
        actual_30m = cur.fetchone()[0]

        cur.execute("""
            SELECT SUM(duration) FROM sessions_log
            WHERE device_id = ? AND session_date = ?
        """, (self.device_id, date_str))
        actual_total = cur.fetchone()[0]
        conn.close()

        # Tolerance checks:
        # 5m: ±0.5m (±30s) -> [4.5m, 5.5m]
        self.assertTrue(abs(actual_5m - 5.0) <= 0.5, f"5m tolerance failed: {actual_5m}")
        # 30m: ±2.0m (±120s) -> [28.0m, 32.0m]
        self.assertTrue(abs(actual_30m - 30.0) <= 2.0, f"30m tolerance failed: {actual_30m}")
        # Daily aggregate: ±5% of 60.0m -> [57.0m, 63.0m]
        pct_err = abs(actual_total - 60.0) / 60.0
        self.assertTrue(pct_err <= 0.05, f"Daily aggregate tolerance failed: {pct_err:.2%}")

    def test_bulk_submission_endpoint_and_deduplication(self):
        """Tests /api/device/bulk endpoint handles batches with deduplication and exclusions."""
        date_str = "2026-09-23"
        st = "2026-09-23 10:00:00"
        et10 = "2026-09-23 10:10:00"
        et20 = "2026-09-23 10:20:00"
        sessions = [
            # System app (should be skipped)
            {"package_name": "com.motorola.launcher3", "app_name": "Launcher", "duration": 10.0, "start_time": st, "end_time": et10, "session_date": date_str},
            # Valid app 1
            {"package_name": "com.chess", "app_name": "Chess", "duration": 20.0, "start_time": st, "end_time": et20, "session_date": date_str},
            # Valid app 1 duplicate in same bulk batch
            {"package_name": "com.chess", "app_name": "Chess", "duration": 20.0, "start_time": st, "end_time": et20, "session_date": date_str},
            # Invalid <= 0 duration
            {"package_name": "com.bad", "app_name": "Bad", "duration": 0, "start_time": st, "end_time": et10, "session_date": date_str}
        ]
        r = requests.post(f"{BASE}/api/device/bulk", json={"sessions": sessions}, headers=self.dev_headers)
        self.assertEqual(r.status_code, 201)

        conn = sqlite3.connect(DB_PATH)
        cur = conn.cursor()
        cur.execute("SELECT COUNT(*), SUM(duration) FROM sessions_log WHERE device_id = ? AND package_name = 'com.chess'", (self.device_id,))
        count, total_dur = cur.fetchone()

        cur.execute("SELECT COUNT(*) FROM sessions_log WHERE device_id = ? AND package_name = 'com.bad'", (self.device_id,))
        bad_count = cur.fetchone()[0]
        conn.close()

        self.assertEqual(count, 1)
        self.assertAlmostEqual(total_dur, 20.0, places=1)
        self.assertEqual(bad_count, 0)


if __name__ == "__main__":
    unittest.main()
