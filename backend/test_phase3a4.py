"""
test_phase3a4.py — ScreenSense Phase 3A-4: Security & Password Policy
Tests:
  - Password policy validation (min 8 chars, empty/whitespace, common weak passwords)
  - Registration enforces policy
  - Change-password enforces policy, requires current password, rejects reuse
  - Reset-password enforces policy
  - Forgot-password uses generic response (no enumeration)
  - Session security config
  - Rate limiting still active
  - Logging does not leak passwords/tokens
"""

import os
import sys
import json
import time
import secrets
import unittest

# Ensure the screensense3 directory is on the path (works when run standalone or via the runner)
_THIS_DIR = os.path.dirname(os.path.abspath(__file__))
if _THIS_DIR not in sys.path:
    sys.path.insert(0, _THIS_DIR)


os.environ.setdefault("SCREENSENSE_SECRET", "test-secret-phase3a4-xyzabc123456")
os.environ["SCREENSENSE_ENV"] = "testing"

import app as application
from app import app, validate_password_policy, COMMON_WEAK_PASSWORDS


def reset_rate_limits(client):
    client.post("/api/test/reset-rate-limits")


class TestPasswordPolicyFunction(unittest.TestCase):
    """Unit-test validate_password_policy() directly."""

    def test_rejects_none(self):
        ok, msg = validate_password_policy(None)
        self.assertFalse(ok)
        self.assertIn("empty", msg.lower())

    def test_rejects_empty_string(self):
        ok, msg = validate_password_policy("")
        self.assertFalse(ok)
        self.assertIn("empty", msg.lower())

    def test_rejects_whitespace_only(self):
        ok, msg = validate_password_policy("       ")
        self.assertFalse(ok)
        self.assertIn("empty", msg.lower())

    def test_rejects_too_short(self):
        ok, msg = validate_password_policy("abc123")
        self.assertFalse(ok)
        self.assertIn("8", msg)

    def test_rejects_exactly_7_chars(self):
        ok, msg = validate_password_policy("Ab@1234")
        self.assertFalse(ok)
        self.assertIn("8", msg)

    def test_accepts_exactly_8_chars(self):
        ok, msg = validate_password_policy("Ab@12345")
        self.assertTrue(ok)
        self.assertEqual(msg, "")

    def test_rejects_common_password_password123(self):
        ok, msg = validate_password_policy("password123")
        self.assertFalse(ok)
        self.assertIn("common", msg.lower())

    def test_rejects_common_password_12345678(self):
        ok, msg = validate_password_policy("12345678")
        self.assertFalse(ok)
        self.assertIn("common", msg.lower())

    def test_rejects_common_password_qwerty(self):
        ok, msg = validate_password_policy("qwertyuiop")
        self.assertFalse(ok)
        self.assertIn("common", msg.lower())

    def test_rejects_common_password_admin123(self):
        ok, msg = validate_password_policy("admin123")
        self.assertFalse(ok)
        self.assertIn("common", msg.lower())

    def test_rejects_screensense_password(self):
        ok, msg = validate_password_policy("screensense")
        self.assertFalse(ok)
        self.assertIn("common", msg.lower())

    def test_confirm_mismatch(self):
        ok, msg = validate_password_policy("StrongPass1!", "DifferentPass1!")
        self.assertFalse(ok)
        self.assertIn("match", msg.lower())

    def test_confirm_match(self):
        ok, msg = validate_password_policy("StrongPass1!", "StrongPass1!")
        self.assertTrue(ok)

    def test_confirm_none_skips_check(self):
        ok, msg = validate_password_policy("StrongPass1!", None)
        self.assertTrue(ok)

    def test_strong_password_accepted(self):
        ok, _ = validate_password_policy("Tr0ub4dor&3")
        self.assertTrue(ok)

    def test_common_password_set_has_entries(self):
        self.assertIn("password123", COMMON_WEAK_PASSWORDS)
        self.assertIn("12345678", COMMON_WEAK_PASSWORDS)
        self.assertIn("admin123", COMMON_WEAK_PASSWORDS)

    def test_rejects_uppercase_variant_of_common(self):
        # Policy should reject case-insensitive match
        ok, msg = validate_password_policy("Password123")
        self.assertFalse(ok)
        self.assertIn("common", msg.lower())


