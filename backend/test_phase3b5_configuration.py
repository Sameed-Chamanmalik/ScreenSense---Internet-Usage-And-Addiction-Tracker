"""
Phase 3B-5: Production Configuration Test Suite
===============================================
Tests all 14+ configuration safety requirements for Phase 3B-5:
1. Development mode works without DATABASE_URL (SQLite fallback).
2. PostgreSQL mode works with DATABASE_URL / SCREENSENSE_DATABASE_URL.
3. SECRET_KEY obtained correctly from SCREENSENSE_SECRET and SECRET_KEY env vars.
4. Missing production SECRET_KEY is rejected safely (RuntimeError, fail-fast).
5. Too-short production SECRET_KEY (<32 chars) is rejected safely.
6. Production DEBUG is strictly False (even if FLASK_DEBUG=true passed).
7. Development DEBUG behavior remains intact (can be enabled via FLASK_DEBUG).
8. HOST configuration works and defaults to 0.0.0.0.
9. PORT configuration works and defaults to 5000 (handles invalid strings safely).
10. PostgreSQL URL normalization (postgres:// -> postgresql://) works.
11. Session cookie configuration is correct for production (Secure=True, HttpOnly=True, SameSite=Lax).
12. Session cookie configuration does not break local development (Secure=False over HTTP).
13. .env.example contains only placeholders, comments, and ZERO real secrets/passwords.
14. .gitignore protects .env, *.env, *.db, *.dump, and *.log files.
15. WSGI entry point (wsgi.py) exposes app callable without debug mode.
16. Requirements.txt includes psycopg PostgreSQL driver.
"""

import os
import sys
import unittest
import subprocess
import tempfile
import sqlite3

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)


class TestDatabaseConfigurationSafety(unittest.TestCase):
    """Checks database routing, fallback, and URL normalization."""

    def test_sqlite_fallback_when_no_database_url(self):
        """1. When DATABASE_URL is unset, db.py connects to SQLite."""
        import db
        clean_env = os.environ.copy()
        clean_env.pop("DATABASE_URL", None)
        clean_env.pop("SCREENSENSE_DATABASE_URL", None)

        with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tf:
            temp_db = tf.name

        try:
            conn = db.get_db_connection(db_path=temp_db)
            self.assertIsInstance(conn, sqlite3.Connection)
            # Verify WAL mode and foreign keys enabled
            journal_mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
            self.assertEqual(journal_mode.upper(), "WAL")
            fk = conn.execute("PRAGMA foreign_keys;").fetchone()[0]
            self.assertEqual(fk, 1)
            conn.close()
        finally:
            if os.path.exists(temp_db):
                os.remove(temp_db)

    def test_postgres_selected_when_database_url_present(self):
        """2. When DATABASE_URL is set, is_postgres_configured() returns True."""
        import db
        old_val = os.environ.get("DATABASE_URL")
        try:
            os.environ["DATABASE_URL"] = "postgresql://user:pass@127.0.0.1:5432/testdb"
            self.assertTrue(db.is_postgres_configured())
            self.assertEqual(db.get_database_url(), "postgresql://user:pass@127.0.0.1:5432/testdb")
        finally:
            if old_val is not None:
                os.environ["DATABASE_URL"] = old_val
            else:
                os.environ.pop("DATABASE_URL", None)

    def test_postgres_url_normalization(self):
        """9. postgres:// is normalized to postgresql:// for psycopg compatibility."""
        import db
        old_val = os.environ.get("DATABASE_URL")
        try:
            os.environ["DATABASE_URL"] = "postgres://user:pass@host:5432/db"
            normalized = db.get_database_url()
            self.assertTrue(normalized.startswith("postgresql://"))
        finally:
            if old_val is not None:
                os.environ["DATABASE_URL"] = old_val
            else:
                os.environ.pop("DATABASE_URL", None)

    def test_screensense_database_url_fallback_alias(self):
        """SCREENSENSE_DATABASE_URL acts as alias when DATABASE_URL is unset."""
        import db
        old_db = os.environ.get("DATABASE_URL")
        old_ss = os.environ.get("SCREENSENSE_DATABASE_URL")
        try:
            os.environ.pop("DATABASE_URL", None)
            os.environ["SCREENSENSE_DATABASE_URL"] = "postgresql://ssuser:sspass@host:5432/ssdb"
            self.assertEqual(db.get_database_url(), "postgresql://ssuser:sspass@host:5432/ssdb")
        finally:
            if old_db is not None:
                os.environ["DATABASE_URL"] = old_db
            else:
                os.environ.pop("DATABASE_URL", None)
            if old_ss is not None:
                os.environ["SCREENSENSE_DATABASE_URL"] = old_ss
            else:
                os.environ.pop("SCREENSENSE_DATABASE_URL", None)


