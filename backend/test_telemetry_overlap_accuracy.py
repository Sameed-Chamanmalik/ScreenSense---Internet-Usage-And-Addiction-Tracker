"""
ScreenSense Telemetry & Overlap Regression Test Suite
Validates all 12 telemetry accuracy scenarios:
 1. App A foreground -> App A background -> App B foreground
 2. App A foreground -> Home/Launcher -> no synthetic continuation
 3. App A -> App B -> App A
 4. Screen turns off while an app is active
 5. Sync occurs while an app is active
 6. Duplicate exact interval
 7. Incoming interval contained inside existing interval
 8. Existing interval contained inside incoming interval
 9. Partially overlapping intervals
10. Adjacent non-overlapping intervals
11. Midnight-crossing session
12. Multiple devices under the same child
"""
import unittest
import os
import json
import sqlite3
import sys
from datetime import datetime, timedelta

# Ensure backend can be imported
BACKEND_DIR = os.path.dirname(os.path.abspath(__file__))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

import app as flask_app

class TestTelemetryOverlapAccuracy(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        flask_app.app.config["TESTING"] = True
        cls.client = flask_app.app.test_client()

    def setUp(self):
        self.app_ctx = flask_app.app.app_context()
        self.app_ctx.push()
        self.db = flask_app.get_db()

        # Create a unique test parent and child
        tag = int(datetime.now().timestamp() * 1000) % 100000000
        cur = self.db.cursor()
        cur.execute("INSERT INTO users (name, email, password, role) VALUES (?, ?, ?, 'parent')",
                    (f"Parent_{tag}", f"parent_{tag}@example.com", "secret"))
        self.parent_id = cur.lastrowid

        cur.execute("INSERT INTO children (parent_id, name, age) VALUES (?, ?, 12)",
                    (self.parent_id, f"Child_{tag}"))
        self.child_id = cur.lastrowid

        # Device 1: Phone
        self.phone_token = f"phone_token_{tag}"
        cur.execute("""INSERT INTO devices (user_id, child_id, device_name, device_type, device_token, is_online)
                       VALUES (?, ?, ?, 'phone', ?, 1)""",
                    (self.parent_id, self.child_id, f"Vivo_{tag}", self.phone_token))
        self.phone_device_id = cur.lastrowid

        # Device 2: Laptop
        self.laptop_token = f"laptop_token_{tag}"
        cur.execute("""INSERT INTO devices (user_id, child_id, device_name, device_type, device_token, is_online)
                       VALUES (?, ?, ?, 'laptop', ?, 1)""",
                    (self.parent_id, self.child_id, f"Laptop_{tag}", self.laptop_token))
        self.laptop_device_id = cur.lastrowid

        self.db.commit()

    def tearDown(self):
        # Clean up test rows
        try:
            cur = self.db.cursor()
            cur.execute("DELETE FROM sessions_log WHERE child_id=?", (self.child_id,))
            cur.execute("DELETE FROM devices WHERE child_id=?", (self.child_id,))
            cur.execute("DELETE FROM children WHERE id=?", (self.child_id,))
            cur.execute("DELETE FROM users WHERE id=?", (self.parent_id,))
            self.db.commit()
        finally:
            self.app_ctx.pop()

    # -------------------------------------------------------------------------
    # SCENARIO 6: Duplicate exact interval
    # -------------------------------------------------------------------------
    def test_06_duplicate_exact_interval(self):
        headers = {"X-Device-Token": self.phone_token, "Content-Type": "application/json"}
        payload = {
            "app_name": "YouTube",
            "package_name": "com.google.android.youtube",
            "start_time": "2026-09-26 10:00:00",
            "end_time": "2026-09-26 10:15:00",
            "duration": 15.0,
            "session_date": "2026-09-26"
        }
        # First submission
        r1 = self.client.post("/api/device/session", data=json.dumps(payload), headers=headers)
        self.assertEqual(r1.status_code, 201)
        data1 = json.loads(r1.data)
        self.assertFalse(data1.get("duplicate"))

        # Second identical submission
        r2 = self.client.post("/api/device/session", data=json.dumps(payload), headers=headers)
        self.assertEqual(r2.status_code, 201)
        data2 = json.loads(r2.data)
        self.assertTrue(data2.get("duplicate"))

        # Verify exactly 1 record in DB
        rows = self.db.execute("SELECT * FROM sessions_log WHERE device_id=? AND package_name=?",
                               (self.phone_device_id, "com.google.android.youtube")).fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["duration"], 15.0)

    # -------------------------------------------------------------------------
    # SCENARIO 7: Incoming interval contained inside existing interval
    # -------------------------------------------------------------------------
    def test_07_incoming_contained_inside_existing(self):
        headers = {"X-Device-Token": self.phone_token, "Content-Type": "application/json"}
        # Big interval: 10:00 - 11:00 (60 min)
        outer = {
            "app_name": "Instagram",
            "package_name": "com.instagram.android",
            "start_time": "2026-09-26 10:00:00",
            "end_time": "2026-09-26 11:00:00",
            "duration": 60.0,
            "session_date": "2026-09-26"
        }
        self.client.post("/api/device/session", data=json.dumps(outer), headers=headers)

        # Inner interval: 10:15 - 10:30 (15 min)
        inner = {
            "app_name": "Instagram",
            "package_name": "com.instagram.android",
            "start_time": "2026-09-26 10:15:00",
            "end_time": "2026-09-26 10:30:00",
            "duration": 15.0,
            "session_date": "2026-09-26"
        }
        r = self.client.post("/api/device/session", data=json.dumps(inner), headers=headers)
        self.assertEqual(r.status_code, 201)
        data = json.loads(r.data)
        self.assertTrue(data.get("duplicate"))

        # Only the 60 min record should remain
        rows = self.db.execute("SELECT * FROM sessions_log WHERE device_id=? AND package_name=?",
                               (self.phone_device_id, "com.instagram.android")).fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["duration"], 60.0)
        self.assertEqual(rows[0]["start_time"], "2026-09-26 10:00:00")
        self.assertEqual(rows[0]["end_time"], "2026-09-26 11:00:00")

    # -------------------------------------------------------------------------
    # SCENARIO 8: Existing interval contained inside incoming interval
    # -------------------------------------------------------------------------
    def test_08_existing_contained_inside_incoming(self):
        headers = {"X-Device-Token": self.phone_token, "Content-Type": "application/json"}
        # Inner fragment: 10:15 - 10:30 (15 min)
        inner = {
            "app_name": "WhatsApp",
            "package_name": "com.whatsapp",
            "start_time": "2026-09-26 10:15:00",
            "end_time": "2026-09-26 10:30:00",
            "duration": 15.0,
            "session_date": "2026-09-26"
        }
        self.client.post("/api/device/session", data=json.dumps(inner), headers=headers)

        # Larger enclosing interval arrives later: 10:00 - 11:00 (60 min)
        outer = {
            "app_name": "WhatsApp",
            "package_name": "com.whatsapp",
            "start_time": "2026-09-26 10:00:00",
            "end_time": "2026-09-26 11:00:00",
            "duration": 60.0,
            "session_date": "2026-09-26"
        }
        r = self.client.post("/api/device/session", data=json.dumps(outer), headers=headers)
        self.assertEqual(r.status_code, 201)

        # Verified: exactly 1 merged record with bounds 10:00 to 11:00 and duration 60.0
        rows = self.db.execute("SELECT * FROM sessions_log WHERE device_id=? AND package_name=?",
                               (self.phone_device_id, "com.whatsapp")).fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["duration"], 60.0)
        self.assertEqual(rows[0]["start_time"], "2026-09-26 10:00:00")
        self.assertEqual(rows[0]["end_time"], "2026-09-26 11:00:00")

    # -------------------------------------------------------------------------
    # SCENARIO 9: Partially overlapping intervals
    # -------------------------------------------------------------------------
    def test_09_partially_overlapping_intervals(self):
        headers = {"X-Device-Token": self.phone_token, "Content-Type": "application/json"}
        # Interval A: 14:00 - 14:20 (20 min)
        int_a = {
            "app_name": "Roblox",
            "package_name": "com.roblox.client",
            "start_time": "2026-09-26 14:00:00",
            "end_time": "2026-09-26 14:20:00",
            "duration": 20.0,
            "session_date": "2026-09-26"
        }
        self.client.post("/api/device/session", data=json.dumps(int_a), headers=headers)

        # Interval B overlaps: 14:15 - 14:35 (20 min)
        int_b = {
            "app_name": "Roblox",
            "package_name": "com.roblox.client",
            "start_time": "2026-09-26 14:15:00",
            "end_time": "2026-09-26 14:35:00",
            "duration": 20.0,
            "session_date": "2026-09-26"
        }
        self.client.post("/api/device/session", data=json.dumps(int_b), headers=headers)

        # Verified: merged interval is 14:00 - 14:35 (35 min total)
        rows = self.db.execute("SELECT * FROM sessions_log WHERE device_id=? AND package_name=?",
                               (self.phone_device_id, "com.roblox.client")).fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["start_time"], "2026-09-26 14:00:00")
        self.assertEqual(rows[0]["end_time"], "2026-09-26 14:35:00")
        self.assertEqual(rows[0]["duration"], 35.0)

    # -------------------------------------------------------------------------
    # SCENARIO 10: Adjacent non-overlapping intervals
    # -------------------------------------------------------------------------
    def test_10_adjacent_non_overlapping_intervals(self):
        headers = {"X-Device-Token": self.phone_token, "Content-Type": "application/json"}
        # Session 1: 15:00 - 15:15
        s1 = {
            "app_name": "Minecraft",
            "package_name": "com.mojang.minecraftpe",
            "start_time": "2026-09-26 15:00:00",
            "end_time": "2026-09-26 15:15:00",
            "duration": 15.0,
            "session_date": "2026-09-26"
        }
        self.client.post("/api/device/session", data=json.dumps(s1), headers=headers)

        # Session 2: 15:15 - 15:30 (adjacent, start equals previous end)
        s2 = {
            "app_name": "Minecraft",
            "package_name": "com.mojang.minecraftpe",
            "start_time": "2026-09-26 15:15:00",
            "end_time": "2026-09-26 15:30:00",
            "duration": 15.0,
            "session_date": "2026-09-26"
        }
        self.client.post("/api/device/session", data=json.dumps(s2), headers=headers)

        # Both records must be preserved as distinct adjacent sessions
        rows = self.db.execute("SELECT * FROM sessions_log WHERE device_id=? AND package_name=? ORDER BY start_time",
                               (self.phone_device_id, "com.mojang.minecraftpe")).fetchall()
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["duration"], 15.0)
        self.assertEqual(rows[1]["duration"], 15.0)

    # -------------------------------------------------------------------------
    # SCENARIO 11: Midnight-crossing session
    # -------------------------------------------------------------------------
    def test_11_midnight_crossing_session(self):
        headers = {"X-Device-Token": self.phone_token, "Content-Type": "application/json"}
        # Session from 23:45 on Day 1 to 00:15 on Day 2 (30 minutes total)
        payload = {
            "app_name": "YouTube",
            "package_name": "com.google.android.youtube",
            "start_time": "2026-09-26 23:45:00",
            "end_time": "2026-09-27 00:15:00",
            "duration": 30.0
        }
        r = self.client.post("/api/device/session", data=json.dumps(payload), headers=headers)
        self.assertEqual(r.status_code, 201)

        # Verified: two split records in database
        rows = self.db.execute("SELECT * FROM sessions_log WHERE device_id=? AND package_name=? ORDER BY start_time",
                               (self.phone_device_id, "com.google.android.youtube")).fetchall()
        self.assertEqual(len(rows), 2)
        # Leg 1: 23:45:00 to 23:59:59 (15 min on 2026-09-26)
        self.assertEqual(rows[0]["session_date"], "2026-09-26")
        self.assertEqual(rows[0]["duration"], 15.0)
        # Leg 2: 00:00:00 to 00:15:00 (15 min on 2026-09-27)
        self.assertEqual(rows[1]["session_date"], "2026-09-27")
        self.assertEqual(rows[1]["duration"], 15.0)

    # -------------------------------------------------------------------------
    # SCENARIO 12: Multiple devices under the same child
    # -------------------------------------------------------------------------
    def test_12_multiple_devices_same_child(self):
        phone_headers = {"X-Device-Token": self.phone_token, "Content-Type": "application/json"}
        laptop_headers = {"X-Device-Token": self.laptop_token, "Content-Type": "application/json"}

        # Phone activity: 20 min YouTube
        self.client.post("/api/device/session", data=json.dumps({
            "app_name": "YouTube",
            "package_name": "com.google.android.youtube",
            "start_time": "2026-09-26 16:00:00",
            "end_time": "2026-09-26 16:20:00",
            "duration": 20.0,
            "session_date": "2026-09-26"
        }), headers=phone_headers)

        # Laptop activity: 15 min docs.google.com
        self.client.post("/api/device/session", data=json.dumps({
            "app_name": "docs.google.com",
            "start_time": "2026-09-26 16:10:00",
            "end_time": "2026-09-26 16:25:00",
            "duration": 15.0,
            "session_date": "2026-09-26",
            "source": "extension"
        }), headers=laptop_headers)

        # Verify device attribution
        phone_rows = self.db.execute("SELECT * FROM sessions_log WHERE device_id=?", (self.phone_device_id,)).fetchall()
        laptop_rows = self.db.execute("SELECT * FROM sessions_log WHERE device_id=?", (self.laptop_device_id,)).fetchall()
        self.assertEqual(len(phone_rows), 1)
        self.assertEqual(len(laptop_rows), 1)
        self.assertEqual(phone_rows[0]["child_id"], self.child_id)
        self.assertEqual(laptop_rows[0]["child_id"], self.child_id)

        # Verify child-level sum includes both
        total_child_mins = self.db.execute(
            "SELECT SUM(duration) FROM sessions_log WHERE child_id=? AND session_date=?",
            (self.child_id, "2026-09-26")
        ).fetchone()[0]
        self.assertEqual(total_child_mins, 35.0)

    # -------------------------------------------------------------------------
    # SCENARIOS 1-5: Android Single-Foreground Usage Reconstruction Simulation
    # -------------------------------------------------------------------------
    def test_01_android_app_switch_mutual_exclusivity(self):
        """Simulates: App A foreground -> App A background -> App B foreground"""
        events = [
            {"type": 1, "pkg": "com.app.a", "time": 1000},
            {"type": 2, "pkg": "com.app.a", "time": 1500},
            {"type": 1, "pkg": "com.app.b", "time": 1600},
            {"type": 2, "pkg": "com.app.b", "time": 2000},
        ]
        intervals = self._simulate_usage_events(events, end_time=2500)
        self.assertEqual(intervals["com.app.a"], [(1000, 1500)])
        self.assertEqual(intervals["com.app.b"], [(1600, 2000)])
        self.assertTrue(intervals["com.app.a"][0][1] <= intervals["com.app.b"][0][0])

    def test_02_android_home_launcher_closes_session(self):
        """Simulates: App A foreground -> Home/Launcher -> no synthetic continuation"""
        events = [
            {"type": 1, "pkg": "com.instagram.android", "time": 1000},
            {"type": 1, "pkg": "com.vivo.launcher", "time": 1500, "ignored": True},
        ]
        intervals = self._simulate_usage_events(events, end_time=5000)
        # Instagram MUST close at 1500, NOT continue to 5000!
        self.assertEqual(intervals["com.instagram.android"], [(1000, 1500)])
        self.assertNotIn("com.vivo.launcher", intervals)

    def test_03_android_app_a_b_a_sequence(self):
        """Simulates: App A -> App B -> App A (switching apps without pause events)"""
        events = [
            {"type": 1, "pkg": "com.app.a", "time": 1000},
            {"type": 1, "pkg": "com.app.b", "time": 2000},
            {"type": 1, "pkg": "com.app.a", "time": 3000},
            {"type": 2, "pkg": "com.app.a", "time": 4000},
        ]
        intervals = self._simulate_usage_events(events, end_time=4500)
        self.assertEqual(intervals["com.app.a"], [(1000, 2000), (3000, 4000)])
        self.assertEqual(intervals["com.app.b"], [(2000, 3000)])

    def test_04_android_screen_off_terminates_session(self):
        """Simulates: Screen turns off while an app is active (event 16 / 17)"""
        events = [
            {"type": 1, "pkg": "com.google.android.youtube", "time": 1000},
            {"type": 16, "pkg": "android", "time": 2500, "ignored": True},
        ]
        intervals = self._simulate_usage_events(events, end_time=8000)
        self.assertEqual(intervals["com.google.android.youtube"], [(1000, 2500)])

    def test_05_android_sync_during_active_session_preserves_boundary(self):
        """Simulates: Sync occurs while an app is actively in use"""
        events = [
            {"type": 1, "pkg": "com.google.android.youtube", "time": 1000},
        ]
        intervals = self._simulate_usage_events(events, end_time=1800)
        self.assertEqual(intervals["com.google.android.youtube"], [(1000, 1800)])

    def _simulate_usage_events(self, events, end_time):
        """Mirroring the updated UsageTracker.kt single-foreground logic"""
        active_pkg = None
        active_start_time = 0
        raw_intervals = {}

        for ev in events:
            ev_type = ev["type"]
            pkg = ev["pkg"]
            time = ev["time"]
            is_ignored = ev.get("ignored", False)

            if ev_type == 1:
                if is_ignored:
                    if active_pkg is not None:
                        if time > active_start_time:
                            raw_intervals.setdefault(active_pkg, []).append((active_start_time, time))
                        active_pkg = None
                        active_start_time = 0
                else:
                    if active_pkg is not None and active_pkg != pkg:
                        if time > active_start_time:
                            raw_intervals.setdefault(active_pkg, []).append((active_start_time, time))
                        active_pkg = pkg
                        active_start_time = time
                    elif active_pkg is None:
                        active_pkg = pkg
                        active_start_time = time
            elif ev_type in (2, 23):
                if active_pkg is not None and active_pkg == pkg:
                    if time > active_start_time:
                        raw_intervals.setdefault(pkg, []).append((active_start_time, time))
                    active_pkg = None
                    active_start_time = 0
            elif ev_type in (16, 17, 26):
                if active_pkg is not None:
                    if time > active_start_time:
                        raw_intervals.setdefault(active_pkg, []).append((active_start_time, time))
                    active_pkg = None
                    active_start_time = 0

        if active_pkg is not None and end_time > active_start_time:
            ongoing = end_time - active_start_time
            if ongoing <= 30 * 60 * 1000:
                raw_intervals.setdefault(active_pkg, []).append((active_start_time, end_time))
            active_pkg = None

        return raw_intervals

if __name__ == "__main__":
    unittest.main()