class TestRegistrationPasswordPolicy(unittest.TestCase):
    """Registration endpoint must enforce password policy."""

    def setUp(self):
        app.config["TESTING"] = True
        app.config["RATELIMIT_ENABLED"] = False
        self.client = app.test_client()
        reset_rate_limits(self.client)

    def _register(self, password, confirm=None, name="Test User", email=None, role="parent"):
        if email is None:
            email = f"reg_{secrets.token_hex(6)}@example.com"
        payload = {"name": name, "email": email, "password": password, "role": role}
        if confirm is not None:
            payload["confirm_password"] = confirm
        return self.client.post("/api/auth/register",
                                data=json.dumps(payload),
                                content_type="application/json")

    def test_register_rejects_short_password(self):
        r = self._register("Ab1234")
        self.assertEqual(r.status_code, 400)
        data = r.get_json()
        self.assertIn("error", data)
        self.assertIn("8", data["error"])

    def test_register_rejects_empty_password(self):
        r = self._register("")
        self.assertEqual(r.status_code, 400)

    def test_register_rejects_whitespace_password(self):
        r = self._register("        ")
        self.assertEqual(r.status_code, 400)

    def test_register_rejects_common_weak_password(self):
        r = self._register("password123")
        self.assertEqual(r.status_code, 400)
        data = r.get_json()
        self.assertIn("common", data["error"].lower())

    def test_register_rejects_mismatched_confirm(self):
        r = self._register("StrongPass1!", "DifferentPass1!")
        self.assertEqual(r.status_code, 400)
        data = r.get_json()
        self.assertIn("match", data["error"].lower())

    def test_register_accepts_strong_password(self):
        r = self._register("Tr0ub4dor&3")
        self.assertEqual(r.status_code, 201)
        data = r.get_json()
        self.assertIn("user", data)

    def test_register_accepts_exactly_8_chars(self):
        r = self._register("Ab@12345")
        self.assertEqual(r.status_code, 201)

    def test_register_rejects_admin_role(self):
        r = self._register("StrongPass1!", role="admin")
        self.assertEqual(r.status_code, 403)

    def test_register_rejects_researcher_role(self):
        r = self._register("StrongPass1!", role="researcher")
        self.assertEqual(r.status_code, 403)

    def test_register_allows_parent_role(self):
        r = self._register("StrongPass1!", role="parent")
        self.assertEqual(r.status_code, 201)

    def test_register_allows_child_role(self):
        r = self._register("StrongPass1!", role="child")
        self.assertEqual(r.status_code, 201)


class TestChangePasswordPolicy(unittest.TestCase):
    """Change-password endpoint must enforce password policy and require current password."""

    def setUp(self):
        app.config["TESTING"] = True
        app.config["RATELIMIT_ENABLED"] = False
        self.client = app.test_client()
        reset_rate_limits(self.client)

        # Register and log in a user
        self.email = f"chpw_{secrets.token_hex(6)}@example.com"
        self.password = "OriginalPass1!"
        self.client.post("/api/auth/register",
                         data=json.dumps({"name": "PwTest", "email": self.email,
                                          "password": self.password, "role": "parent"}),
                         content_type="application/json")

    def _change(self, current, new_pwd, confirm=None):
        if confirm is None:
            confirm = new_pwd
        return self.client.post("/api/auth/change-password",
                                data=json.dumps({"current_password": current,
                                                 "new_password": new_pwd,
                                                 "confirm_password": confirm}),
                                content_type="application/json")

    def test_change_requires_login(self):
        # Fresh client - not logged in
        client2 = app.test_client()
        r = client2.post("/api/auth/change-password",
                         data=json.dumps({"current_password": "x",
                                          "new_password": "StrongPass2!",
                                          "confirm_password": "StrongPass2!"}),
                         content_type="application/json")
        self.assertEqual(r.status_code, 401)

    def test_change_rejects_wrong_current(self):
        r = self._change("WrongCurrentPwd!", "NewStrongPass2!")
        self.assertEqual(r.status_code, 400)
        data = r.get_json()
        self.assertIn("incorrect", data["error"].lower())

    def test_change_rejects_short_new_password(self):
        r = self._change(self.password, "Short1")
        self.assertEqual(r.status_code, 400)
        data = r.get_json()
        self.assertIn("8", data["error"])

    def test_change_rejects_weak_new_password(self):
        r = self._change(self.password, "password123")
        self.assertEqual(r.status_code, 400)
        data = r.get_json()
        self.assertIn("common", data["error"].lower())

    def test_change_rejects_confirm_mismatch(self):
        r = self._change(self.password, "NewStrongPass2!", "DifferentNewPass2!")
        self.assertEqual(r.status_code, 400)
        data = r.get_json()
        self.assertIn("match", data["error"].lower())

    def test_change_rejects_same_as_old_password(self):
        r = self._change(self.password, self.password)
        self.assertEqual(r.status_code, 400)
        data = r.get_json()
        self.assertIn("different", data["error"].lower())

    def test_change_success(self):
        r = self._change(self.password, "BrandNewPass2!")
        self.assertEqual(r.status_code, 200)
        data = r.get_json()
        self.assertTrue(data.get("ok"))