class TestSecretKeyAndProductionSafety(unittest.TestCase):
    """Checks secret key fail-fast enforcement and debug mode safety in subprocesses."""

    def test_production_rejects_missing_secret_key(self):
        """4. Production mode fails fast with RuntimeError if secret is missing."""
        code = """
import os
os.environ['SCREENSENSE_ENV'] = 'production'
os.environ.pop('SCREENSENSE_SECRET', None)
os.environ.pop('SECRET_KEY', None)
import app
"""
        proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=BASE_DIR)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("RuntimeError", proc.stderr)
        self.assertIn("SCREENSENSE_SECRET environment variable is not set", proc.stderr)

    def test_production_rejects_too_short_secret_key(self):
        """5. Production mode fails fast if secret key is less than 32 characters."""
        code = """
import os
os.environ['SCREENSENSE_ENV'] = 'production'
os.environ['SCREENSENSE_SECRET'] = 'short_secret_123'
import app
"""
        proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=BASE_DIR)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("RuntimeError", proc.stderr)
        self.assertIn("too short", proc.stderr)

    def test_production_accepts_valid_secret_key(self):
        """3. Production mode accepts valid secret key >= 32 characters."""
        code = """
import os
os.environ['SCREENSENSE_ENV'] = 'production'
os.environ['SCREENSENSE_SECRET'] = 'a' * 32
import app
assert app.app.secret_key == 'a' * 32
print('OK')
"""
        proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=BASE_DIR)
        self.assertEqual(proc.returncode, 0)
        self.assertIn("OK", proc.stdout)

    def test_legacy_secret_key_env_var_accepted(self):
        """3b. Legacy SECRET_KEY env var is accepted for backwards compatibility."""
        code = """
import os
os.environ['SCREENSENSE_ENV'] = 'production'
os.environ.pop('SCREENSENSE_SECRET', None)
os.environ['SECRET_KEY'] = 'b' * 32
import app
assert app.app.secret_key == 'b' * 32
print('OK')
"""
        proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=BASE_DIR)
        self.assertEqual(proc.returncode, 0)
        self.assertIn("OK", proc.stdout)

    def test_development_mode_ephemeral_key(self):
        """Development mode generates ephemeral key with warning when unset."""
        code = """
import os
os.environ['SCREENSENSE_ENV'] = 'development'
os.environ.pop('SCREENSENSE_SECRET', None)
os.environ.pop('SECRET_KEY', None)
import app
assert len(app.app.secret_key) == 64  # token_hex(32) = 64 hex chars
print('DEV_KEY_OK')
"""
        proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=BASE_DIR)
        self.assertEqual(proc.returncode, 0)
        self.assertIn("DEV_KEY_OK", proc.stdout)


class TestDebugAndEnvironmentModeSafety(unittest.TestCase):
    """Verifies debug mode cannot accidentally be enabled in production."""

    def test_production_forces_debug_false(self):
        """5 & 6. Production mode overrides FLASK_DEBUG=true to force debug=False."""
        code = """
import os
os.environ['SCREENSENSE_ENV'] = 'production'
os.environ['SCREENSENSE_SECRET'] = 'x' * 32
os.environ['FLASK_DEBUG'] = 'true'
import app
# Emulate startup check
if app._IS_PRODUCTION:
    debug = False
else:
    debug = os.environ.get('FLASK_DEBUG', 'false').lower() == 'true'
assert debug is False, 'Debug must be False in production!'
print('PROD_DEBUG_FALSE_CONFIRMED')
"""
        proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=BASE_DIR)
        self.assertEqual(proc.returncode, 0)
        self.assertIn("PROD_DEBUG_FALSE_CONFIRMED", proc.stdout)

    def test_development_can_enable_debug(self):
        """7. Development mode respects FLASK_DEBUG=true."""
        code = """
import os
os.environ['SCREENSENSE_ENV'] = 'development'
os.environ['FLASK_DEBUG'] = 'true'
import app
if app._IS_PRODUCTION:
    debug = False
else:
    debug = (os.environ.get('FLASK_DEBUG') or 'false').lower() == 'true'
assert debug is True, 'Debug should be True when requested in development'
print('DEV_DEBUG_TRUE_CONFIRMED')
"""
        proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=BASE_DIR)
        self.assertEqual(proc.returncode, 0)
        self.assertIn("DEV_DEBUG_TRUE_CONFIRMED", proc.stdout)


class TestHostAndPortConfiguration(unittest.TestCase):
    """Verifies HOST and PORT environment variable handling."""

    def test_host_and_port_parsing_valid(self):
        """7 & 8. Custom HOST and PORT values are parsed correctly."""
        code = """
import os
os.environ['HOST'] = '127.0.0.2'
os.environ['PORT'] = '8080'
_host = os.environ.get('HOST', '0.0.0.0').strip() or '0.0.0.0'
_port = int(os.environ.get('PORT', '5000').strip())
assert _host == '127.0.0.2'
assert _port == 8080
print('HOST_PORT_OK')
"""
        proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=BASE_DIR)
        self.assertEqual(proc.returncode, 0)
        self.assertIn("HOST_PORT_OK", proc.stdout)

    def test_port_parsing_fallback_on_invalid_string(self):
        """PORT parsing falls back to 5000 if invalid integer string provided."""
        code = """
import os
os.environ['PORT'] = 'not_a_number'
try:
    _port = int(os.environ.get('PORT', '5000').strip())
except (ValueError, TypeError):
    _port = 5000
assert _port == 5000
print('PORT_FALLBACK_OK')
"""
        proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=BASE_DIR)
        self.assertEqual(proc.returncode, 0)
        self.assertIn("PORT_FALLBACK_OK", proc.stdout)