class TestResetPasswordPolicy(unittest.TestCase):
    """Reset-password endpoint must enforce password policy."""

    def setUp(self):
        app.config["TESTING"] = True
        app.config["RATELIMIT_ENABLED"] = False
        self.client = app.test_client()
        reset_rate_limits(self.client)

        import sqlite3
        from app import DB_PATH
        self.email = f"rspw_{secrets.token_hex(6)}@example.com"
        self.client.post("/api/auth/register",
                         data=json.dumps({"name": "ResetUser", "email": self.email,
                                          "password": "InitialPass1!", "role": "parent"}),
                         content_type="application/json")

        # Manually inject a reset token
        self.raw_token = secrets.token_urlsafe(32)
        import hashlib
        from datetime import datetime, timedelta
        token_hash = hashlib.sha256(self.raw_token.encode()).hexdigest()
        expires_at = (datetime.utcnow() + timedelta(minutes=30)).isoformat()
        db = sqlite3.connect(DB_PATH)
        db.execute(
            "UPDATE users SET reset_token_hash=?, reset_token_expires_at=?, reset_token_used_at=NULL WHERE lower(email)=?",
            (token_hash, expires_at, self.email)
        )
        db.commit()
        db.close()

    def _reset(self, token, new_pwd, confirm=None):
        if confirm is None:
            confirm = new_pwd
        return self.client.post("/api/auth/reset-password",
                                data=json.dumps({"token": token,
                                                 "new_password": new_pwd,
                                                 "confirm_password": confirm}),
                                content_type="application/json")

    def test_reset_rejects_short_password(self):
        r = self._reset(self.raw_token, "Ab1234")
        self.assertEqual(r.status_code, 400)
        data = r.get_json()
        self.assertIn("8", data["error"])

    def test_reset_rejects_weak_password(self):
        r = self._reset(self.raw_token, "password123")
        self.assertEqual(r.status_code, 400)
        data = r.get_json()
        self.assertIn("common", data["error"].lower())

    def test_reset_rejects_confirm_mismatch(self):
        r = self._reset(self.raw_token, "NewStrongPass3!", "DifferentPass3!")
        self.assertEqual(r.status_code, 400)
        data = r.get_json()
        self.assertIn("match", data["error"].lower())

    def test_reset_rejects_invalid_token(self):
        r = self._reset("invalid-token-xyz", "NewStrongPass3!")
        self.assertEqual(r.status_code, 400)
        data = r.get_json()
        self.assertIn("invalid", data["error"].lower())

    def test_reset_success(self):
        r = self._reset(self.raw_token, "BrandNewReset3!")
        self.assertEqual(r.status_code, 200)
        data = r.get_json()
        self.assertTrue(data.get("ok"))

    def test_reset_token_single_use(self):
        # Use it once
        self._reset(self.raw_token, "BrandNewReset3!")
        # Second use must fail
        r = self._reset(self.raw_token, "BrandNewReset4!")
        self.assertEqual(r.status_code, 400)
        data = r.get_json()
        self.assertIn("invalid", data["error"].lower())


class TestForgotPasswordAntiEnumeration(unittest.TestCase):
    """Forgot-password must always return the same generic response."""

    def setUp(self):
        app.config["TESTING"] = True
        app.config["RATELIMIT_ENABLED"] = False
        self.client = app.test_client()
        reset_rate_limits(self.client)

    def _forgot(self, email):
        return self.client.post("/api/auth/forgot-password",
                                data=json.dumps({"email": email}),
                                content_type="application/json")

    def test_generic_response_for_nonexistent_email(self):
        r = self._forgot("definitely-not-real@nowhere.example")
        self.assertEqual(r.status_code, 200)
        data = r.get_json()
        self.assertTrue(data.get("ok"))
        self.assertIn("instructions", data.get("message", "").lower())

    def test_generic_response_for_real_email(self):
        # Register first
        email = f"fp_{secrets.token_hex(6)}@example.com"
        self.client.post("/api/auth/register",
                         data=json.dumps({"name": "FP User", "email": email,
                                          "password": "StrongPass1!", "role": "parent"}),
                         content_type="application/json")
        r = self._forgot(email)
        self.assertEqual(r.status_code, 200)
        data = r.get_json()
        self.assertTrue(data.get("ok"))

    def test_same_message_for_both(self):
        r1 = self._forgot("nonexistent@example.com")
        real_email = f"fp2_{secrets.token_hex(6)}@example.com"
        self.client.post("/api/auth/register",
                         data=json.dumps({"name": "FP User2", "email": real_email,
                                          "password": "StrongPass1!", "role": "parent"}),
                         content_type="application/json")
        r2 = self._forgot(real_email)
        self.assertEqual(r1.get_json()["message"], r2.get_json()["message"])


class TestSessionSecurity(unittest.TestCase):
    """Verify session cookie configuration."""

    def test_httponly_enabled(self):
        self.assertTrue(app.config.get("SESSION_COOKIE_HTTPONLY"))

    def test_samesite_lax(self):
        self.assertEqual(app.config.get("SESSION_COOKIE_SAMESITE"), "Lax")

    def test_session_lifetime_configured(self):
        from datetime import timedelta
        lifetime = app.config.get("PERMANENT_SESSION_LIFETIME")
        self.assertIsNotNone(lifetime)
        self.assertGreaterEqual(lifetime, timedelta(days=1))


class TestPasswordNotLeakedInErrors(unittest.TestCase):
    """Password and token values must never appear in API responses."""

    def setUp(self):
        app.config["TESTING"] = True
        app.config["RATELIMIT_ENABLED"] = False
        self.client = app.test_client()
        reset_rate_limits(self.client)

    def test_register_error_does_not_echo_password(self):
        pwd = "password123"
        r = self.client.post("/api/auth/register",
                             data=json.dumps({"name": "T", "email": "t@t.com",
                                              "password": pwd, "role": "parent"}),
                             content_type="application/json")
        self.assertNotIn(pwd, r.get_data(as_text=True))

    def test_change_password_error_does_not_echo_password(self):
        # Try change password without login - just check no reflection
        r = self.client.post("/api/auth/change-password",
                             data=json.dumps({"current_password": "short",
                                              "new_password": "password123",
                                              "confirm_password": "password123"}),
                             content_type="application/json")
        response_text = r.get_data(as_text=True)
        self.assertNotIn("password123", response_text)
        self.assertNotIn("short", response_text)


class TestRateLimitingStillActive(unittest.TestCase):
    """Phase 3A-3 rate limits must remain active with RATELIMIT_ENABLED=True."""

    def setUp(self):
        app.config["TESTING"] = True
        app.config["RATELIMIT_ENABLED"] = True
        self.client = app.test_client()
        reset_rate_limits(self.client)

    def tearDown(self):
        app.config["RATELIMIT_ENABLED"] = False
        reset_rate_limits(self.client)

    def test_register_rate_limit_enforced(self):
        """After 3 attempts, next attempt should be rate-limited (429)."""
        email_base = f"rl_{secrets.token_hex(4)}"
        for i in range(3):
            self.client.post("/api/auth/register",
                             data=json.dumps({"name": "RL",
                                              "email": f"{email_base}_{i}@example.com",
                                              "password": "StrongPass1!", "role": "parent"}),
                             content_type="application/json")
        r = self.client.post("/api/auth/register",
                             data=json.dumps({"name": "RL",
                                              "email": f"{email_base}_4@example.com",
                                              "password": "StrongPass1!", "role": "parent"}),
                             content_type="application/json")
        self.assertEqual(r.status_code, 429)
        self.assertIn("Retry-After", r.headers)


if __name__ == "__main__":
    unittest.main(verbosity=2)