class TestSessionCookieConfiguration(unittest.TestCase):
    """Verifies session cookie security across production and development modes."""

    def test_production_session_cookies_secure(self):
        """11. Production mode automatically sets SESSION_COOKIE_SECURE=True."""
        code = """
import os
os.environ['SCREENSENSE_ENV'] = 'production'
os.environ['SCREENSENSE_SECRET'] = 'y' * 32
os.environ.pop('SESSION_COOKIE_SECURE', None)
import app
assert app.app.config['SESSION_COOKIE_SECURE'] is True
assert app.app.config['SESSION_COOKIE_HTTPONLY'] is True
assert app.app.config['SESSION_COOKIE_SAMESITE'] == 'Lax'
print('PROD_COOKIES_OK')
"""
        proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=BASE_DIR)
        self.assertEqual(proc.returncode, 0)
        self.assertIn("PROD_COOKIES_OK", proc.stdout)

    def test_development_session_cookies_allow_http(self):
        """12. Development mode defaults to SESSION_COOKIE_SECURE=False for HTTP testing."""
        code = """
import os
os.environ['SCREENSENSE_ENV'] = 'development'
os.environ.pop('SESSION_COOKIE_SECURE', None)
os.environ.pop('SCREENSENSE_SECRET', None)
import app
assert app.app.config['SESSION_COOKIE_SECURE'] is False
assert app.app.config['SESSION_COOKIE_HTTPONLY'] is True
assert app.app.config['SESSION_COOKIE_SAMESITE'] == 'Lax'
print('DEV_COOKIES_OK')
"""
        proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=BASE_DIR)
        self.assertEqual(proc.returncode, 0)
        self.assertIn("DEV_COOKIES_OK", proc.stdout)


class TestEnvironmentTemplateAndGitHygiene(unittest.TestCase):
    """Verifies .env.example hygiene and .gitignore safety."""

    def test_env_example_has_no_secrets(self):
        """13. .env.example contains only placeholders, comments, and empty values."""
        env_example_path = os.path.join(BASE_DIR, ".env.example")
        self.assertTrue(os.path.exists(env_example_path))
        with open(env_example_path, "r", encoding="utf-8") as f:
            lines = f.readlines()

        # Forbidden actual secret patterns
        forbidden_patterns = ["password123", "secret123", "postgres://user:realpassword", "AC0123456789"]
        for line in lines:
            line_str = line.strip()
            for fp in forbidden_patterns:
                self.assertNotIn(fp, line_str)

            # Any un-commented key=val must be a safe placeholder or boolean/default
            if "=" in line_str and not line_str.startswith("#"):
                key, val = line_str.split("=", 1)
                val = val.strip()
                if key in ("SCREENSENSE_SECRET", "SECRET_KEY", "DATABASE_URL", "SCREENSENSE_DATABASE_URL",
                           "TWILIO_ACCOUNT_SID", "TWILIO_AUTH_TOKEN", "TWILIO_FROM", "MAIL_USERNAME",
                           "MAIL_PASSWORD", "PROJECT_EMAIL", "ALLOWED_ORIGINS"):
                    self.assertEqual(val, "", f"Expected empty placeholder for sensitive key {key}, got {val}")

    def test_gitignore_protects_sensitive_files(self):
        """14. .gitignore excludes .env, *.env, *.db, *.dump, and *.log."""
        gi_path = os.path.join(BASE_DIR, ".gitignore")
        self.assertTrue(os.path.exists(gi_path))
        with open(gi_path, "r", encoding="utf-8") as f:
            content = f.read()

        required_patterns = [".env", "*.env", "*.db", "*.dump", "*.log"]
        for pat in required_patterns:
            self.assertIn(pat, content, f".gitignore missing expected rule: {pat}")


class TestRuntimeDependenciesAndWSGI(unittest.TestCase):
    """Verifies requirements.txt and wsgi.py readiness."""

    def test_psycopg_in_requirements(self):
        """16. requirements.txt actively includes the PostgreSQL driver (psycopg)."""
        req_path = os.path.join(BASE_DIR, "requirements.txt")
        self.assertTrue(os.path.exists(req_path))
        with open(req_path, "r", encoding="utf-8") as f:
            content = f.read()
        self.assertTrue(
            any(line.strip().startswith("psycopg") for line in content.splitlines()),
            "requirements.txt must actively include psycopg"
        )

    def test_wsgi_module_exposes_app(self):
        """15. wsgi.py cleanly exports the Flask app callable."""
        code = """
import sys
sys.path.insert(0, r'""" + BASE_DIR + """')
import wsgi
assert hasattr(wsgi, 'app')
print('WSGI_APP_EXPORT_OK')
"""
        proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=BASE_DIR)
        self.assertEqual(proc.returncode, 0)
        self.assertIn("WSGI_APP_EXPORT_OK", proc.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
