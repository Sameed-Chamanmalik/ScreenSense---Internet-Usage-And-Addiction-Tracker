"""
ScreenSense - Internet Usage & Addiction Tracker
Digital Wellbeing, Sleep Analysis & Parental Control Platform
Backend: Flask + SQLite (WAL) + Session cookie auth (NO JWT)
"""

import os
import sys
import csv
import io
import json
import math
import random
import secrets
import hashlib
import sqlite3
import smtplib
import time
import threading
import logging
from logging.handlers import RotatingFileHandler
from datetime import datetime, timedelta, date
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from functools import wraps

from flask import (
    Flask, g, jsonify, request, session,
    render_template, redirect, url_for, Response
)
from werkzeug.security import generate_password_hash, check_password_hash

from db import get_db_connection, is_postgres_configured

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "screensense.db")

app = Flask(__name__)

# --------------------------------------------------------------------------
# SECURITY CONFIGURATION — all secrets from environment variables only
# --------------------------------------------------------------------------
#
# Environment detection:
#   SCREENSENSE_ENV=production  → production mode (fail-fast if secret missing)
#   SCREENSENSE_ENV=<anything>  → development/test mode (ephemeral key allowed)
#   (unset)                     → development/test mode
#
# Required production environment variable:
#   SCREENSENSE_SECRET — minimum 32-character random string.
#   Generate with: python -c "import secrets; print(secrets.token_hex(32))"
#   NEVER commit a real value to source control.
#
_env = (os.environ.get("SCREENSENSE_ENV") or os.environ.get("FLASK_ENV") or "development").strip().lower()
_IS_PRODUCTION = (_env == "production")

# Accept SCREENSENSE_SECRET (preferred) or legacy SECRET_KEY env var so that
# existing test suites that set SECRET_KEY continue to work without modification.
_secret = os.environ.get("SCREENSENSE_SECRET") or os.environ.get("SECRET_KEY")

if _IS_PRODUCTION:
    if not _secret:
        raise RuntimeError(
            "[ScreenSense] FATAL: SCREENSENSE_SECRET environment variable is not set. "
            "Production deployments must supply an explicit secret key (minimum 32 characters). "
            "Generate one with: python -c \"import secrets; print(secrets.token_hex(32))\"\n"
            "Set it as an environment variable and restart the application."
        )
    if len(_secret) < 32:
        raise RuntimeError(
            "[ScreenSense] FATAL: SCREENSENSE_SECRET is too short (got %d chars, need >=32). "
            "Generate a new key with: python -c \"import secrets; print(secrets.token_hex(32))\"" % len(_secret)
        )
else:
    # Development / test mode — fall back to an ephemeral random key if nothing is set.
    # Sessions will not survive restarts.  This is intentional for local dev.
    if not _secret:
        import warnings
        warnings.warn(
            "[ScreenSense] SCREENSENSE_SECRET is not set — using an ephemeral random key. "
            "Sessions will not survive restarts.  This is safe for development only. "
            "Set SCREENSENSE_ENV=production and SCREENSENSE_SECRET in production.",
            stacklevel=2
        )
        _secret = secrets.token_hex(32)

app.secret_key = _secret

# Cookie security — set SESSION_COOKIE_SECURE=true in production (HTTPS only)
_secure_cookies_env = os.environ.get("SESSION_COOKIE_SECURE")
if _secure_cookies_env is not None:
    _secure_cookies = _secure_cookies_env.strip().lower() in ("true", "1", "yes")
else:
    _secure_cookies = _IS_PRODUCTION

app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=_secure_cookies,
    PERMANENT_SESSION_LIFETIME=timedelta(days=14),
    JSON_SORT_KEYS=False,
)

# --------------------------------------------------------------------------
# CENTRALIZED APPLICATION LOGGING & OBSERVABILITY
# --------------------------------------------------------------------------
_LOG_LEVEL_NAME = os.environ.get("SCREENSENSE_LOG_LEVEL", "").strip().upper()
if not _LOG_LEVEL_NAME:
    _LOG_LEVEL = logging.INFO
else:
    _LOG_LEVEL = getattr(logging, _LOG_LEVEL_NAME, logging.INFO)

logger = logging.getLogger("screensense")
logger.setLevel(_LOG_LEVEL)

# Avoid duplicate handlers if app is re-imported
if not logger.handlers:
    _formatter = logging.Formatter(
        "%(asctime)s [%(levelname)s] screensense: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S"
    )
    _console_handler = logging.StreamHandler(sys.stdout)
    _console_handler.setFormatter(_formatter)
    logger.addHandler(_console_handler)

    _log_file = os.environ.get("SCREENSENSE_LOG_FILE", "").strip()
    if _log_file:
        try:
            _file_handler = RotatingFileHandler(
                _log_file,
                maxBytes=5 * 1024 * 1024,  # 5 MB max per file
                backupCount=3,
                encoding="utf-8"
            )
            _file_handler.setFormatter(_formatter)
            logger.addHandler(_file_handler)
        except Exception as _ex:
            logger.warning("Could not initialize file log handler: %s", _ex)


def log_security_event(event_name: str, **kwargs):
    """
    Log security-relevant events with structured, sanitized metadata.
    NEVER logs passwords, reset tokens, session cookies, or secrets.
    """
    sanitized = {}
    for k, v in kwargs.items():
        # Defensive scrub of any accidental sensitive kwargs
        if any(secret_term in k.lower() for secret_term in ("password", "token", "secret", "cookie", "auth")):
            continue
        sanitized[k] = v

    meta_parts = [f"event={event_name}"]
    for k, v in sanitized.items():
        meta_parts.append(f"{k}={v}")

    msg = "security_event " + " ".join(meta_parts)
    if any(term in event_name for term in ("failure", "rejected", "unauthorized", "failed", "exceeded")):
        logger.warning(msg)
    else:
        logger.info(msg)


# --------------------------------------------------------------------------
# RATE LIMITING & ABUSE PROTECTION
# --------------------------------------------------------------------------
class SlidingWindowLimiter:
    """
    Thread-safe, in-memory sliding window rate limiter with bounded memory
    and automatic periodic cleanup of expired entries.
    """
    def __init__(self):
        self._lock = threading.Lock()
        self._store = {}  # key -> list of timestamp floats
        self._last_cleanup = time.time()

    def parse_limit(self, limit_str: str, default_count: int, default_window: int = 60):
        """
        Parses limit expressions such as '10/minute', '5/second', '100/hour', or '10'.
        Returns (max_requests: int, window_seconds: int).
        """
        if not limit_str:
            return default_count, default_window
        limit_str = str(limit_str).strip().lower()
        if "/" in limit_str:
            parts = limit_str.split("/")
            try:
                count = int(parts[0].strip())
            except ValueError:
                count = default_count
            unit = parts[1].strip()
            if unit in ("s", "sec", "second"):
                window = 1
            elif unit in ("m", "min", "minute"):
                window = 60
            elif unit in ("h", "hr", "hour"):
                window = 3600
            elif unit in ("d", "day"):
                window = 86400
            else:
                try:
                    window = int(unit)
                except ValueError:
                    window = default_window
            return count, window
        else:
            try:
                return int(limit_str), default_window
            except ValueError:
                return default_count, default_window

    def is_rate_limited(self, key: str, max_requests: int, window_seconds: int) -> tuple[bool, int]:
        """
        Checks if key has exceeded max_requests in the rolling window_seconds.
        Records current timestamp if within limits.
        Returns: (is_limited: bool, retry_after: int)
        """
        now = time.time()
        with self._lock:
            # Periodic cleanup of expired keys every 60s or if store grows large
            if now - self._last_cleanup > 60 or len(self._store) > 10000:
                self._cleanup(now)

            timestamps = self._store.get(key, [])
            cutoff = now - window_seconds
            timestamps = [t for t in timestamps if t > cutoff]

            if len(timestamps) >= max_requests:
                oldest = timestamps[0]
                retry_after = max(1, int(oldest + window_seconds - now))
                self._store[key] = timestamps
                return True, retry_after

            timestamps.append(now)
            self._store[key] = timestamps
            return False, 0

    def _cleanup(self, now: float):
        self._last_cleanup = now
        cutoff = now - 3600  # Prune keys untouched for over 1 hour
        keys_to_delete = []
        for k, ts_list in self._store.items():
            valid_ts = [t for t in ts_list if t > cutoff]
            if not valid_ts:
                keys_to_delete.append(k)
            else:
                self._store[k] = valid_ts
        for k in keys_to_delete:
            del self._store[k]

    def reset(self):
        """Clears all rate limit windows (useful for testing)."""
        with self._lock:
            self._store.clear()
            self._last_cleanup = time.time()


_rate_limiter = SlidingWindowLimiter()


def rate_limit(env_var_name: str, default_limit: str = "5/minute", key_func=None):
    """
    Decorator enforcing per-endpoint sliding window rate limits.
    Configured via environment variable with sensible fallback defaults.
    Emits 429 Too Many Requests with Retry-After header and logs security event.
    """
    def decorator(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            if app.config.get("RATELIMIT_ENABLED") is False:
                return fn(*args, **kwargs)
            if app.config.get("TESTING") is True and not app.config.get("RATELIMIT_ENABLED"):
                return fn(*args, **kwargs)
            if os.environ.get("SCREENSENSE_RATE_LIMIT_ENABLED", "1").lower() in ("0", "false", "no", "off"):
                return fn(*args, **kwargs)

            limit_val = os.environ.get(env_var_name, default_limit)
            max_requests, window_seconds = _rate_limiter.parse_limit(limit_val, default_count=5, default_window=60)

            client_ip = request.remote_addr or "unknown"
            if key_func:
                key = key_func(request, client_ip)
            else:
                key = f"{request.endpoint or request.path}:{client_ip}"

            is_limited, retry_after = _rate_limiter.is_rate_limited(key, max_requests, window_seconds)
            if is_limited:
                log_security_event(
                    "rate_limit_exceeded",
                    endpoint=request.path,
                    client_ip=client_ip,
                    retry_after=retry_after
                )
                resp = jsonify({
                    "ok": False,
                    "error": "Too many requests. Please try again later."
                })
                resp.status_code = 429
                resp.headers["Retry-After"] = str(retry_after)
                return resp

            return fn(*args, **kwargs)
        return wrapper
    return decorator


@app.route("/api/test/reset-rate-limits", methods=["POST"])
def test_reset_rate_limits():
    """Test helper to reset in-memory rate limits (only active in non-production)."""
    if os.environ.get("SCREENSENSE_ENV") == "production" or os.environ.get("FLASK_ENV") == "production":
        return jsonify({"ok": False, "error": "Not available in production"}), 403
    _rate_limiter.reset()
    return jsonify({"ok": True, "message": "Rate limits reset"})


# --------------------------------------------------------------------------
# PASSWORD POLICY & VALIDATION (Phase 3A-4)
# --------------------------------------------------------------------------
COMMON_WEAK_PASSWORDS = {
    "password",
    "password1",
    "password123",
    "12345678",
    "123456789",
    "1234567890",
    "qwertyuiop",
    "qwerty123",
    "qwerty1234",
    "qwerty",
    "abcdefgh",
    "admin123",
    "admin1234",
    "screensense",
    "screensense123",
    "letmein123",
    "welcome123",
}


def validate_password_policy(pwd: str, confirm_pwd: str = None) -> tuple[bool, str]:
    """
    Server-side password policy validation (Phase 3A-4):
    - Rejects empty, None, or whitespace-only passwords
    - Minimum 8 characters
    - Rejects known common weak passwords
    - Validates confirmation match if confirm_pwd is provided
    Returns: (is_valid: bool, error_message: str)
    """
    if pwd is None or not str(pwd).strip():
        return False, "Password cannot be empty or contain only whitespace"

    if len(pwd) < 8:
        return False, "Password must be at least 8 characters long"

    if pwd.strip().lower() in COMMON_WEAK_PASSWORDS:
        return False, "Password is too common or easily guessed. Please choose a stronger password."

    if confirm_pwd is not None and confirm_pwd != pwd:
        return False, "Passwords do not match"

    return True, ""


# Twilio SMS — credentials from environment only, no hardcoded fallbacks
TWILIO_ACCOUNT_SID = os.environ.get("TWILIO_ACCOUNT_SID") or None
TWILIO_AUTH_TOKEN  = os.environ.get("TWILIO_AUTH_TOKEN")  or None
TWILIO_FROM        = os.environ.get("TWILIO_FROM")        or None

# SMTP email — credentials from environment only, no hardcoded fallbacks
MAIL_USERNAME  = os.environ.get("MAIL_USERNAME")  or None
MAIL_PASSWORD  = os.environ.get("MAIL_PASSWORD")  or None
MAIL_SERVER    = os.environ.get("MAIL_SERVER",  "smtp.gmail.com")
MAIL_PORT      = int(os.environ.get("MAIL_PORT", "587"))
PROJECT_EMAIL  = os.environ.get("PROJECT_EMAIL") or None

# CORS allowed origins — comma-separated list in env var.
# Device API endpoints (X-Device-Token) don't use cookies so they don't
# need strict origin filtering, but we still set explicit origins rather
# than wildcard '*' to avoid credential-leaking CORS for session endpoints.
# In development leave ALLOWED_ORIGINS unset and all origins are allowed
# (matching the original behaviour). In production set it explicitly.
_cors_env = os.environ.get("ALLOWED_ORIGINS", "").strip()
ALLOWED_ORIGINS = [o.strip() for o in _cors_env.split(",") if o.strip()] if _cors_env else []

CATEGORIES = ["Social Media", "Video", "Games", "Productivity", "Education", "Other"]

APP_CATALOG = [
    ("Instagram", "Social Media", "📸"),
    ("YouTube", "Video", "📺"),
    ("WhatsApp", "Social Media", "💬"),
    ("Chrome", "Productivity", "🌐"),
    ("Netflix", "Video", "🎬"),
    ("Free Fire", "Games", "🎮"),
    ("Snapchat", "Social Media", "👻"),
    ("Google Classroom", "Education", "🎓"),
    ("Spotify", "Other", "🎵"),
    ("VS Code", "Productivity", "💻"),
    ("TikTok", "Social Media", "📱"),
    ("Roblox", "Games", "🕹️"),
    ("Discord", "Social Media", "🎧"),
    ("Zoom", "Productivity", "📹"),
]


# --------------------------------------------------------------------------
# DATABASE CONNECTION & SCHEMA
# --------------------------------------------------------------------------
def get_db():
    """
    Returns the per-request database connection.

    Routing logic (Phase 3B-2):
      - DATABASE_URL / SCREENSENSE_DATABASE_URL set  →  PostgreSQL (production)
      - Not set                                       →  SQLite WAL mode (development/test)

    All application code continues to use get_db() unchanged.
    """
    if "db" not in g:
        g.db = get_db_connection(db_path=DB_PATH)
    return g.db


@app.teardown_appcontext
def close_db(exc):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def _cors_origin_for(req):
    """
    Return the appropriate Access-Control-Allow-Origin value for a request.

    Rules:
    - If ALLOWED_ORIGINS is empty (dev / unset): echo back the request Origin
      so every origin is allowed — preserves original development behaviour.
    - If ALLOWED_ORIGINS is set: only echo the request Origin when it is in
      the allow-list, otherwise return the first entry as a safe default.
    - The Android app and Chrome extension use X-Device-Token (not cookies) so
      they work regardless of the origin header value.
    """
    req_origin = req.headers.get("Origin", "")
    if not ALLOWED_ORIGINS:
        # Dev mode: allow any origin
        return req_origin or "*"
    if req_origin in ALLOWED_ORIGINS:
        return req_origin
    return ALLOWED_ORIGINS[0]


@app.before_request
def handle_cors_preflight():
    g._request_start_time = time.time()
    if request.method == "OPTIONS":
        res = Response(status=200)
        res.headers["Access-Control-Allow-Origin"] = _cors_origin_for(request)
        res.headers["Access-Control-Allow-Methods"] = "GET, POST, PUT, DELETE, OPTIONS"
        res.headers["Access-Control-Allow-Headers"] = "Content-Type, X-Device-Token, Authorization, X-Requested-With"
        if ALLOWED_ORIGINS:
            res.headers["Vary"] = "Origin"
        return res


@app.after_request
def add_cors_and_security_headers(response):
    # --- Request Observability for API & Health endpoints ---
    if request.path.startswith("/api/") or request.path == "/health":
        start_time = getattr(g, "_request_start_time", None)
        duration_ms = round((time.time() - start_time) * 1000, 2) if start_time else 0.0
        role = session.get("role") or (getattr(g, "user", {}).get("role") if hasattr(g, "user") and isinstance(g.user, dict) else None) or "anonymous"
        user_id = session.get("uid") or (getattr(g, "user", {}).get("id") if hasattr(g, "user") and isinstance(g.user, dict) else None)
        client_ip = request.remote_addr or "unknown"
        logger.info(
            "request method=%s path=%s status=%s duration_ms=%.1f role=%s user_id=%s client_ip=%s",
            request.method,
            request.path,
            response.status_code,
            duration_ms,
            role,
            user_id if user_id is not None else "none",
            client_ip
        )

    # --- CORS ---
    response.headers["Access-Control-Allow-Origin"] = _cors_origin_for(request)
    response.headers["Access-Control-Allow-Methods"] = "GET, POST, PUT, DELETE, OPTIONS"
    response.headers["Access-Control-Allow-Headers"] = "Content-Type, X-Device-Token, Authorization, X-Requested-With"
    if ALLOWED_ORIGINS:
        response.headers["Vary"] = "Origin"

    # --- Security Headers ---
    # Prevent MIME-type sniffing
    response.headers["X-Content-Type-Options"] = "nosniff"
    # Block clickjacking — allow same-origin frames only
    response.headers["X-Frame-Options"] = "SAMEORIGIN"
    # Limit Referer leakage to same-origin on cross-origin requests
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    # Content-Security-Policy:
    csp = (
        "default-src 'self'; "
        "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
        "font-src 'self' https://fonts.gstatic.com; "
        "img-src 'self' data:; "
        "connect-src 'self'; "
        "object-src 'none'; "
        "frame-ancestors 'self';"
    )
    response.headers["Content-Security-Policy"] = csp

    return response


SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    email TEXT NOT NULL UNIQUE,
    password TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'parent',
    age_group TEXT DEFAULT 'adult',
    daily_goal REAL DEFAULT 4.0,
    weekly_goal REAL DEFAULT 28.0,
    bedtime TEXT DEFAULT '23:00',
    wake_time TEXT DEFAULT '07:00',
    phone TEXT DEFAULT '',
    is_active INTEGER DEFAULT 1,
    reset_token_hash TEXT DEFAULT NULL,
    reset_token_expires_at TEXT DEFAULT NULL,
    reset_token_used_at TEXT DEFAULT NULL,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS devices (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    child_id INTEGER,
    device_name TEXT NOT NULL,
    device_type TEXT DEFAULT 'phone',
    device_token TEXT NOT NULL UNIQUE,
    device_uuid TEXT DEFAULT '',
    os_version TEXT DEFAULT '',
    is_online INTEGER DEFAULT 0,
    last_seen TEXT,
    battery INTEGER DEFAULT 100,
    active_app TEXT DEFAULT '',
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY (child_id) REFERENCES children(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS children (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    parent_id INTEGER NOT NULL,
    name TEXT NOT NULL,
    age INTEGER DEFAULT 12,
    device_id INTEGER,
    device TEXT DEFAULT '',
    avatar TEXT DEFAULT '🧒',
    pin TEXT DEFAULT '0000',
    user_id INTEGER,
    bedtime_lock INTEGER DEFAULT 0,
    content_filter INTEGER DEFAULT 0,
    screen_off INTEGER DEFAULT 0,
    email_report INTEGER DEFAULT 1,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (parent_id) REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS sessions_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    device_id INTEGER,
    child_id INTEGER,
    app_name TEXT NOT NULL,
    package_name TEXT DEFAULT '',
    category TEXT DEFAULT 'Other',
    start_time TEXT,
    end_time TEXT,
    duration REAL DEFAULT 0,
    session_date TEXT,
    is_late_night INTEGER DEFAULT 0,
    source TEXT DEFAULT 'manual',
    device_name_snapshot TEXT DEFAULT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS daily_summary (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    summary_date TEXT NOT NULL,
    total_hours REAL DEFAULT 0,
    pickup_count INTEGER DEFAULT 0,
    sleep_score INTEGER DEFAULT 0,
    centroid_time REAL DEFAULT 0,
    bedtime REAL DEFAULT 23.0,
    sleep_hours REAL DEFAULT 7.5,
    addiction_score INTEGER DEFAULT 0,
    UNIQUE(user_id, summary_date),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS app_limits (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    child_id INTEGER NOT NULL,
    app_name TEXT NOT NULL,
    emoji TEXT DEFAULT '📱',
    daily_limit REAL DEFAULT 60,
    used_today REAL DEFAULT 0,
    is_active INTEGER DEFAULT 1,
    FOREIGN KEY (child_id) REFERENCES children(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS activity_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    event_type TEXT DEFAULT 'info',
    message TEXT NOT NULL,
    color TEXT DEFAULT 'blue',
    device_id INTEGER,
    timestamp TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS wellbeing_tips (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    icon TEXT DEFAULT '💡',
    category TEXT DEFAULT 'general'
);

CREATE TABLE IF NOT EXISTS device_heartbeat (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id INTEGER NOT NULL,
    timestamp TEXT DEFAULT CURRENT_TIMESTAMP,
    battery INTEGER DEFAULT 100,
    active_app TEXT DEFAULT '',
    screen_on INTEGER DEFAULT 1
);

CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    title TEXT NOT NULL,
    body TEXT DEFAULT '',
    ntype TEXT DEFAULT 'info',
    icon TEXT DEFAULT '🔔',
    is_read INTEGER DEFAULT 0,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS sms_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    phone TEXT DEFAULT '',
    message TEXT NOT NULL,
    status TEXT DEFAULT 'simulated',
    related_child TEXT DEFAULT '',
    app_name TEXT DEFAULT '',
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS researcher_exports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    export_type TEXT DEFAULT 'csv',
    record_count INTEGER DEFAULT 0,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_sessions_user_date ON sessions_log(user_id, session_date);
CREATE INDEX IF NOT EXISTS idx_summary_user_date ON daily_summary(user_id, summary_date);
CREATE INDEX IF NOT EXISTS idx_activity_user ON activity_log(user_id, timestamp);
CREATE INDEX IF NOT EXISTS idx_sessions_device_child ON sessions_log(device_id, child_id, session_date);

CREATE TABLE IF NOT EXISTS pairing_codes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT NOT NULL UNIQUE,
    parent_id INTEGER NOT NULL,
    child_id INTEGER NOT NULL,
    device_name TEXT NOT NULL,
    device_type TEXT DEFAULT 'phone',
    used INTEGER DEFAULT 0,
    expires_at TEXT NOT NULL,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (parent_id) REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY (child_id) REFERENCES children(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS failed_pairing_attempts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    client_ip TEXT NOT NULL,
    attempted_code_hash TEXT NOT NULL,
    attempted_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_fpa_ip_time ON failed_pairing_attempts(client_ip, attempted_at);
CREATE INDEX IF NOT EXISTS idx_devices_uuid ON devices(device_uuid);

CREATE TABLE IF NOT EXISTS app_blocks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    child_id INTEGER NOT NULL,
    device_id INTEGER,
    app_name TEXT NOT NULL,
    package_name TEXT DEFAULT '',
    blocked_at TEXT DEFAULT CURRENT_TIMESTAMP,
    unblock_at TEXT,
    block_reason TEXT DEFAULT 'manual',
    status TEXT DEFAULT 'active',
    FOREIGN KEY (child_id) REFERENCES children(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS focus_schedules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    child_id INTEGER NOT NULL,
    device_id INTEGER,
    name TEXT NOT NULL,
    start_time TEXT NOT NULL,
    end_time TEXT NOT NULL,
    days_of_week TEXT NOT NULL DEFAULT '0,1,2,3,4,5,6',
    restricted_categories TEXT NOT NULL DEFAULT 'Social Media,Games,Video',
    allowed_apps TEXT DEFAULT '',
    is_active INTEGER DEFAULT 1,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (child_id) REFERENCES children(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS time_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    child_id INTEGER NOT NULL,
    device_id INTEGER,
    app_name TEXT NOT NULL,
    package_name TEXT DEFAULT '',
    requested_minutes INTEGER DEFAULT 15,
    reason TEXT DEFAULT '',
    status TEXT DEFAULT 'pending',
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    reviewed_at TEXT,
    FOREIGN KEY (child_id) REFERENCES children(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS child_focus_mode (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    child_id INTEGER NOT NULL UNIQUE,
    enabled INTEGER NOT NULL DEFAULT 0,
    started_at TEXT,
    ends_at TEXT,
    selected_targets TEXT DEFAULT '',
    duration_minutes INTEGER DEFAULT 60,
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (child_id) REFERENCES children(id) ON DELETE CASCADE
);
"""


def init_db():
    """Initializes clean database schema and default wellbeing tips."""
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(SCHEMA)
    conn.commit()

    # Ensure standard wellbeing tips exist
    tip_count = conn.execute("SELECT COUNT(*) c FROM wellbeing_tips").fetchone()["c"]
    if tip_count == 0:
        tips = [
            ("Keep devices out of the bedroom", "Charging your phone outside the bedroom reduces night-time pickups by up to 38% and advances bedtime by ~25 minutes.", "🛏️", "sleep"),
            ("Follow the 20-20-20 rule", "Every 20 minutes, look at something 20 feet away for 20 seconds to reduce digital eye strain.", "👁️", "health"),
            ("Grayscale screen after 9 PM", "Removing colour saturation lowers the dopamine reward of scrolling and shortens late-night sessions.", "🌑", "focus"),
            ("Batch notifications into focus hours", "Turning off non-essential push alerts cuts daily pickups significantly and improves deep work.", "🔕", "focus"),
            ("Aim for usage centroid before 10 PM", "Research shows a usage centroid after 22:00 predicts delayed sleep onset and lower sleep quality.", "🌙", "sleep"),
            ("Substitution over restriction", "Swap 30 minutes of scrolling with a brisk walk, workout, or reading book before bed.", "🏃", "habit"),
        ]
        conn.executemany("INSERT INTO wellbeing_tips (title,body,icon,category) VALUES (?,?,?,?)", tips)
        conn.commit()

    conn.close()


def migrate_db():
    """Safe migration for existing databases — adds new columns/tables without deleting data."""
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.execute("PRAGMA journal_mode=WAL")
    # Safe ALTER statements — silently ignored if column already exists
    safe_alters = [
        "ALTER TABLE sessions_log ADD COLUMN package_name TEXT DEFAULT ''",
        "ALTER TABLE devices ADD COLUMN accessibility_enabled INTEGER DEFAULT 1",
        "ALTER TABLE devices ADD COLUMN usage_access_granted INTEGER DEFAULT 1",
        "ALTER TABLE app_limits ADD COLUMN category TEXT DEFAULT ''",
        "ALTER TABLE daily_summary ADD COLUMN focus_score INTEGER DEFAULT 100",
        "ALTER TABLE daily_summary ADD COLUMN tamper_flags INTEGER DEFAULT 0",
        "ALTER TABLE devices ADD COLUMN device_uuid TEXT DEFAULT ''",
        # Phase 2 Batch 1: add child_id attribution column to daily_summary
        "ALTER TABLE daily_summary ADD COLUMN child_id INTEGER REFERENCES children(id) ON DELETE SET NULL",
        # Phase 2 Batch 2B: add device_name_snapshot column to sessions_log
        "ALTER TABLE sessions_log ADD COLUMN device_name_snapshot TEXT DEFAULT NULL",
        # Phase 2 Batch 2C-2B: persist Kids Mode per parent user
        "ALTER TABLE users ADD COLUMN kids_mode TEXT DEFAULT 'balanced'",
        # Phase 3 Authentication & Role Hardening: Password reset token fields
        "ALTER TABLE users ADD COLUMN reset_token_hash TEXT DEFAULT NULL",
        "ALTER TABLE users ADD COLUMN reset_token_expires_at TEXT DEFAULT NULL",
        "ALTER TABLE users ADD COLUMN reset_token_used_at TEXT DEFAULT NULL",
    ]
    for sql in safe_alters:
        try:
            conn.execute(sql)
            conn.commit()
        except Exception:
            pass  # Column already exists — safe to ignore

    # Phase 2 Batch 2D-2: Child-Level Focus Mode table
    try:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS child_focus_mode (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                child_id INTEGER NOT NULL UNIQUE,
                enabled INTEGER NOT NULL DEFAULT 0,
                started_at TEXT,
                ends_at TEXT,
                selected_targets TEXT DEFAULT '',
                duration_minutes INTEGER DEFAULT 60,
                updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (child_id) REFERENCES children(id) ON DELETE CASCADE
            )
        """)
        conn.commit()
    except Exception:
        pass

    # Phase 2 Batch 1: rebuild UNIQUE constraint on daily_summary to include child_id.
    # SQLite does not support ALTER TABLE DROP CONSTRAINT, so we use a shadow-table migration.
    # The old constraint was UNIQUE(user_id, summary_date).
    # The new constraint is UNIQUE(user_id, summary_date, child_id).
    try:
        # Check if the old narrow constraint still exists by trying a sentinel insert
        # that would succeed only if child_id is already part of the key.
        existing_idx = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='daily_summary' AND name='_ds_uc_new'"
        ).fetchone()
        if not existing_idx:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS daily_summary_new (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    child_id INTEGER,
                    summary_date TEXT NOT NULL,
                    total_hours REAL DEFAULT 0,
                    pickup_count INTEGER DEFAULT 0,
                    sleep_score INTEGER DEFAULT 0,
                    centroid_time REAL DEFAULT 0,
                    bedtime REAL DEFAULT 23.0,
                    sleep_hours REAL DEFAULT 7.5,
                    addiction_score INTEGER DEFAULT 0,
                    focus_score INTEGER DEFAULT 100,
                    tamper_flags INTEGER DEFAULT 0,
                    UNIQUE(user_id, summary_date, child_id),
                    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
                    FOREIGN KEY (child_id) REFERENCES children(id) ON DELETE SET NULL
                );
                INSERT OR IGNORE INTO daily_summary_new
                    (id, user_id, child_id, summary_date, total_hours, pickup_count,
                     sleep_score, centroid_time, bedtime, sleep_hours, addiction_score,
                     focus_score, tamper_flags)
                SELECT
                    ds.id,
                    ds.user_id,
                    -- Backfill child_id: match child whose user_id equals this record's user_id.
                    -- If ambiguous or no match, keep NULL (preserve without guessing).
                    CASE
                        WHEN (SELECT COUNT(*) FROM children c WHERE c.user_id = ds.user_id) = 1
                        THEN (SELECT c.id FROM children c WHERE c.user_id = ds.user_id LIMIT 1)
                        ELSE NULL
                    END AS child_id,
                    ds.summary_date,
                    ds.total_hours,
                    ds.pickup_count,
                    ds.sleep_score,
                    ds.centroid_time,
                    ds.bedtime,
                    ds.sleep_hours,
                    ds.addiction_score,
                    COALESCE(ds.focus_score, 100),
                    COALESCE(ds.tamper_flags, 0)
                FROM daily_summary ds;
                DROP TABLE daily_summary;
                ALTER TABLE daily_summary_new RENAME TO daily_summary;
                CREATE INDEX IF NOT EXISTS _ds_uc_new ON daily_summary(user_id, summary_date, child_id);
                CREATE INDEX IF NOT EXISTS idx_summary_user_date ON daily_summary(user_id, summary_date);
            """)
            conn.commit()
            print("[ScreenSense] daily_summary migrated to include child_id column.")
    except Exception as e:
        print("[ScreenSense] daily_summary migration note (may already be done):", e)

    # New tables (IF NOT EXISTS is idempotent)
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS pairing_codes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            code TEXT NOT NULL UNIQUE,
            parent_id INTEGER NOT NULL,
            child_id INTEGER NOT NULL,
            device_name TEXT NOT NULL,
            device_type TEXT DEFAULT 'phone',
            used INTEGER DEFAULT 0,
            expires_at TEXT NOT NULL,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS app_blocks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            child_id INTEGER NOT NULL,
            device_id INTEGER,
            app_name TEXT NOT NULL,
            package_name TEXT DEFAULT '',
            blocked_at TEXT DEFAULT CURRENT_TIMESTAMP,
            unblock_at TEXT,
            block_reason TEXT DEFAULT 'manual',
            status TEXT DEFAULT 'active'
        );
        CREATE TABLE IF NOT EXISTS focus_schedules (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            child_id INTEGER NOT NULL,
            device_id INTEGER,
            name TEXT NOT NULL,
            start_time TEXT NOT NULL,
            end_time TEXT NOT NULL,
            days_of_week TEXT NOT NULL DEFAULT '0,1,2,3,4,5,6',
            restricted_categories TEXT NOT NULL DEFAULT 'Social Media,Games,Video',
            allowed_apps TEXT DEFAULT '',
            is_active INTEGER DEFAULT 1,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS time_requests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            child_id INTEGER NOT NULL,
            device_id INTEGER,
            app_name TEXT NOT NULL,
            package_name TEXT DEFAULT '',
            requested_minutes INTEGER DEFAULT 15,
            reason TEXT DEFAULT '',
            status TEXT DEFAULT 'pending',
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            reviewed_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_sessions_device_child
            ON sessions_log(device_id, child_id, session_date);
    """)
    conn.commit()

    # Phase 2 Batch 2A: add performance indexes
    for isql in [
        "CREATE INDEX IF NOT EXISTS idx_devices_child ON devices(child_id)",
        "CREATE INDEX IF NOT EXISTS idx_sessions_child_date ON sessions_log(child_id, session_date)",
        "CREATE INDEX IF NOT EXISTS idx_children_parent ON children(parent_id)",
    ]:
        try:
            conn.execute(isql)
            conn.commit()
        except Exception:
            pass

    # Phase 2 Batch 2B: add failed_pairing_attempts table and device_uuid index
    try:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS failed_pairing_attempts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                client_ip TEXT NOT NULL,
                attempted_code_hash TEXT NOT NULL,
                attempted_at TEXT NOT NULL
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_fpa_ip_time ON failed_pairing_attempts(client_ip, attempted_at)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_devices_uuid ON devices(device_uuid)")
        conn.commit()
    except Exception as e:
        print("[ScreenSense] failed_pairing_attempts migration note:", e)

    # Phase 2 Batch 2C-1: add persistent parental controls columns to children table
    for csql in [
        "ALTER TABLE children ADD COLUMN bedtime_lock INTEGER DEFAULT 0",
        "ALTER TABLE children ADD COLUMN content_filter INTEGER DEFAULT 0",
        "ALTER TABLE children ADD COLUMN screen_off INTEGER DEFAULT 0",
        "ALTER TABLE children ADD COLUMN email_report INTEGER DEFAULT 1",
    ]:
        try:
            conn.execute(csql)
            conn.commit()
        except Exception:
            pass

    # Phase 2 Batch 2C-1: add verified missing performance indexes
    for isql in [
        "CREATE INDEX IF NOT EXISTS idx_app_blocks_child ON app_blocks(child_id)",
        "CREATE INDEX IF NOT EXISTS idx_focus_schedules_child ON focus_schedules(child_id)",
        "CREATE INDEX IF NOT EXISTS idx_app_limits_child ON app_limits(child_id)",
        "CREATE INDEX IF NOT EXISTS idx_time_requests_child ON time_requests(child_id)",
    ]:
        try:
            conn.execute(isql)
            conn.commit()
        except Exception:
            pass

    # Ensure every child has a distinct user_id for strict telemetry isolation
    try:
        children_without_user = conn.execute("SELECT id, name, age FROM children WHERE user_id IS NULL").fetchall()
        for c in children_without_user:
            c_id = c[0]
            c_name = c[1] or "Child"
            c_age = c[2] or 12
            shadow_email = f"child_{c_id}_{secrets.token_hex(4)}@screensense.local"
            # Shadow accounts are never directly logged into — use a random secure password
            from werkzeug.security import generate_password_hash as _gph
            shadow_pwd = _gph(secrets.token_hex(16))
            cur = conn.execute(
                "INSERT INTO users (name, email, password, role, age_group, daily_goal, weekly_goal) VALUES (?, ?, ?, 'child', ?, 3.0, 21.0)",
                (c_name, shadow_email, shadow_pwd, "teen" if (c_age or 12) >= 13 else "child")
            )
            new_uid = cur.lastrowid
            conn.execute("UPDATE children SET user_id=? WHERE id=?", (new_uid, c_id))
            conn.execute("UPDATE devices SET user_id=? WHERE child_id=?", (new_uid, c_id))
            conn.execute("UPDATE sessions_log SET user_id=? WHERE child_id=?", (new_uid, c_id))
        conn.commit()
    except Exception as e:
        print("[ScreenSense] Child isolation backfill note:", e)

    # Phase 3 Authentication & Role Hardening: Consolidate researcher role into admin
    try:
        conn.execute("UPDATE users SET role='admin' WHERE role='researcher'")
        conn.commit()
    except Exception as e:
        print("[ScreenSense] Researcher consolidation note:", e)

    conn.close()
    print("[ScreenSense] DB migration complete.")


# --------------------------------------------------------------------------
# HELPERS & REAL TELEMETRY CALCULATION ENGINE
# --------------------------------------------------------------------------
def row_list(rows):
    return [dict(r) for r in rows]


def current_user():
    uid = session.get("uid")
    if not uid:
        return None
    r = get_db().execute("SELECT * FROM users WHERE id=? AND is_active=1", (uid,)).fetchone()
    return dict(r) if r else None


def public_user(u):
    if not u:
        return None
    d = dict(u)
    d.pop("password", None)
    return d


def login_required(*roles):
    def deco(fn):
        @wraps(fn)
        def wrapper(*a, **kw):
            u = current_user()
            if not u:
                log_security_event("unauthorized_access", reason="unauthenticated", path=request.path, client_ip=request.remote_addr or "unknown")
                return jsonify({"error": "Not authenticated"}), 401
            if roles and u["role"] not in roles:
                log_security_event("unauthorized_access", reason="insufficient_role", required_roles=list(roles), current_role=u["role"], user_id=u["id"], path=request.path, client_ip=request.remote_addr or "unknown")
                return jsonify({"error": "Forbidden for role '%s'" % u["role"]}), 403
            g.user = u
            return fn(*a, **kw)
        return wrapper
    return deco


def device_required(fn):
    @wraps(fn)
    def wrapper(*a, **kw):
        raw_token = request.headers.get("X-Device-Token", "").strip()
        if not raw_token:
            raw_token = request.headers.get("Authorization", "").replace("Bearer ", "").strip()
        if not raw_token:
            raw_token = request.args.get("token", "").strip()
        if not raw_token:
            return jsonify({"error": "Missing X-Device-Token header"}), 401

        clean_token = raw_token.replace("🔑", "").strip().upper()
        d = get_db().execute("SELECT * FROM devices WHERE upper(device_token)=? OR device_token=?",
                             (clean_token, raw_token)).fetchone()
        if not d:
            return jsonify({"error": "Unknown device token '%s'. Check your token in ScreenSense dashboard." % raw_token}), 401
        g.device = dict(d)
        return fn(*a, **kw)
    return wrapper


def log_activity(user_id, event_type, message, color="blue", device_id=None):
    db = get_db()
    db.execute(
        "INSERT INTO activity_log (user_id,event_type,message,color,device_id) VALUES (?,?,?,?,?)",
        (user_id, event_type, message, color, device_id))
    db.commit()


def notify(user_id, title, body="", ntype="info", icon="🔔"):
    db = get_db()
    db.execute("INSERT INTO notifications (user_id,title,body,ntype,icon) VALUES (?,?,?,?,?)",
               (user_id, title, body, ntype, icon))
    db.commit()


def send_sms_alert(user_id, phone, message, related_child="", app_name=""):
    """Logs SMS alert and fires Twilio if credentials are configured."""
    status = "simulated"
    if TWILIO_ACCOUNT_SID and TWILIO_AUTH_TOKEN and TWILIO_FROM and phone:
        try:
            from twilio.rest import Client
            Client(TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN).messages.create(
                body=message, from_=TWILIO_FROM, to=phone)
            status = "sent"
        except Exception as e:
            status = "failed: %s" % str(e)[:60]
    db = get_db()
    db.execute(
        """INSERT INTO sms_log (user_id,phone,message,status,related_child,app_name)
           VALUES (?,?,?,?,?,?)""", (user_id, phone or "", message, status, related_child, app_name))
    db.commit()
    notify(user_id, "SMS Alert: " + (related_child or "Limit Alert"), message, "sms", "📨")
    log_activity(user_id, "sms", "SMS -> %s: %s" % (phone or "Parent", message[:70]), "purple")
    return status


# --------------------------------------------------------------------------
# PHASE 2 BATCH 2A — DYNAMIC ONLINE STATUS HELPER
# --------------------------------------------------------------------------
def is_device_online(device):
    """Dynamically determines whether a device is online based on last_seen.

    Thresholds (derived from heartbeat intervals):
      - Chrome Extension: pings every ~60 s  → offline after 3 minutes
      - Android (WorkManager): syncs every ~15 min → offline after 25 minutes
      - Default: 25 minutes

    The static is_online column is intentionally ignored here; it is never
    reset to 0 by the current codebase, so it cannot be trusted.
    """
    if not device:
        return False
    last_seen_str = device.get("last_seen") if isinstance(device, dict) else device["last_seen"]
    if not last_seen_str:
        return False
    try:
        last_seen = datetime.strptime(str(last_seen_str)[:19], "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return False
    elapsed_secs = (datetime.now() - last_seen).total_seconds()
    os_ver = (device.get("os_version") or "") if isinstance(device, dict) else (device["os_version"] or "")
    if "chrome" in os_ver.lower() or "extension" in os_ver.lower():
        threshold_secs = 3 * 60       # 3 minutes for Chrome extension
    else:
        threshold_secs = 25 * 60      # 25 minutes for Android / unknown
    return elapsed_secs <= threshold_secs


def check_limit_sms(parent):
    """Checks child app limits against used_today and triggers alert once per day."""
    db = get_db()
    today = date.today().isoformat()
    fired = []
    p_dict = dict(parent) if parent else {}
    rows = db.execute(
        """SELECT al.*, c.name AS child_name FROM app_limits al
           JOIN children c ON c.id = al.child_id
           WHERE c.parent_id=? AND al.is_active=1 AND al.used_today >= al.daily_limit""",
        (p_dict.get("id"),)).fetchall()
    for r in rows:
        already = db.execute(
            """SELECT 1 FROM sms_log WHERE user_id=? AND related_child=? AND app_name=?
               AND substr(created_at,1,10)=?""",
            (p_dict.get("id"), r["child_name"], r["app_name"], today)).fetchone()
        if already:
            continue
        msg = ("ScreenSense Alert: %s exceeded the %s daily limit (used: %d min / limit: %d min)."
               % (r["child_name"], r["app_name"], int(r["used_today"]), int(r["daily_limit"])))
        send_sms_alert(p_dict.get("id"), p_dict.get("phone", ""), msg, r["child_name"], r["app_name"])
        fired.append({"child": r["child_name"], "app": r["app_name"], "message": msg})
    return fired


def parse_time_float(time_str, default=23.0):
    """Converts 'HH:MM' string to continuous float hour (e.g., '23:30' -> 23.5)."""
    if not time_str:
        return default
    try:
        parts = time_str.split(":")
        return float(parts[0]) + float(parts[1]) / 60.0
    except Exception:
        return default


def recalculate_daily_summary(user_id, session_date_str):
    """
    Computes real daily summary metrics from raw sessions_log:
    - total screen time
    - pickup count
    - centroid time: weighted continuous average hour of active screen use
    - bedtime & sleep duration
    - sleep score & addiction score
    """
    db = get_db()
    user = db.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
    if not user:
        return

    sessions = db.execute(
        "SELECT * FROM sessions_log WHERE user_id=? AND session_date=?",
        (user_id, session_date_str)).fetchall()

    if not sessions:
        return

    total_mins = sum(s["duration"] or 0 for s in sessions)
    total_hours = round(total_mins / 60.0, 2)
    pickup_count = len(sessions)

    # Calculate centroid time (weighted hour of use)
    weighted_hour_sum = 0.0
    total_dur_weight = 0.0
    latest_end_hour = 0.0
    late_night_mins = 0.0
    social_mins = 0.0

    for s in sessions:
        dur = max(0.5, float(s["duration"] or 1))
        st_str = s["start_time"] or ""
        et_str = s["end_time"] or ""
        try:
            s_dt = datetime.strptime(st_str, "%Y-%m-%d %H:%M:%S")
            hour_val = s_dt.hour + s_dt.minute / 60.0
            weighted_hour_sum += hour_val * dur
            total_dur_weight += dur

            if s["is_late_night"] or s_dt.hour >= 23 or s_dt.hour < 5:
                late_night_mins += dur
            if s["category"] in ("Social Media", "Games"):
                social_mins += dur

            if et_str:
                e_dt = datetime.strptime(et_str, "%Y-%m-%d %H:%M:%S")
                eh = e_dt.hour + e_dt.minute / 60.0
                if eh >= 19.0 or eh < 5.0:
                    latest_end_hour = max(latest_end_hour, eh if eh >= 19.0 else 24.0 + eh)
        except Exception:
            pass

    if total_dur_weight > 0:
        centroid_time = round(weighted_hour_sum / total_dur_weight, 2)
    else:
        centroid_time = 21.0

    user_bed_f = parse_time_float(user["bedtime"], 23.0)
    user_wake_f = parse_time_float(user["wake_time"], 7.0)

    bedtime = latest_end_hour if latest_end_hour > 0 else user_bed_f
    if bedtime >= 24.0:
        sleep_hours = max(3.0, min(11.0, user_wake_f - (bedtime - 24.0)))
    else:
        sleep_hours = max(3.0, min(11.0, (24.0 - bedtime) + user_wake_f))
    sleep_hours = round(sleep_hours, 2)

    # Sleep Score calculation
    sleep_pen = abs(8.0 - sleep_hours) * 12.0
    centroid_pen = max(0.0, centroid_time - 22.0) * 14.0
    sleep_score = int(max(20, min(100, 100.0 - sleep_pen - centroid_pen)))

    # Addiction Score calculation
    goal = float(user["daily_goal"] or 4.0)
    screen_factor = min(40, (total_hours / max(1.0, goal)) * 25)
    pickup_factor = min(25, (pickup_count / 50.0) * 20)
    late_factor = min(25, (late_night_mins / 45.0) * 25)
    social_factor = min(20, (social_mins / 120.0) * 15)
    addiction_score = int(max(5, min(99, screen_factor + pickup_factor + late_factor + social_factor)))

    # Focus / Productivity Score calculation (0 to 100)
    prod_mins = sum(s["duration"] or 0 for s in sessions if s["category"] in ("Education", "Productivity"))
    rec_mins = sum(s["duration"] or 0 for s in sessions if s["category"] in ("Social Media", "Games", "Video"))
    binge_sessions = sum(1 for s in sessions if (s["duration"] or 0) >= 60)

    ratio_pen = 0.0
    if total_mins > 0:
        rec_ratio = rec_mins / total_mins
        if rec_ratio > 0.5:
            ratio_pen = min(40.0, (rec_ratio - 0.5) * 80.0)
    late_pen = min(30.0, (late_night_mins / 30.0) * 30.0)
    binge_pen = min(20.0, binge_sessions * 10.0)
    prod_bonus = min(15.0, (prod_mins / 60.0) * 15.0)

    focus_score = int(max(10, min(100, 100.0 - ratio_pen - late_pen - binge_pen + prod_bonus)))

    # Phase 2 Batch 1: resolve child_id for this user_id so daily_summary carries attribution.
    # If exactly one child maps to this user_id, use it; otherwise NULL (parent or ambiguous).
    child_id_for_summary = None
    child_matches = db.execute(
        "SELECT id FROM children WHERE user_id=?", (user_id,)
    ).fetchall()
    if len(child_matches) == 1:
        child_id_for_summary = child_matches[0]["id"]

    db.execute(
        """INSERT INTO daily_summary
           (user_id, child_id, summary_date, total_hours, pickup_count, sleep_score,
            centroid_time, bedtime, sleep_hours, addiction_score, focus_score)
           VALUES (?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(user_id, summary_date, child_id) DO UPDATE SET
             total_hours=excluded.total_hours,
             pickup_count=excluded.pickup_count,
             sleep_score=excluded.sleep_score,
             centroid_time=excluded.centroid_time,
             bedtime=excluded.bedtime,
             sleep_hours=excluded.sleep_hours,
             addiction_score=excluded.addiction_score,
             focus_score=excluded.focus_score""",
        (user_id, child_id_for_summary, session_date_str, total_hours, pickup_count, sleep_score,
         centroid_time, round(bedtime, 2), sleep_hours, addiction_score, focus_score)
    )
    db.commit()


def summaries(user_id, days):
    start = (date.today() - timedelta(days=days - 1)).isoformat()
    return row_list(get_db().execute(
        "SELECT * FROM daily_summary WHERE user_id=? AND summary_date>=? ORDER BY summary_date",
        (user_id, start)))


def avg(vals, default=0.0):
    vals = [v for v in vals if v is not None]
    return round(sum(vals) / len(vals), 2) if vals else default


def top_apps(user_id, days=7, limit=8):
    start = (date.today() - timedelta(days=days - 1)).isoformat()
    rows = get_db().execute(
        """SELECT app_name, category, SUM(duration) AS mins FROM sessions_log
           WHERE user_id=? AND session_date>=? GROUP BY app_name ORDER BY mins DESC LIMIT ?""",
        (user_id, start, limit)).fetchall()
    emoji = {a[0]: a[2] for a in APP_CATALOG}
    return [{"name": r["app_name"], "category": r["category"],
             "emoji": emoji.get(r["app_name"], "📱"),
             "minutes": round(r["mins"] or 0)} for r in rows]


def category_split(user_id, days=7):
    start = (date.today() - timedelta(days=days - 1)).isoformat()
    rows = get_db().execute(
        """SELECT category, SUM(duration) AS mins FROM sessions_log
           WHERE user_id=? AND session_date>=? GROUP BY category ORDER BY mins DESC""",
        (user_id, start)).fetchall()
    return [{"category": r["category"], "minutes": round(r["mins"] or 0)} for r in rows]


def hourly_pattern(user_id, days=14):
    start = (date.today() - timedelta(days=days - 1)).isoformat()
    rows = get_db().execute(
        """SELECT start_time, duration FROM sessions_log
           WHERE user_id=? AND session_date>=?""", (user_id, start)).fetchall()
    buckets = [0.0] * 24
    for r in rows:
        try:
            h = datetime.strptime(r["start_time"], "%Y-%m-%d %H:%M:%S").hour
            buckets[h] += (r["duration"] or 0)
        except Exception:
            continue
    return [round(b / max(1, days), 1) for b in buckets]


def addiction_factors(user_id):
    s = summaries(user_id, 14)
    hours = avg([x["total_hours"] for x in s], 0.0)
    pickups = avg([x["pickup_count"] for x in s], 0.0)
    centroid = avg([x["centroid_time"] for x in s], 21.0)
    sleep = avg([x["sleep_hours"] for x in s], 7.5)
    late = get_db().execute(
        "SELECT COUNT(*) c FROM sessions_log WHERE user_id=? AND is_late_night=1", (user_id,)).fetchone()["c"]
    social = sum(c["minutes"] for c in category_split(user_id, 7) if c["category"] in ("Social Media", "Games"))
    return [
        {"label": "Daily screen time", "value": "%.1f h" % hours,
         "score": min(100, round(hours / 6.0 * 100)), "desc": "Average hours over the last 14 days"},
        {"label": "Pickup frequency", "value": "%d/day" % int(pickups),
         "score": min(100, round(pickups / 60.0 * 100)), "desc": "Daily session unlocks"},
        {"label": "Usage centroid", "value": "%02d:%02d" % (int(centroid) % 24, int((centroid % 1) * 60)),
         "score": min(100, round(max(0, centroid - 18) / 6.0 * 100)), "desc": "Median hour of screen use (later = higher risk)"},
        {"label": "Late-night sessions", "value": "%d" % late,
         "score": min(100, round(late / 10.0 * 100)), "desc": "Sessions between 23:00 and 05:00"},
        {"label": "Social & Gaming load", "value": "%d min/wk" % social,
         "score": min(100, round(social / 600.0 * 100)), "desc": "Weekly time on recreational platforms"},
        {"label": "Sleep debt", "value": "%.1f h" % sleep,
         "score": min(100, round(max(0, 8.0 - sleep) / 4.0 * 100)), "desc": "Difference from 8 hours recommended rest"},
    ]


# --------------------------------------------------------------------------
# PAGE ROUTES
# --------------------------------------------------------------------------
@app.route("/")
def root():
    if current_user():
        return redirect(url_for("app_shell"))
    return redirect(url_for("login_page"))


@app.route("/login")
def login_page():
    if current_user():
        return redirect(url_for("app_shell"))
    return render_template("login.html")


@app.route("/app")
@app.route("/app/<path:page>")
def app_shell(page="dashboard"):
    u = current_user()
    if not u:
        return redirect(url_for("login_page"))
    return render_template("app.html", user=public_user(u), start_page=page)


# --------------------------------------------------------------------------
# AUTH API
# --------------------------------------------------------------------------
@app.post("/api/auth/login")
@rate_limit("SCREENSENSE_RATE_LIMIT_LOGIN", default_limit="5/minute")
def api_login():
    data = request.get_json(silent=True) or {}
    email = (data.get("email") or "").strip().lower()
    pwd = data.get("password") or ""
    client_ip = request.remote_addr or "unknown"
    db = get_db()
    r = db.execute("SELECT * FROM users WHERE lower(email)=?", (email,)).fetchone()
    if not r:
        log_security_event("login_failure", reason="invalid_credentials", email=email, client_ip=client_ip)
        return jsonify({"error": "Invalid email or password"}), 401

    stored = r["password"] or ""
    password_ok = False

    if stored.startswith(("pbkdf2:", "scrypt:", "argon2")):
        # Modern hashed password — use Werkzeug check
        password_ok = check_password_hash(stored, pwd)
    else:
        # Legacy plaintext password — check directly, then auto-upgrade to hash
        password_ok = (stored == pwd)
        if password_ok:
            # Silently upgrade to hashed password on first login
            new_hash = generate_password_hash(pwd)
            db.execute("UPDATE users SET password=? WHERE id=?", (new_hash, r["id"]))
            db.commit()

    if not password_ok:
        log_security_event("login_failure", reason="invalid_credentials", email=email, client_ip=client_ip)
        return jsonify({"error": "Invalid email or password"}), 401

    if not r["is_active"]:
        log_security_event("login_failure", reason="disabled_account", user_id=r["id"], email=email, client_ip=client_ip)
        return jsonify({"error": "Account is disabled. Please contact support."}), 403
    session.permanent = True
    session["uid"] = r["id"]
    session["role"] = r["role"]
    log_activity(r["id"], "auth", "Signed in as %s" % r["role"], "green")
    log_security_event("login_success", user_id=r["id"], role=r["role"], client_ip=client_ip)
    return jsonify({"user": public_user(r)})


@app.post("/api/auth/logout")
def api_logout():
    uid = session.get("uid")
    role = session.get("role")
    client_ip = request.remote_addr or "unknown"
    if uid:
        log_activity(uid, "auth", "Signed out", "gray")
    log_security_event("logout", user_id=uid if uid else "anonymous", role=role or "none", client_ip=client_ip)
    session.clear()
    return jsonify({"ok": True})


@app.post("/api/auth/register")
@rate_limit("SCREENSENSE_RATE_LIMIT_REGISTER", default_limit="3/minute")
def api_register():
    d = request.get_json(silent=True) or {}
    name = (d.get("name") or "").strip()
    email = (d.get("email") or "").strip().lower()
    pwd = d.get("password") or ""
    confirm_pwd = d.get("confirm_password")
    raw_role = d.get("role")
    role = (raw_role.strip().lower() if raw_role else "parent") if raw_role is not None else "parent"
    client_ip = request.remote_addr or "unknown"

    if not name or not email:
        return jsonify({"error": "Full name and email are required"}), 400

    # Role enforcement: Privileged roles (admin, researcher) can NEVER be self-registered
    # Check this BEFORE password validation so 403 always takes precedence.
    if role in ("admin", "researcher"):
        log_security_event("privileged_registration_rejected", requested_role=role, email=email, client_ip=client_ip)
        return jsonify({"error": "Registration for this role is not permitted"}), 403

    # Only parent and child are allowed for public registration
    if role not in ("parent", "child"):
        return jsonify({"error": "Invalid role"}), 400

    # Phase 3A-4: validate password policy (min 8 chars, reject weak/empty/whitespace)
    ok, pw_err = validate_password_policy(pwd, confirm_pwd if confirm_pwd is not None else None)
    if not ok:
        return jsonify({"error": pw_err}), 400


    db = get_db()
    if db.execute("SELECT 1 FROM users WHERE lower(email)=?", (email,)).fetchone():
        return jsonify({"error": "An account with that email already exists"}), 409

    hashed_pwd = generate_password_hash(pwd)
    cur = db.execute(
        """INSERT INTO users (name,email,password,role,age_group,daily_goal,weekly_goal,phone)
           VALUES (?,?,?,?,?,?,?,?)""",
        (name, email, hashed_pwd, role, d.get("age_group", "adult" if role != "child" else "teen"),
         float(d.get("daily_goal", 4.0)), float(d.get("daily_goal", 4.0)) * 7.0, d.get("phone", "")))
    db.commit()
    new_id = cur.lastrowid

    notify(new_id, "Welcome to ScreenSense", "Your account is ready. Connect your Chrome extension or register a device to begin tracking.", "info", "👋")
    log_activity(new_id, "auth", "Account created (%s)" % role, "green")
    log_security_event("login_success", user_id=new_id, role=role, client_ip=client_ip)

    session.permanent = True
    session["uid"] = new_id
    session["role"] = role
    u = db.execute("SELECT * FROM users WHERE id=?", (new_id,)).fetchone()
    return jsonify({"user": public_user(u)}), 201


@app.post("/api/auth/change-password")
@login_required()
@rate_limit("SCREENSENSE_RATE_LIMIT_CHANGE_PASSWORD", default_limit="5/minute")
def api_change_password():
    d = request.get_json(silent=True) or {}
    curr_pwd = d.get("current_password") or ""
    new_pwd = d.get("new_password") or ""
    confirm_pwd = d.get("confirm_password") or ""
    client_ip = request.remote_addr or "unknown"

    if not curr_pwd or not new_pwd:
        return jsonify({"error": "Current password and new password are required"}), 400

    # Phase 3A-4: validate new password policy
    ok, pw_err = validate_password_policy(new_pwd, confirm_pwd if confirm_pwd else None)
    if not ok:
        return jsonify({"error": pw_err}), 400

    uid = session.get("uid")
    db = get_db()
    u = db.execute("SELECT * FROM users WHERE id=? AND is_active=1", (uid,)).fetchone()
    if not u:
        return jsonify({"error": "User not found"}), 404

    if not check_password_hash(u["password"], curr_pwd):
        log_security_event("password_change_failed", user_id=uid, reason="wrong_current_password", client_ip=client_ip)
        return jsonify({"error": "Current password is incorrect"}), 400

    # Phase 3A-4: reject if new password is the same as old
    if check_password_hash(u["password"], new_pwd):
        return jsonify({"error": "New password must be different from the current password"}), 400

    new_hash = generate_password_hash(new_pwd)
    db.execute("UPDATE users SET password=? WHERE id=?", (new_hash, uid))
    db.commit()
    log_activity(uid, "auth", "Password changed successfully", "green")
    log_security_event("password_changed", user_id=uid, role=session.get("role") or "none", client_ip=client_ip)
    return jsonify({"ok": True, "message": "Password changed successfully"})


@app.post("/api/auth/forgot-password")
@rate_limit("SCREENSENSE_RATE_LIMIT_FORGOT_PASSWORD", default_limit="3/minute")
def api_forgot_password():
    d = request.get_json(silent=True) or {}
    email = (d.get("email") or "").strip().lower()
    client_ip = request.remote_addr or "unknown"
    if not email:
        return jsonify({"error": "Email address is required"}), 400

    log_security_event("password_reset_requested", email=email, client_ip=client_ip)

    db = get_db()
    u = db.execute("SELECT id, name, email FROM users WHERE lower(email)=? AND is_active=1", (email,)).fetchone()

    generic_msg = "If an account exists for this email, password reset instructions have been sent."

    if u:
        raw_token = secrets.token_urlsafe(32)
        token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
        expires_at = (datetime.utcnow() + timedelta(minutes=30)).isoformat()

        db.execute(
            "UPDATE users SET reset_token_hash=?, reset_token_expires_at=?, reset_token_used_at=NULL WHERE id=?",
            (token_hash, expires_at, u["id"])
        )
        db.commit()

        # Send email if SMTP is configured
        if MAIL_USERNAME and MAIL_PASSWORD:
            try:
                reset_link = f"{request.host_url.rstrip('/')}/?reset_token={raw_token}#reset"
                msg = MIMEMultipart("alternative")
                msg["Subject"] = "ScreenSense — Password Reset Request"
                msg["From"] = PROJECT_EMAIL or MAIL_USERNAME
                msg["To"] = u["email"]
                text_content = (
                    f"Hello {u['name']},\n\n"
                    f"A password reset was requested for your ScreenSense account.\n"
                    f"Use the following link to reset your password (valid for 30 minutes):\n\n"
                    f"{reset_link}\n\n"
                    f"If you did not request this, please ignore this email.\n"
                )
                msg.attach(MIMEText(text_content, "plain"))
                with smtplib.SMTP(MAIL_SERVER, MAIL_PORT, timeout=5) as server:
                    server.starttls()
                    server.login(MAIL_USERNAME, MAIL_PASSWORD)
                    server.send_message(msg)
            except Exception as e:
                # Log general failure without leaking tokens or passwords
                logger.warning("[ScreenSense] Password reset email dispatch failed (SMTP error): %s", type(e).__name__)

        log_activity(u["id"], "auth", "Password reset token requested", "blue")

    # Always return constant generic message to prevent account enumeration
    return jsonify({"ok": True, "message": generic_msg})


@app.post("/api/auth/reset-password")
@rate_limit("SCREENSENSE_RATE_LIMIT_RESET_PASSWORD", default_limit="3/minute")
def api_reset_password():
    d = request.get_json(silent=True) or {}
    token = (d.get("token") or "").strip()
    new_pwd = d.get("new_password") or ""
    confirm_pwd = d.get("confirm_password") or ""
    client_ip = request.remote_addr or "unknown"

    if not token or not new_pwd:
        log_security_event("password_reset_rejected", reason="missing_fields", client_ip=client_ip)
        return jsonify({"error": "Reset token and new password are required"}), 400

    # Phase 3A-4: validate new password policy
    ok, pw_err = validate_password_policy(new_pwd, confirm_pwd if confirm_pwd else None)
    if not ok:
        log_security_event("password_reset_rejected", reason="validation_failed", client_ip=client_ip)
        return jsonify({"error": pw_err}), 400

    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    db = get_db()
    u = db.execute("SELECT * FROM users WHERE reset_token_hash=? AND is_active=1", (token_hash,)).fetchone()

    # Reject if token not found
    if not u:
        log_security_event("password_reset_rejected", reason="invalid_or_expired_token", client_ip=client_ip)
        return jsonify({"error": "Invalid or expired reset token"}), 400

    # Reject if already used
    if u["reset_token_used_at"]:
        log_security_event("password_reset_rejected", reason="invalid_or_expired_token", client_ip=client_ip)
        return jsonify({"error": "Invalid or expired reset token"}), 400

    # Check expiry
    expires_at_str = u["reset_token_expires_at"]
    if not expires_at_str:
        log_security_event("password_reset_rejected", reason="invalid_or_expired_token", client_ip=client_ip)
        return jsonify({"error": "Invalid or expired reset token"}), 400

    try:
        expires_at = datetime.fromisoformat(expires_at_str)
        if datetime.utcnow() > expires_at:
            log_security_event("password_reset_rejected", reason="invalid_or_expired_token", client_ip=client_ip)
            return jsonify({"error": "Invalid or expired reset token"}), 400
    except Exception:
        log_security_event("password_reset_rejected", reason="invalid_or_expired_token", client_ip=client_ip)
        return jsonify({"error": "Invalid or expired reset token"}), 400

    # Token is valid: update password, invalidate token, mark used_at
    used_at = datetime.utcnow().isoformat()
    new_hash = generate_password_hash(new_pwd)
    db.execute(
        "UPDATE users SET password=?, reset_token_hash=NULL, reset_token_used_at=? WHERE id=?",
        (new_hash, used_at, u["id"])
    )
    db.commit()

    # Session security: invalidate any active session for safety
    session.clear()
    log_activity(u["id"], "auth", "Password reset successfully via reset token", "green")
    log_security_event("password_reset_success", user_id=u["id"], client_ip=client_ip)

    return jsonify({"ok": True, "message": "Password reset successful. You may now sign in with your new password."})


@app.get("/api/auth/me")
def api_me():
    u = current_user()
    if not u:
        return jsonify({"error": "Not authenticated"}), 401
    return jsonify({"user": public_user(u)})


# --------------------------------------------------------------------------
# DASHBOARD APIS (REAL DATA)
# --------------------------------------------------------------------------
@app.get("/api/dashboard")
@login_required()
def api_dashboard():
    u = g.user
    db = get_db()
    target_uid = u["id"]
    active_child = None
    children_list = []

    if u["role"] in ("parent", "admin"):
        c_rows = db.execute("SELECT id, name, avatar FROM children WHERE parent_id=? OR ?='admin' ORDER BY id ASC",
                            (u["id"], u["role"])).fetchall()
        children_list = [{"id": r["id"], "name": r["name"], "avatar": r["avatar"] or "🧒"} for r in c_rows]
        child_id = request.args.get("child_id", type=int)
        if child_id:
            c_row = db.execute("SELECT * FROM children WHERE id=? AND (parent_id=? OR ?='admin')",
                               (child_id, u["id"], u["role"])).fetchone()
            if c_row and c_row["user_id"]:
                target_uid = c_row["user_id"]
                active_child = {"id": c_row["id"], "name": c_row["name"], "avatar": c_row["avatar"] or "🧒"}

    week = summaries(target_uid, 7)
    s56 = summaries(target_uid, 56)
    today_str = date.today().isoformat()
    today_row = next((x for x in week if x["summary_date"] == today_str), None)
    cur = today_row or (week[-1] if week else {})
    prev = summaries(target_uid, 14)[:7]

    # Live today's sessions count and minutes if daily_summary not yet updated
    today_sessions = db.execute(
        "SELECT SUM(duration) m, COUNT(*) c FROM sessions_log WHERE user_id=? AND session_date=?",
        (target_uid, today_str)).fetchone()
    today_live_hours = round((today_sessions["m"] or 0) / 60.0, 2)
    today_live_pickups = today_sessions["c"] or cur.get("pickup_count", 0)

    # Ensure all 7 days of the week are present in response
    week_map = {w["summary_date"]: w["total_hours"] for w in week}
    week_days = []
    for i in range(7):
        d_str = (date.today() - timedelta(days=6 - i)).isoformat()
        week_days.append({"date": d_str, "hours": week_map.get(d_str, 0.0)})

    target_user = db.execute("SELECT * FROM users WHERE id=?", (target_uid,)).fetchone() or u

    return jsonify({
        "user": public_user(target_user),
        "active_child": active_child,
        "children": children_list,
        "stats": {
            "daily_avg": today_live_hours if today_live_hours > 0 else avg([x["total_hours"] for x in week], 0.0),
            "daily_avg_prev": avg([x["total_hours"] for x in prev], 0.0),
            "pickups": today_live_pickups,
            "addiction_score": cur.get("addiction_score", 0),
            "sleep_score": cur.get("sleep_score", 85 if not week else 0),
            "daily_goal": target_user["daily_goal"],
        },
        "week": week_days,
        "categories": category_split(target_uid, 7),
        "hourly": hourly_pattern(target_uid, 14),
        "top_apps": top_apps(target_uid, 7),
        "trend56": [{"date": x["summary_date"], "hours": x["total_hours"]} for x in s56],
    })


@app.get("/api/screentime")
@login_required()
def api_screentime():
    u = g.user
    db = get_db()
    target_uid = u["id"]
    active_child = None
    children_list = []

    if u["role"] in ("parent", "admin"):
        c_rows = db.execute("SELECT id, name, avatar FROM children WHERE parent_id=? OR ?='admin' ORDER BY id ASC",
                            (u["id"], u["role"])).fetchall()
        children_list = [{"id": r["id"], "name": r["name"], "avatar": r["avatar"] or "🧒"} for r in c_rows]
        child_id = request.args.get("child_id", type=int)
        if child_id:
            c_row = db.execute("SELECT * FROM children WHERE id=? AND (parent_id=? OR ?='admin')",
                               (child_id, u["id"], u["role"])).fetchone()
            if c_row and c_row["user_id"]:
                target_uid = c_row["user_id"]
                active_child = {"id": c_row["id"], "name": c_row["name"], "avatar": c_row["avatar"] or "🧒"}

    period = request.args.get("period", "week")
    days = {"week": 7, "month": 30, "quarter": 84}.get(period, 7)
    s = summaries(target_uid, days)
    start = (date.today() - timedelta(days=days - 1)).isoformat()
    rows = db.execute(
        """SELECT app_name, category, SUM(duration) mins, COUNT(*) sessions FROM sessions_log
           WHERE user_id=? AND session_date>=? GROUP BY app_name ORDER BY mins DESC""",
        (target_uid, start)).fetchall()
    total = sum((r["mins"] or 0) for r in rows) or 0
    emoji = {a[0]: a[2] for a in APP_CATALOG}

    # Sparklines per category for last 14 days
    spark = {}
    for cat in ["Social Media", "Video", "Productivity", "Games"]:
        vals = []
        for i in range(14):
            d = (date.today() - timedelta(days=13 - i)).isoformat()
            m = db.execute(
                "SELECT SUM(duration) m FROM sessions_log WHERE user_id=? AND session_date=? AND category=?",
                (target_uid, d, cat)).fetchone()["m"]
            vals.append(round(m or 0))
        spark[cat] = vals

    # Full trend array
    s_map = {x["summary_date"]: x["total_hours"] for x in s}
    trend = []
    for i in range(days):
        d_str = (date.today() - timedelta(days=days - 1 - i)).isoformat()
        trend.append({"date": d_str, "hours": s_map.get(d_str, 0.0)})

    target_user = db.execute("SELECT * FROM users WHERE id=?", (target_uid,)).fetchone() or u

    return jsonify({
        "period": period, "goal": target_user["daily_goal"],
        "active_child": active_child,
        "children": children_list,
        "trend": trend,
        "sparklines": spark,
        "breakdown": [{
            "app": r["app_name"], "category": r["category"],
            "emoji": emoji.get(r["app_name"], "📱"),
            "minutes": round(r["mins"] or 0), "sessions": r["sessions"],
            "pct": round((r["mins"] or 0) / max(1, total) * 100, 1)} for r in rows],
        "total_minutes": round(total),
    })


# ---------------------------------------------------------------------------
# DAILY SCREEN TIME  (per-app breakdown for a specific date)
# ---------------------------------------------------------------------------
@app.get("/api/screentime/daily")
@login_required()
def api_screentime_daily():
    u = g.user
    db = get_db()
    target_uid = u["id"]
    active_child = None

    # Resolve child for parent / admin
    if u["role"] in ("parent", "admin"):
        child_id = request.args.get("child_id", type=int)
        if child_id:
            c_row = db.execute(
                "SELECT * FROM children WHERE id=? AND (parent_id=? OR ?='admin')",
                (child_id, u["id"], u["role"])).fetchone()
            if c_row and c_row["user_id"]:
                target_uid = c_row["user_id"]
                active_child = {"id": c_row["id"], "name": c_row["name"],
                                "avatar": c_row["avatar"] or "\U0001f9d2"}

    # Date parameter — default to today
    req_date = request.args.get("date", date.today().isoformat())
    try:
        date.fromisoformat(req_date)  # validate
    except ValueError:
        req_date = date.today().isoformat()

    emoji_map = {a[0]: a[2] for a in APP_CATALOG}
    cat_map   = {a[0]: a[1] for a in APP_CATALOG}

    rows = db.execute(
        """SELECT app_name, category, package_name,
                  SUM(duration) mins, COUNT(*) sessions
           FROM sessions_log
           WHERE user_id=? AND session_date=?
           GROUP BY app_name ORDER BY mins DESC""",
        (target_uid, req_date)).fetchall()

    total = sum((r["mins"] or 0) for r in rows) or 0

    # Build children list for selector
    children_list = []
    if u["role"] in ("parent", "admin"):
        c_rows = db.execute(
            "SELECT id, name, avatar FROM children WHERE parent_id=? OR ?='admin' ORDER BY id ASC",
            (u["id"], u["role"])).fetchall()
        children_list = [{"id": r["id"], "name": r["name"],
                          "avatar": r["avatar"] or "\U0001f9d2"} for r in c_rows]

    # Earliest session date for this child (for date picker min)
    first_row = db.execute(
        "SELECT MIN(session_date) d FROM sessions_log WHERE user_id=?",
        (target_uid,)).fetchone()
    first_date = (first_row["d"] if first_row and first_row["d"] else req_date)

    breakdown = []
    for r in rows:
        app = r["app_name"] or "Unknown"
        breakdown.append({
            "app":      app,
            "category": r["category"] or cat_map.get(app, "Other"),
            "emoji":    emoji_map.get(app, "\U0001f4f1"),
            "minutes":  round(r["mins"] or 0, 1),
            "sessions": r["sessions"],
            "pct":      round((r["mins"] or 0) / max(1, total) * 100, 1),
        })

    return jsonify({
        "date":          req_date,
        "total_minutes": round(total, 1),
        "active_child":  active_child,
        "children":      children_list,
        "first_date":    first_date,
        "breakdown":     breakdown,
    })


# ---------------------------------------------------------------------------
# SCREEN TIME PDF / PRINTABLE REPORT
# ---------------------------------------------------------------------------
@app.get("/api/screentime/pdf")
@login_required()
def api_screentime_pdf():
    """Returns a printable HTML report for the given child + date or week."""
    u = g.user
    db = get_db()
    target_uid = u["id"]
    child_name = u["name"]
    child_avatar = "\U0001f464"

    if u["role"] in ("parent", "admin"):
        child_id = request.args.get("child_id", type=int)
        if child_id:
            c_row = db.execute(
                "SELECT * FROM children WHERE id=? AND (parent_id=? OR ?='admin')",
                (child_id, u["id"], u["role"])).fetchone()
            if c_row and c_row["user_id"]:
                target_uid = c_row["user_id"]
                child_name = c_row["name"]
                child_avatar = c_row["avatar"] or "\U0001f9d2"

    mode     = request.args.get("mode", "daily")   # "daily" or "weekly"
    req_date = request.args.get("date", date.today().isoformat())
    try:
        date.fromisoformat(req_date)
    except ValueError:
        req_date = date.today().isoformat()

    emoji_map = {a[0]: a[2] for a in APP_CATALOG}
    cat_map   = {a[0]: a[1] for a in APP_CATALOG}

    if mode == "weekly":
        start = (date.fromisoformat(req_date) - timedelta(days=6)).isoformat()
        rows = db.execute(
            """SELECT app_name, category, SUM(duration) mins, COUNT(*) sessions
               FROM sessions_log
               WHERE user_id=? AND session_date>=? AND session_date<=?
               GROUP BY app_name ORDER BY mins DESC""",
            (target_uid, start, req_date)).fetchall()
        period_label = "Week %s \u2013 %s" % (start, req_date)
    else:
        rows = db.execute(
            """SELECT app_name, category, SUM(duration) mins, COUNT(*) sessions
               FROM sessions_log
               WHERE user_id=? AND session_date=?
               GROUP BY app_name ORDER BY mins DESC""",
            (target_uid, req_date)).fetchall()
        period_label = req_date

    total = sum((r["mins"] or 0) for r in rows) or 0
    parent_row = db.execute("SELECT name FROM users WHERE id=?", (u["id"],)).fetchone()
    parent_name = parent_row["name"] if parent_row else "Parent"

    def fmt_mins(m):
        m = round(m or 0)
        if m < 60:
            return "%d min" % m
        return "%dh %02dm" % (m // 60, m % 60)

    rows_html = ""
    for i, r in enumerate(rows):
        app  = r["app_name"] or "Unknown"
        cat  = r["category"] or cat_map.get(app, "Other")
        em   = emoji_map.get(app, "\U0001f4f1")
        mins = round(r["mins"] or 0, 1)
        pct  = round(mins / max(1, total) * 100, 1)
        bg   = "#f8f8ff" if i % 2 == 0 else "#ffffff"
        rows_html += (
            "<tr style='background:%s'>"
            "<td style='padding:10px 14px'>%s <b>%s</b></td>"
            "<td style='padding:10px 14px;color:#6366f1'>%s</td>"
            "<td style='padding:10px 14px;text-align:center'>%d</td>"
            "<td style='padding:10px 14px;font-weight:700'>%s</td>"
            "<td style='padding:10px 14px;text-align:right'>%.1f%%</td>"
            "</tr>" % (bg, em, app, cat, r["sessions"], fmt_mins(mins), pct)
        )

    if not rows_html:
        rows_html = ("<tr><td colspan='5' style='padding:20px;text-align:center;"
                     "color:#71717a'>No sessions recorded for this period.</td></tr>")

    html = (
        "<!DOCTYPE html><html lang='en'><head>"
        "<meta charset='utf-8'>"
        "<title>ScreenSense Report &mdash; {period}</title>"
        "<style>"
        "body{{font-family:system-ui,sans-serif;max-width:900px;margin:40px auto;color:#18181b;background:#fff}}"
        "h1{{font-size:26px;font-weight:800;margin-bottom:4px}}"
        ".sub{{color:#71717a;font-size:14px;margin-bottom:28px}}"
        ".kpi-row{{display:flex;gap:20px;margin-bottom:28px}}"
        ".kpi{{background:#f4f4f5;border-radius:12px;padding:16px 24px;flex:1;text-align:center}}"
        ".kpi b{{display:block;font-size:28px;font-weight:800;color:#6366f1}}"
        ".kpi span{{font-size:12px;color:#71717a;text-transform:uppercase;letter-spacing:.5px}}"
        "table{{width:100%;border-collapse:collapse;border:1px solid #e5e7eb;border-radius:10px;overflow:hidden}}"
        "th{{background:#6366f1;color:#fff;padding:11px 14px;text-align:left;font-size:13px;font-weight:700}}"
        "td{{font-size:14px;border-bottom:1px solid #f0f0f0}}"
        ".footer{{margin-top:40px;font-size:12px;color:#a1a1aa;text-align:center;"
        "border-top:1px solid #e5e7eb;padding-top:16px}}"
        "@media print{{.no-print{{display:none}}}}"
        "</style></head><body>"
        "<div style='display:flex;align-items:center;gap:16px;margin-bottom:8px'>"
        "<div style='width:52px;height:52px;border-radius:50%;background:linear-gradient(135deg,#6366f1,#8b5cf6);"
        "display:flex;align-items:center;justify-content:center;font-size:26px'>{avatar}</div>"
        "<div><h1>ScreenSense &mdash; Screen Time Report</h1>"
        "<div class='sub'>Child: <b>{child}</b> &nbsp;|&nbsp; Period: <b>{period}</b>"
        " &nbsp;|&nbsp; Parent: {parent}</div></div></div>"
        "<div class='kpi-row'>"
        "<div class='kpi'><b>{total_time}</b><span>Total Screen Time</span></div>"
        "<div class='kpi'><b>{app_count}</b><span>Apps / Sites</span></div>"
        "<div class='kpi'><b>{sess_count}</b><span>Sessions</span></div>"
        "</div>"
        "<table><thead><tr>"
        "<th>App / Website</th><th>Category</th>"
        "<th style='text-align:center'>Sessions</th><th>Duration</th>"
        "<th style='text-align:right'>Share</th>"
        "</tr></thead><tbody>{rows}</tbody></table>"
        "<div class='footer'>"
        "ScreenSense Digital Wellbeing Platform &nbsp;|&nbsp; Generated {today}"
        "<br><span class='no-print' style='color:#6366f1;cursor:pointer' onclick='window.print()'>"
        "&#128424; Print / Save as PDF</span></div>"
        "</body></html>"
    ).format(
        period=period_label,
        avatar=child_avatar,
        child=child_name,
        parent=parent_name,
        total_time=fmt_mins(total),
        app_count=len(rows),
        sess_count=sum(r["sessions"] for r in rows),
        rows=rows_html,
        today=date.today().isoformat(),
    )

    from flask import Response
    return Response(
        html, mimetype="text/html",
        headers={"Content-Disposition":
                 "inline; filename=screensense_report_%s.html" % req_date}
    )


@app.get("/api/sleep")
@login_required()
def api_sleep():
    u = g.user
    s = summaries(u["id"], 56)
    last28 = s[-28:]
    scatter = []
    for x in last28:
        late = max(0.0, (x["centroid_time"] - 20.5) * 0.9 if x["centroid_time"] > 20.5 else 0.0)
        scatter.append({"late_use": round(late, 2), "bedtime": x["bedtime"]})

    weeks = []
    for w in range(8):
        chunk = s[w * 7:(w + 1) * 7]
        if chunk:
            weeks.append({"week": "W%d" % (w + 1), "sleep_hours": avg([c["sleep_hours"] for c in chunk], 7.5),
                          "sleep_score": round(avg([c["sleep_score"] for c in chunk], 80))})
        else:
            weeks.append({"week": "W%d" % (w + 1), "sleep_hours": 7.5, "sleep_score": 85})

    centroid = avg([x["centroid_time"] for x in s], parse_time_float(u["bedtime"], 23.0) - 1.5)
    bedtime = avg([x["bedtime"] for x in s], parse_time_float(u["bedtime"], 23.0))
    sleep_hours = avg([x["sleep_hours"] for x in s], 7.5)

    return jsonify({
        "metrics": {
            "centroid_time": centroid,
            "centroid_label": "%02d:%02d" % (int(centroid) % 24, int((centroid % 1) * 60)),
            "avg_bedtime": bedtime,
            "bedtime_label": "%02d:%02d" % (int(bedtime) % 24, int((bedtime % 1) * 60)),
            "avg_sleep_hours": sleep_hours,
            "sleep_latency_min": round(max(5, (centroid - 20.0) * 10)),
            "wake_time": u["wake_time"],
            "sleep_score": round(avg([x["sleep_score"] for x in s], 85)),
        },
        "scatter": scatter,
        "weekly": weeks,
        "research": {
            "title": "Smartphone use patterns and sleep quality in adolescents",
            "method": "Centroid-time model derived from telemetry & sleep onset validation",
            "finding": "Usage centroid after 22:00 is associated with significant sleep latency and reduced REM sleep quality.",
        },
    })


@app.get("/api/addiction")
@login_required()
def api_addiction():
    u = g.user
    s = summaries(u["id"], 56)
    score = s[-1]["addiction_score"] if s else 15
    weeks = []
    for w in range(8):
        chunk = s[w * 7:(w + 1) * 7]
        if chunk:
            weeks.append({"week": "W%d" % (w + 1), "score": round(avg([c["addiction_score"] for c in chunk], score))})
        else:
            weeks.append({"week": "W%d" % (w + 1), "score": score})

    factors = addiction_factors(u["id"])
    return jsonify({
        "score": score,
        "level": ("Low" if score < 35 else "Moderate" if score < 60 else "High" if score < 80 else "Severe"),
        "factors": factors,
        "trend": weeks,
        "radar": {
            "labels": [f["label"] for f in factors],
            "user": [f["score"] for f in factors],
            "benchmark": [25, 20, 20, 15, 25, 15],
        },
    })


@app.get("/api/wellbeing")
@login_required()
def api_wellbeing():
    u = g.user
    tips = row_list(get_db().execute("SELECT * FROM wellbeing_tips ORDER BY id"))
    s = summaries(u["id"], 14)
    streak = 0
    for x in reversed(s):
        if x["total_hours"] <= u["daily_goal"]:
            streak += 1
        else:
            break
    week = s[-7:] if s else []
    return jsonify({
        "tips": tips,
        "streak": streak,
        "message": ("You are %d day%s under your daily goal — fantastic work!" % (streak, "" if streak == 1 else "s"))
        if streak else "Connect your extension and keep daily usage under goal to start your streak.",
        "goals": [
            {"label": "Daily screen time", "current": round(avg([x["total_hours"] for x in week], 0.0), 1),
             "target": u["daily_goal"], "unit": "h", "invert": True},
            {"label": "Weekly screen time", "current": round(sum(x["total_hours"] for x in week), 1),
             "target": u["weekly_goal"], "unit": "h", "invert": True},
            {"label": "Sleep score", "current": round(avg([x["sleep_score"] for x in week], 85)),
             "target": 85, "unit": "", "invert": False},
            {"label": "Sleep hours", "current": round(avg([x["sleep_hours"] for x in week], 7.5), 1),
             "target": 8.0, "unit": "h", "invert": False},
        ],
    })


@app.get("/api/heatmap")
@login_required()
def api_heatmap():
    u = g.user
    db = get_db()
    target_uid = u["id"]
    child_id = request.args.get("child_id", type=int)
    if child_id and u["role"] in ("parent", "admin"):
        c_row = db.execute("SELECT * FROM children WHERE id=? AND (parent_id=? OR ?='admin')",
                           (child_id, u["id"], u["role"])).fetchone()
        if c_row and c_row["user_id"]:
            target_uid = c_row["user_id"]

    days = int(request.args.get("days", 84))
    s = {x["summary_date"]: x for x in summaries(target_uid, days)}
    goal = u["daily_goal"] or 4.0
    out = []
    for i in range(days):
        d = date.today() - timedelta(days=days - 1 - i)
        row = s.get(d.isoformat())
        h = row["total_hours"] if row else None
        if h is None:
            lvl = 0
        elif h < goal * 0.5:
            lvl = 1
        elif h < goal * 0.85:
            lvl = 2
        elif h <= goal * 1.15:
            lvl = 3
        else:
            lvl = 4
        out.append({"date": d.isoformat(), "hours": h, "level": lvl, "dow": (d.weekday() + 1) % 7})
    return jsonify({"days": out, "goal": goal})


# --------------------------------------------------------------------------
# PARENTAL CONTROL & CHILD REGISTRATION
# --------------------------------------------------------------------------
def children_payload(parent_id):
    db = get_db()
    kids = db.execute("SELECT * FROM children WHERE parent_id=? ORDER BY id", (parent_id,)).fetchall()
    out = []
    today_iso = date.today().isoformat()
    for k in kids:
        limits = row_list(db.execute(
            "SELECT * FROM app_limits WHERE child_id=? ORDER BY id", (k["id"],)))

        child_user = None
        if k["user_id"]:
            child_user = db.execute("SELECT id, name, email, age_group FROM users WHERE id=?", (k["user_id"],)).fetchone()

        # Retrieve ALL real devices linked to this child (by child_id)
        devices = row_list(db.execute(
            "SELECT * FROM devices WHERE child_id=? ORDER BY last_seen DESC", (k["id"],)
        ).fetchall())

        # Fallback: link existing real device via legacy device_id column (no creation)
        if not devices and k["device_id"]:
            d_fallback = db.execute("SELECT * FROM devices WHERE id=?", (k["device_id"],)).fetchone()
            if d_fallback:
                db.execute("UPDATE devices SET child_id=? WHERE id=?", (k["id"], d_fallback["id"]))
                db.commit()
                devices = [dict(d_fallback)]

        # Fallback: link existing real device via user_id (no creation)
        if not devices and k["user_id"]:
            d_user = db.execute("SELECT * FROM devices WHERE user_id=?", (k["user_id"],)).fetchone()
            if d_user:
                db.execute("UPDATE devices SET child_id=? WHERE id=?", (k["id"], d_user["id"]))
                db.execute("UPDATE children SET device_id=?, device=? WHERE id=?",
                           (d_user["id"], d_user["device_name"], k["id"]))
                db.commit()
                devices = [dict(d_user)]

        # NOTE (Batch 2A): No synthetic/phantom device is created here.
        # Devices are added only through explicit pairing (/api/pairing/*).

        # Annotate each device with dynamic online status and today's usage
        today_iso_inner = date.today().isoformat()
        for dev_item in devices:
            dev_item["online"] = is_device_online(dev_item)
            # Phase 2 Batch 2B: Isolate device usage today to the current child profile
            dev_usage = db.execute(
                """SELECT COALESCE(SUM(duration), 0) AS m FROM sessions_log
                   WHERE device_id=? AND child_id=? AND session_date=?""",
                (dev_item["id"], k["id"], today_iso_inner)
            ).fetchone()
            dev_item["today_mins"] = round(float(dev_usage["m"]) if dev_usage else 0.0)

        # Primary device = most-recently-seen device that is currently online;
        # fall back to the most-recently-seen device overall.
        online_devs = [d for d in devices if d.get("online")]
        primary_d = online_devs[0] if online_devs else (devices[0] if devices else None)

        # Combined usage across all devices for this child today
        sum_row = db.execute(
            "SELECT COALESCE(SUM(duration), 0) as m FROM sessions_log WHERE child_id=? AND session_date=?",
            (k["id"], today_iso)
        ).fetchone()
        combined_today_mins = round(float(sum_row["m"]) if sum_row else 0.0)

        # Sync app limit usage across all child devices today
        for lim in limits:
            app_dur = db.execute(
                """SELECT COALESCE(SUM(duration), 0) as m FROM sessions_log
                   WHERE child_id=? AND session_date=? AND (lower(app_name) = lower(?) OR lower(?) LIKE '%' || lower(app_name) || '%')""",
                (k["id"], today_iso, lim["app_name"], lim["app_name"])
            ).fetchone()["m"]
            lim["used_today"] = max(round(float(lim.get("used_today") or 0)), round(float(app_dur or 0)))

        exceeded = [l for l in limits if l["is_active"] and l["used_today"] >= l["daily_limit"]]
        used = sum(l["used_today"] for l in limits)
        risk = min(98, round(used / 6.0 + len(exceeded) * 15 + max(0, (14 - k["age"]) * 2)))

        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        active_blocks = row_list(db.execute("""
            SELECT b.*, COALESCE(d.device_name, 'All Devices') AS target_device_name
            FROM app_blocks b
            LEFT JOIN devices d ON b.device_id = d.id
            WHERE b.child_id=? AND b.status='active' AND (b.unblock_at IS NULL OR b.unblock_at > ?)
        """, (k["id"], now_str)).fetchall())

        # Focus score for today
        target_uid = k["user_id"] or parent_id
        summary_row = db.execute(
            "SELECT focus_score, addiction_score FROM daily_summary WHERE user_id=? AND summary_date=?",
            (target_uid, today_iso)
        ).fetchone()
        focus_score = summary_row["focus_score"] if summary_row and summary_row["focus_score"] is not None else 85

        # Focus schedules for this child
        focus_schedules = row_list(db.execute(
            """SELECT s.*, COALESCE(d.device_name, 'All Devices') as target_device_name
               FROM focus_schedules s
               LEFT JOIN devices d ON s.device_id=d.id
               WHERE s.child_id=? ORDER BY s.id DESC""",
            (k["id"],)
        ).fetchall())

        # Pending time requests for this child
        pending_requests = row_list(db.execute(
            """SELECT r.*, COALESCE(d.device_name, 'Device') as device_name
               FROM time_requests r
               LEFT JOIN devices d ON r.device_id=d.id
               WHERE r.child_id=? AND r.status='pending' ORDER BY r.id DESC""",
            (k["id"],)
        ).fetchall())

        # Child Focus Mode
        fm_row = db.execute("SELECT * FROM child_focus_mode WHERE child_id=?", (k["id"],)).fetchone()
        fm_data = {"enabled": False, "ends_at": None, "selected_targets": [], "duration_minutes": 60}
        if fm_row:
            fm_enabled = bool(fm_row["enabled"])
            if fm_enabled and fm_row["ends_at"] and fm_row["ends_at"] <= now_str:
                db.execute("UPDATE child_focus_mode SET enabled=0 WHERE child_id=?", (k["id"],))
                db.commit()
                fm_enabled = False
            fm_data = {
                "enabled": fm_enabled,
                "started_at": fm_row["started_at"],
                "ends_at": fm_row["ends_at"],
                "selected_targets": [t.strip() for t in (fm_row["selected_targets"] or "").split(",") if t.strip()],
                "duration_minutes": fm_row["duration_minutes"]
            }

        out.append({
            "id": k["id"],
            "name": k["name"],
            "age": k["age"],
            "avatar": k["avatar"] or "🧒",
            "pin": k["pin"] or "0000",
            "user_id": k["user_id"],
            "child_email": child_user["email"] if child_user else None,
            "device": primary_d["device_name"] if primary_d else (k["device"] or "No device paired"),
            "device_id": primary_d["id"] if primary_d else None,
            "device_token": primary_d["device_token"] if primary_d else None,
            "device_online": primary_d["online"] if primary_d else False,
            "battery": primary_d["battery"] if primary_d else 100,
            "active_app": primary_d["active_app"] if primary_d else "",
            "last_seen": primary_d["last_seen"] if primary_d else None,
            "devices": devices,
            "device_count": len(devices),
            "combined_today_mins": combined_today_mins,
            "limits": limits,
            "exceeded": [e["app_name"] for e in exceeded],
            "used_today": round(used),
            "risk": risk,
            "active_blocks": active_blocks,
            "focus_mode": fm_data,
            "focus_score": focus_score,
            "focus_schedules": focus_schedules,
            "pending_requests": pending_requests,
            "bedtime_lock": bool(k["bedtime_lock"]) if "bedtime_lock" in k.keys() else False,
            "content_filter": bool(k["content_filter"]) if "content_filter" in k.keys() else False,
            "screen_off": bool(k["screen_off"]) if "screen_off" in k.keys() else False,
            "email_report": bool(k["email_report"]) if "email_report" in k.keys() else True,
        })
    return out


@app.get("/api/parental")
@login_required("parent", "admin")
def api_parental():
    kids = children_payload(g.user["id"])
    db = get_db()
    # Read persistent controls from first child of parent if available, or session mirror / default
    first_child = db.execute(
        "SELECT bedtime_lock, content_filter, screen_off, email_report FROM children WHERE parent_id=? ORDER BY id LIMIT 1",
        (g.user["id"],)
    ).fetchone()
    if first_child:
        controls = {
            "bedtime_lock": bool(first_child["bedtime_lock"]),
            "content_filter": bool(first_child["content_filter"]),
            "screen_off": bool(first_child["screen_off"]),
            "email_report": bool(first_child["email_report"]),
        }
    else:
        controls = session.get("controls", {
            "bedtime_lock": True, "content_filter": True,
            "screen_off": False, "email_report": True
        })
    session["controls"] = controls
    return jsonify({
        "children": kids,
        "controls": controls
    })


@app.post("/api/parental/children/link")
@login_required("parent", "admin")
def api_parental_link_child():
    d = request.get_json(silent=True) or {}
    email = (d.get("email") or "").strip().lower()
    if not email:
        return jsonify({"error": "Child user email is required"}), 400

    db = get_db()
    child_user = db.execute("SELECT * FROM users WHERE lower(email)=?", (email,)).fetchone()
    if not child_user:
        return jsonify({"error": "No account found with email '%s'. Ensure the child account is registered first." % email}), 404

    if child_user["role"] != "child":
        return jsonify({"error": "Account '%s' is registered as a %s, not a child account." % (email, child_user["role"])}), 400

    existing_link = db.execute("SELECT * FROM children WHERE user_id=? AND parent_id=?", (child_user["id"], g.user["id"])).fetchone()
    if existing_link:
        return jsonify({"ok": True, "child_id": existing_link["id"], "message": "%s is already connected to your parental account." % child_user["name"]})

    other_link = db.execute("SELECT * FROM children WHERE user_id=? AND parent_id != ?", (child_user["id"], g.user["id"])).fetchone()
    if other_link:
        return jsonify({"error": "%s is already linked to another parent account." % child_user["name"]}), 400

    dev = db.execute("SELECT * FROM devices WHERE user_id=?", (child_user["id"],)).fetchone()
    dev_id = None
    dev_name = ""
    token = None
    if dev:
        dev_id = dev["id"]
        dev_name = dev["device_name"]
        token = dev["device_token"]
    else:
        # NOTE (Batch 2A): No synthetic device is created during child linking.
        # Device pairing happens via the pairing flow (/api/pairing/*).
        dev_id = None
        dev_name = ""

    age = 14 if child_user["age_group"] == "teen" else 12
    cur_c = db.execute(
        """INSERT INTO children (parent_id,name,age,avatar,pin,user_id,device_id,device)
           VALUES (?,?,?,?,?,?,?,?)""",
        (g.user["id"], child_user["name"], age, "🧒", "1234", child_user["id"], dev_id, dev_name))
    child_id = cur_c.lastrowid

    if dev_id:
        db.execute("UPDATE devices SET child_id=? WHERE id=?", (child_id, dev_id))

    lim_cnt = db.execute("SELECT COUNT(*) c FROM app_limits WHERE child_id=?", (child_id,)).fetchone()["c"]
    if lim_cnt == 0:
        default_limits = [
            ("Instagram", "📸", 60),
            ("YouTube", "📺", 90),
            ("Free Fire", "🎮", 45),
            ("WhatsApp", "💬", 60),
            ("Google Classroom", "🎓", 120),
        ]
        for app_n, emo, lim in default_limits:
            db.execute(
                """INSERT INTO app_limits (child_id,app_name,emoji,daily_limit,used_today,is_active)
                   VALUES (?,?,?,?,0,1)""", (child_id, app_n, emo, lim))

    db.commit()
    log_activity(g.user["id"], "parental", "Connected child account '%s' (%s)" % (child_user["name"], email), "green")
    notify(child_user["id"], "Connected to Parent", "Your ScreenSense account is now connected to %s." % g.user["name"], "info", "🛡️")
    notify(g.user["id"], "Child Connected", "Successfully linked %s (%s) to your Parental Dashboard." % (child_user["name"], email), "info", "🧒")

    return jsonify({"ok": True, "child_id": child_id, "device_token": token, "message": "Successfully linked %s!" % child_user["name"]}), 201


@app.post("/api/parental/children")
@login_required("parent", "admin")
def api_parental_create_child():
    d = request.get_json(silent=True) or {}
    name = (d.get("name") or "").strip()
    email = (d.get("email") or "").strip().lower()
    pwd = d.get("password") or ""
    age = int(d.get("age", 12))
    avatar = d.get("avatar", "🧒")
    pin = (d.get("pin") or "0000").strip()

    db = get_db()
    child_user_id = None

    if email:
        existing_user = db.execute("SELECT * FROM users WHERE lower(email)=?", (email,)).fetchone()
        if existing_user:
            if existing_user["role"] != "child":
                return jsonify({"error": "Account '%s' exists but is registered as a %s, not a child." % (email, existing_user["role"])}), 400
            # Phase 2 Batch 1 (Part C): Prevent cross-parent child linking.
            # If this child user is already linked to a DIFFERENT parent, reject.
            if g.user["role"] != "admin":
                other_link = db.execute(
                    "SELECT * FROM children WHERE user_id=? AND parent_id != ?",
                    (existing_user["id"], g.user["id"])
                ).fetchone()
                if other_link:
                    return jsonify({"error": "Account '%s' is already linked to another parent account." % email}), 400
            child_user_id = existing_user["id"]
            if not name:
                name = existing_user["name"]
        elif pwd:
            cur = db.execute(
                """INSERT INTO users (name,email,password,role,age_group,daily_goal,weekly_goal)
                   VALUES (?,?,?,?,?,?,?)""",
                (name or "Child", email, generate_password_hash(pwd), "child", "teen" if age >= 13 else "child", 3.0, 21.0))
            child_user_id = cur.lastrowid

    if not name:
        return jsonify({"error": "Child's name is required"}), 400

    if not child_user_id:
        shadow_email = f"child_{secrets.token_hex(6)}@screensense.local"
        # Shadow accounts get a random secure password (they log in via parent dashboard, not directly)
        shadow_pwd = generate_password_hash(secrets.token_hex(16))
        cur_u = db.execute(
            """INSERT INTO users (name,email,password,role,age_group,daily_goal,weekly_goal)
               VALUES (?,?,?,?,?,?,?)""",
            (name, shadow_email, shadow_pwd, "child", "teen" if age >= 13 else "child", 3.0, 21.0))
        child_user_id = cur_u.lastrowid

    cur = db.execute(
        """INSERT INTO children (parent_id,name,age,avatar,pin,user_id,bedtime_lock,content_filter,screen_off,email_report)
           VALUES (?,?,?,?,?,?,0,0,0,1)""",
        (g.user["id"], name, age, avatar, pin, child_user_id))
    child_id = cur.lastrowid

    default_limits = [
        ("Instagram", "📸", 60),
        ("YouTube", "📺", 90),
        ("Free Fire", "🎮", 45),
        ("WhatsApp", "💬", 60),
        ("Google Classroom", "🎓", 120),
    ]
    for app_n, emo, lim in default_limits:
        db.execute(
            """INSERT INTO app_limits (child_id,app_name,emoji,daily_limit,used_today,is_active)
               VALUES (?,?,?,?,0,1)""", (child_id, app_n, emo, lim))

    dev_name = (d.get("device_name") or ("%s Device" % name)).strip()
    clean_prefix = "".join(c for c in dev_name.upper() if c.isalnum())[:8] or "DEV"
    token = "SS-%s-%s" % (clean_prefix, secrets.token_hex(3).upper())
    device_uuid = (d.get("device_uuid") or "").strip() or ("DEV-UUID-" + secrets.token_hex(6).upper())
    cur_d = db.execute(
        """INSERT INTO devices (user_id,child_id,device_name,device_type,device_token,device_uuid,os_version,is_online,battery,last_seen)
           VALUES (?,?,?,?,?,?,?,0,100,?)""",
        (child_user_id, child_id, dev_name, d.get("device_type", "laptop"), token, device_uuid,
         d.get("os_version", "Chrome Extension"), datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
    dev_id = cur_d.lastrowid
    db.execute("UPDATE children SET device_id=?, device=? WHERE id=?", (dev_id, dev_name, child_id))

    db.commit()
    log_activity(g.user["id"], "parental", "Added child profile: %s" % name, "green")
    if child_user_id:
        notify(child_user_id, "Connected to Parent", "Your ScreenSense account is now connected to %s." % g.user["name"], "info", "🛡️")
    return jsonify({"ok": True, "child_id": child_id, "device_token": token}), 201


@app.get("/api/child/status")
@login_required()
def api_child_status():
    u = g.user
    db = get_db()
    child_rec = db.execute("SELECT * FROM children WHERE user_id=?", (u["id"],)).fetchone()
    parent_info = None
    if child_rec:
        parent = db.execute("SELECT id, name, email, phone FROM users WHERE id=?", (child_rec["parent_id"],)).fetchone()
        if parent:
            parent_info = {"name": parent["name"], "email": parent["email"]}

    devs = db.execute("SELECT * FROM devices WHERE user_id=? OR (child_id IS NOT NULL AND child_id=?)",
                      (u["id"], child_rec["id"] if child_rec else -1)).fetchall()
    
    # NOTE (Batch 2A): No synthetic device is created on GET /api/child/status.
    # A device is only registered via the pairing flow (/api/pairing/*).

    limits = []
    if child_rec:
        limits = row_list(db.execute("SELECT * FROM app_limits WHERE child_id=? AND is_active=1", (child_rec["id"],)).fetchall())

    return jsonify({
        "user": public_user(u),
        "linked": bool(parent_info),
        "parent": parent_info,
        "child_id": child_rec["id"] if child_rec else None,
        "devices": row_list(devs),
        "limits": limits
    })


@app.post("/api/child/link-parent")
@login_required("child")
def api_child_link_parent():
    d = request.get_json(silent=True) or {}
    parent_email = (d.get("email") or "").strip().lower()
    if not parent_email:
        return jsonify({"error": "Parent email address is required"}), 400

    db = get_db()
    parent = db.execute("SELECT * FROM users WHERE lower(email)=? AND role IN ('parent', 'admin')", (parent_email,)).fetchone()
    if not parent:
        return jsonify({"error": "No parent account found with email '%s'." % parent_email}), 404

    existing = db.execute("SELECT * FROM children WHERE user_id=?", (g.user["id"],)).fetchone()
    if existing:
        if existing["parent_id"] == parent["id"]:
            return jsonify({"ok": True, "message": "Already linked to parent %s." % parent["name"]})
        else:
            return jsonify({"error": "Your account is already linked to another parent."}), 400

    dev = db.execute("SELECT * FROM devices WHERE user_id=?", (g.user["id"],)).fetchone()
    dev_id = dev["id"] if dev else None
    dev_name = dev["device_name"] if dev else ("%s Device" % g.user["name"])

    age = 14 if g.user["age_group"] == "teen" else 12
    cur_c = db.execute(
        """INSERT INTO children (parent_id,name,age,avatar,pin,user_id,device_id,device)
           VALUES (?,?,?,?,?,?,?,?)""",
        (parent["id"], g.user["name"], age, "🧒", "1234", g.user["id"], dev_id, dev_name))
    child_id = cur_c.lastrowid

    if dev_id:
        db.execute("UPDATE devices SET child_id=? WHERE id=?", (child_id, dev_id))

    default_limits = [
        ("Instagram", "📸", 60),
        ("YouTube", "📺", 90),
        ("Free Fire", "🎮", 45),
        ("WhatsApp", "💬", 60),
        ("Google Classroom", "🎓", 120),
    ]
    for app_n, emo, lim in default_limits:
        db.execute(
            """INSERT INTO app_limits (child_id,app_name,emoji,daily_limit,used_today,is_active)
               VALUES (?,?,?,?,0,1)""", (child_id, app_n, emo, lim))

    db.commit()
    log_activity(g.user["id"], "parental", "Linked account to parent '%s' (%s)" % (parent["name"], parent_email), "green")
    notify(parent["id"], "Child Connected", "%s (%s) connected to your Parental Account." % (g.user["name"], g.user["email"]), "info", "🧒")
    return jsonify({"ok": True, "parent": {"name": parent["name"], "email": parent["email"]}, "message": "Successfully linked to parent %s!" % parent["name"]})


@app.put("/api/parental/children/<int:cid>")
@login_required("parent", "admin")
def api_parental_update_child(cid):
    d = request.get_json(silent=True) or {}
    db = get_db()
    c = db.execute("SELECT * FROM children WHERE id=? AND parent_id=?", (cid, g.user["id"])).fetchone()
    if not c:
        return jsonify({"error": "Child not found"}), 404

    fields, vals = [], []
    for k in ("name", "age", "avatar", "pin", "device", "device_id"):
        if k in d:
            fields.append("%s=?" % k)
            vals.append(d[k])
    if fields:
        vals.append(cid)
        db.execute("UPDATE children SET %s WHERE id=?" % ",".join(fields), vals)
        db.commit()
    return jsonify({"ok": True})


@app.delete("/api/parental/children/<int:cid>")
@login_required("parent", "admin")
def api_parental_delete_child(cid):
    db = get_db()
    c = db.execute("SELECT * FROM children WHERE id=? AND parent_id=?", (cid, g.user["id"])).fetchone()
    if not c:
        return jsonify({"error": "Child not found"}), 404

    # Phase 2 Batch 2C-1 (P0): Invalidate/unpair all devices belonging to this child
    # reusing the Batch 2B unpair/release lifecycle mechanism so tokens cannot authenticate
    child_devs = db.execute("SELECT id, device_name, device_token FROM devices WHERE child_id=?", (cid,)).fetchall()
    for d_row in child_devs:
        db.execute("DELETE FROM devices WHERE id=?", (d_row["id"],))
        log_activity(g.user["id"], "device", "Revoked/unpaired device '%s' on child deletion" % d_row["device_name"], "red")

    db.execute("DELETE FROM app_limits WHERE child_id=?", (cid,))
    db.execute("DELETE FROM children WHERE id=?", (cid,))
    db.commit()
    log_activity(g.user["id"], "parental", "Removed child profile: %s" % c["name"], "red")
    return jsonify({"ok": True})


@app.post("/api/parental/toggle")
@login_required("parent", "admin")
def api_parental_toggle():
    d = request.get_json(silent=True) or {}
    db = get_db()
    if d.get("limit_id"):
        # Phase 2 Batch 2C-1 (P1): Fix IDOR — verify limit -> child -> parent ownership
        row = db.execute("""
            SELECT l.id, l.app_name, l.is_active, l.child_id
            FROM app_limits l
            JOIN children c ON l.child_id = c.id
            WHERE l.id = ? AND c.parent_id = ?
        """, (d["limit_id"], g.user["id"])).fetchone()
        if not row:
            exists = db.execute("SELECT id FROM app_limits WHERE id=?", (d["limit_id"],)).fetchone()
            if exists:
                return jsonify({"error": "Unauthorized"}), 403
            return jsonify({"error": "Limit not found"}), 404
        new = 0 if row["is_active"] else 1
        db.execute("UPDATE app_limits SET is_active=? WHERE id=?", (new, row["id"]))
        db.commit()
        log_activity(g.user["id"], "parental",
                     "%s limit %s" % (row["app_name"], "enabled" if new else "disabled"),
                     "blue" if new else "gray")
        return jsonify({"ok": True, "is_active": new})

    control = d.get("control")
    if control:
        valid_controls = {"bedtime_lock", "content_filter", "screen_off", "email_report"}
        if control not in valid_controls:
            return jsonify({"error": "Invalid control"}), 400

        child_id = d.get("child_id")
        val = None
        if "value" in d:
            val = bool(d["value"])

        if child_id:
            # Explicit child targeted — check parent ownership
            child = db.execute("SELECT * FROM children WHERE id=?", (child_id,)).fetchone()
            if not child:
                return jsonify({"error": "Child not found"}), 404
            if child["parent_id"] != g.user["id"] and g.user["role"] != "admin":
                return jsonify({"error": "Unauthorized"}), 403

            if val is None:
                current_val = bool(child[control]) if control in child.keys() else False
                val = not current_val

            db.execute(f"UPDATE children SET {control}=? WHERE id=?", (1 if val else 0, child["id"]))
            db.commit()
        else:
            # Household supervision: applies to all children of this parent
            children = db.execute("SELECT * FROM children WHERE parent_id=?", (g.user["id"],)).fetchall()
            if val is None:
                if children:
                    current_val = bool(children[0][control]) if control in children[0].keys() else False
                    val = not current_val
                else:
                    controls = session.get("controls", {"bedtime_lock": True, "content_filter": True, "screen_off": False, "email_report": True})
                    val = not controls.get(control, False)

            if children:
                db.execute(f"UPDATE children SET {control}=? WHERE parent_id=?", (1 if val else 0, g.user["id"]))
                db.commit()

        # Update session mirror for UI backward compatibility
        controls = session.get("controls", {"bedtime_lock": True, "content_filter": True,
                                            "screen_off": False, "email_report": True})
        controls[control] = val
        session["controls"] = controls

        log_activity(g.user["id"], "parental", "%s set to %s" % (control.replace("_", " ").title(),
                                                                 "ON" if val else "OFF"), "blue")
        return jsonify({"ok": True, "controls": controls, "control": control, "value": val})

    return jsonify({"error": "Nothing to toggle"}), 400


# --------------------------------------------------------------------------
# KIDS ADDICTION & CONTROL
# --------------------------------------------------------------------------
@app.get("/api/kids")
@login_required("parent", "admin")
def api_kids():
    kids = children_payload(g.user["id"])
    for k in kids:
        base = k["risk"]
        k["trend"] = [{"week": "W%d" % (i + 1),
                       "score": max(5, min(98, round(base - (7 - i) * 1.5)))}
                      for i in range(8)]
        k["factors"] = [
            {"label": "Apps over limit", "value": "%d" % len(k["exceeded"]),
             "score": min(100, len(k["exceeded"]) * 35)},
            {"label": "Minutes used today", "value": "%d min" % k["used_today"],
             "score": min(100, round(k["used_today"] / 3.0))},
            {"label": "Supervised device", "value": "Online" if k["device_online"] else "Offline",
             "score": 15 if k["device_online"] else 60},
            {"label": "Age sensitivity index", "value": "%d yrs" % k["age"],
             "score": max(10, (16 - k["age"]) * 10)},
        ]
    db = get_db()
    parent = db.execute("SELECT kids_mode FROM users WHERE id=?", (g.user["id"],)).fetchone()
    kids_mode = (parent["kids_mode"] if parent and parent["kids_mode"] else "balanced") if parent else "balanced"
    return jsonify({"children": kids, "mode": kids_mode})


@app.post("/api/kids/limit")
@login_required("parent", "admin")
def api_kids_limit():
    d = request.get_json(silent=True) or {}
    db = get_db()
    lid = d.get("limit_id")
    if lid:
        row = db.execute("SELECT * FROM app_limits WHERE id=?", (lid,)).fetchone()
        if not row:
            return jsonify({"error": "Limit not found"}), 404
        # Phase 2 Batch 1 (Part B): Verify the limit belongs to a child owned by this parent.
        if g.user["role"] != "admin":
            owns = db.execute(
                "SELECT 1 FROM children WHERE id=? AND parent_id=?",
                (row["child_id"], g.user["id"])
            ).fetchone()
            if not owns:
                return jsonify({"error": "Unauthorized: limit does not belong to your child"}), 403
        val = float(d.get("daily_limit", row["daily_limit"]))
        db.execute("UPDATE app_limits SET daily_limit=? WHERE id=?", (val, lid))
        db.commit()
        log_activity(g.user["id"], "limit", "%s limit set to %d min" % (row["app_name"], int(val)), "amber")
        return jsonify({"ok": True, "daily_limit": val})

    child_id = d.get("child_id")
    if not child_id or not d.get("app_name"):
        return jsonify({"error": "child_id and app_name required"}), 400

    # Phase 2 Batch 1 (Part B): Verify child_id belongs to this parent before inserting.
    if g.user["role"] != "admin":
        child_check = db.execute(
            "SELECT 1 FROM children WHERE id=? AND parent_id=?",
            (child_id, g.user["id"])
        ).fetchone()
        if not child_check:
            return jsonify({"error": "Unauthorized: child does not belong to your account"}), 403

    emoji = d.get("emoji") or next((a[2] for a in APP_CATALOG if a[0] == d["app_name"]), "📱")
    daily_limit = float(d.get("daily_limit", 60))
    existing = db.execute(
        "SELECT id FROM app_limits WHERE child_id=? AND (lower(app_name)=lower(?) OR lower(?) LIKE '%' || lower(app_name) || '%')",
        (child_id, d["app_name"], d["app_name"])
    ).fetchone()
    if existing:
        db.execute("""UPDATE app_limits SET daily_limit=?, emoji=?, is_active=1
                      WHERE child_id=? AND (lower(app_name)=lower(?) OR lower(?) LIKE '%' || lower(app_name) || '%')""",
                   (daily_limit, emoji, child_id, d["app_name"], d["app_name"]))
    else:
        db.execute("""INSERT INTO app_limits (child_id,app_name,emoji,daily_limit,used_today,is_active)
                      VALUES (?,?,?,?,0,1)""",
                   (child_id, d["app_name"], emoji, daily_limit))
    db.commit()
    log_activity(g.user["id"], "limit", "Added limit for %s" % d["app_name"], "amber")
    return jsonify({"ok": True}), 201


@app.delete("/api/kids/limit/<int:lid>")
@login_required("parent", "admin")
def api_kids_delete_limit(lid):
    db = get_db()
    # Phase 2 Batch 1 (Part B): Verify ownership before deleting.
    row = db.execute("SELECT * FROM app_limits WHERE id=?", (lid,)).fetchone()
    if not row:
        return jsonify({"error": "Limit not found"}), 404
    if g.user["role"] != "admin":
        owns = db.execute(
            "SELECT 1 FROM children WHERE id=? AND parent_id=?",
            (row["child_id"], g.user["id"])
        ).fetchone()
        if not owns:
            return jsonify({"error": "Unauthorized: limit does not belong to your child"}), 403
    db.execute("DELETE FROM app_limits WHERE id=?", (lid,))
    db.commit()
    return jsonify({"ok": True})


@app.post("/api/kids/mode")
@login_required("parent", "admin")
def api_kids_mode():
    d = request.get_json(silent=True) or {}
    mode = d.get("mode", "balanced")
    if mode not in ("strict", "balanced", "relaxed"):
        return jsonify({"error": "mode must be strict, balanced or relaxed"}), 400
    factor = {"strict": 0.6, "balanced": 1.0, "relaxed": 1.4}[mode]
    base = {"Instagram": 60, "YouTube": 90, "Free Fire": 45, "WhatsApp": 60,
            "Google Classroom": 120, "Snapchat": 30, "Games": 45}
    db = get_db()
    kids = db.execute("SELECT id FROM children WHERE parent_id=?", (g.user["id"],)).fetchall()
    for k in kids:
        for l in db.execute("SELECT * FROM app_limits WHERE child_id=?", (k["id"],)).fetchall():
            db.execute("UPDATE app_limits SET daily_limit=? WHERE id=?",
                       (round(base.get(l["app_name"], 60) * factor), l["id"]))
    db.commit()
    # Phase 2 Batch 2C-2B: persist kids_mode in DB (not just session) so it survives logout/restart
    db.execute("UPDATE users SET kids_mode=? WHERE id=?", (mode, g.user["id"]))
    session["kids_mode"] = mode  # keep session copy for quick read (optional convenience)
    log_activity(g.user["id"], "parental", "Addiction control mode set to %s" % mode.upper(), "purple")
    notify(g.user["id"], "Control Mode Updated", "All app limits recalibrated for %s mode." % mode.title(), "limit", "⚙️")
    return jsonify({"ok": True, "mode": mode})


@app.post("/api/kids/action")
@login_required("parent", "admin")
def api_kids_action():
    d = request.get_json(silent=True) or {}
    action = d.get("action")
    child_id = d.get("child_id")
    device_id = d.get("device_id")

    labels = {
        "bedtime": ("Bedtime Lock Applied", "All child devices will lock at bedtime tonight.", "blue"),
        "pause": ("Screen Paused", "All supervised devices paused for 15 minutes.", "red"),
        "unlock": ("30-Minute Unlock Granted", "Limits extended for the next 30 minutes.", "green"),
        "block_social": ("Recreational Apps Blocked", "Social media & gaming apps temporarily blocked.", "amber"),
    }
    if action not in labels:
        return jsonify({"error": "Unknown action"}), 400

    db = get_db()

    # Resolve target children with strict parent ownership
    if child_id:
        child = db.execute("SELECT * FROM children WHERE id=?", (child_id,)).fetchone()
        if not child:
            return jsonify({"error": "Child not found"}), 404
        if child["parent_id"] != g.user["id"] and g.user["role"] != "admin":
            return jsonify({"error": "Unauthorized"}), 403
        target_children = [child]
    else:
        target_children = db.execute("SELECT * FROM children WHERE parent_id=?", (g.user["id"],)).fetchall()

    if not target_children and g.user["role"] != "admin":
        return jsonify({"error": "No children found for this account"}), 404

    # Verify device_id belongs to target child if supplied
    if device_id:
        dev_row = db.execute("SELECT * FROM devices WHERE id=?", (device_id,)).fetchone()
        target_cids = {c["id"] for c in target_children}
        if not dev_row or dev_row["child_id"] not in target_cids:
            return jsonify({"error": "Device does not belong to target child"}), 403

    now = datetime.now()
    now_str = now.strftime("%Y-%m-%d %H:%M:%S")
    title, body, color = labels[action]

    if action == "pause":
        unblock_time = (now + timedelta(minutes=15)).strftime("%Y-%m-%d %H:%M:%S")
        for c in target_children:
            db.execute("UPDATE children SET screen_off=1 WHERE id=?", (c["id"],))
            for app_n, cat_n, _ in APP_CATALOG:
                pkg_n = KNOWN_PACKAGES.get(app_n.lower(), "")
                db.execute("""
                    INSERT INTO app_blocks (child_id, device_id, app_name, package_name, blocked_at, unblock_at, block_reason, status)
                    VALUES (?, ?, ?, ?, ?, ?, 'Quick Action: Screen Paused (15m)', 'active')
                """, (c["id"], device_id, app_n, pkg_n, now_str, unblock_time))
        db.commit()

    elif action == "unlock":
        for c in target_children:
            db.execute("UPDATE children SET screen_off=0, bedtime_lock=0 WHERE id=?", (c["id"],))
            db.execute("""
                UPDATE app_blocks SET status='parent_unblocked'
                WHERE child_id=? AND status='active'
                  AND (block_reason LIKE 'Quick Action:%' OR block_reason LIKE '%Bedtime Lock%' OR block_reason LIKE '%Screen Paused%')
            """, (c["id"],))
        db.commit()

    elif action == "bedtime":
        unblock_time = (now + timedelta(hours=10)).strftime("%Y-%m-%d %H:%M:%S")
        for c in target_children:
            db.execute("UPDATE children SET bedtime_lock=1 WHERE id=?", (c["id"],))
            for app_n, cat_n, _ in APP_CATALOG:
                if cat_n in ("Social Media", "Games", "Video"):
                    pkg_n = KNOWN_PACKAGES.get(app_n.lower(), "")
                    db.execute("""
                        INSERT INTO app_blocks (child_id, device_id, app_name, package_name, blocked_at, unblock_at, block_reason, status)
                        VALUES (?, ?, ?, ?, ?, ?, 'Quick Action: Bedtime Lock Applied', 'active')
                    """, (c["id"], device_id, app_n, pkg_n, now_str, unblock_time))
        db.commit()

    elif action == "block_social":
        unblock_time = (now + timedelta(hours=24)).strftime("%Y-%m-%d %H:%M:%S")
        for c in target_children:
            for app_n, cat_n, _ in APP_CATALOG:
                if cat_n in ("Social Media", "Games"):
                    pkg_n = KNOWN_PACKAGES.get(app_n.lower(), "")
                    db.execute("""
                        INSERT INTO app_blocks (child_id, device_id, app_name, package_name, blocked_at, unblock_at, block_reason, status)
                        VALUES (?, ?, ?, ?, ?, ?, 'Quick Action: Block Social & Gaming', 'active')
                    """, (c["id"], device_id, app_n, pkg_n, now_str, unblock_time))
        db.commit()

    log_activity(g.user["id"], "parental", title, color)
    notify(g.user["id"], title, body, "limit", "🛡️")
    return jsonify({"ok": True, "title": title, "body": body})


# --------------------------------------------------------------------------
# DEVICES & TOKEN PAIRING APIS
# --------------------------------------------------------------------------
@app.get("/api/devices")
@login_required()
def api_devices():
    u = g.user
    db = get_db()
    if u["role"] == "admin":
        rows = db.execute("""SELECT d.*, us.name owner, c.name child_name FROM devices d
                             JOIN users us ON us.id=d.user_id
                             LEFT JOIN children c ON c.id=d.child_id ORDER BY d.id DESC""").fetchall()
    else:
        # Get devices owned by user or by their registered children
        rows = db.execute("""SELECT d.*, us.name owner, c.name child_name FROM devices d
                             JOIN users us ON us.id=d.user_id
                             LEFT JOIN children c ON c.id=d.child_id
                             WHERE d.user_id=? OR d.child_id IN (SELECT id FROM children WHERE parent_id=?)
                             ORDER BY d.id DESC""",
                          (u["id"], u["id"])).fetchall()
    return jsonify({"devices": row_list(rows)})


@app.post("/api/devices")
@login_required()
def api_devices_create():
    d = request.get_json(silent=True) or {}
    name = (d.get("device_name") or "").strip()
    if not name:
        return jsonify({"error": "Device name is required"}), 400

    # Generate distinct secure pairing token
    clean_prefix = "".join(c for c in name.upper() if c.isalnum())[:8] or "DEV"
    token = "SS-%s-%s" % (clean_prefix, secrets.token_hex(3).upper())

    db = get_db()
    child_id = d.get("child_id")
    target_user_id = g.user["id"]

    if child_id:
        # Phase 2 Batch 1 (Part A): Verify child_id belongs to the requesting parent.
        if g.user["role"] != "admin":
            child = db.execute(
                "SELECT * FROM children WHERE id=? AND parent_id=?",
                (child_id, g.user["id"])
            ).fetchone()
        else:
            child = db.execute("SELECT * FROM children WHERE id=?", (child_id,)).fetchone()
        if not child:
            return jsonify({"error": "Unauthorized: child does not belong to your account"}), 403
        if child["user_id"]:
            target_user_id = child["user_id"]

    device_uuid = (d.get("device_uuid") or "").strip() or ("DEV-UUID-" + secrets.token_hex(6).upper())

    cur = db.execute(
        """INSERT INTO devices (user_id,child_id,device_name,device_type,device_token,device_uuid,os_version,is_online,battery,last_seen)
           VALUES (?,?,?,?,?,?,?,0,100,?)""",
        (target_user_id, child_id, name, d.get("device_type", "laptop"), token, device_uuid,
         d.get("os_version", "Windows 11 / Chrome"), datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
    dev_id = cur.lastrowid

    if child_id:
        db.execute("UPDATE children SET device_id=?, device=? WHERE id=?", (dev_id, name, child_id))

    db.commit()
    log_activity(g.user["id"], "device", "Registered device '%s' (Token: %s, UUID: %s)" % (name, token, device_uuid), "green")
    notify(g.user["id"], "Device Registered", "New device '%s' paired. Copy token to ScreenSense extension." % name, "device", "📱")

    return jsonify({
        "ok": True,
        "device": {
            "id": dev_id,
            "device_name": name,
            "device_token": token,
            "device_type": d.get("device_type", "laptop"),
            "is_online": False,
            "battery": 100,
        }
    }), 201


@app.route("/api/devices/<int:did>/unpair", methods=["POST"])
@app.delete("/api/devices/<int:did>")
@login_required()
def api_devices_delete(did):
    db = get_db()
    d = db.execute("SELECT * FROM devices WHERE id=?", (did,)).fetchone()
    if not d:
        return jsonify({"error": "Device not found"}), 404
    if g.user["role"] != "admin":
        is_owner = False
        if d["user_id"] == g.user["id"]:
            is_owner = True
        elif d["child_id"]:
            child = db.execute("SELECT * FROM children WHERE id=? AND parent_id=?", (d["child_id"], g.user["id"])).fetchone()
            if child:
                is_owner = True
        if not is_owner:
            return jsonify({"error": "Unauthorized"}), 403

    db.execute("UPDATE children SET device_id=NULL, device='' WHERE device_id=?", (did,))
    db.execute("DELETE FROM devices WHERE id=?", (did,))
    db.commit()
    log_activity(g.user["id"], "device", "Unregistered/unpaired device '%s'" % d["device_name"], "red")
    return jsonify({"ok": True, "message": "Device unpaired successfully"})


@app.get("/api/devices/<int:did>/status")
@login_required()
def api_device_status(did):
    db = get_db()
    d = db.execute("SELECT * FROM devices WHERE id=?", (did,)).fetchone()
    if not d:
        return jsonify({"error": "Device not found"}), 404
    # Phase 2 Batch 1 (Part A): Authorization check — only owner, parent-of-child, or admin may read.
    if g.user["role"] != "admin":
        owned_directly = (d["user_id"] == g.user["id"])
        owned_via_child = False
        if d["child_id"]:
            child_check = db.execute(
                "SELECT 1 FROM children WHERE id=? AND parent_id=?",
                (d["child_id"], g.user["id"])
            ).fetchone()
            owned_via_child = bool(child_check)
        if not owned_directly and not owned_via_child:
            return jsonify({"error": "Unauthorized"}), 403
    return jsonify({"ok": True, "device": dict(d)})


# --------------------------------------------------------------------------
# EXTENSION & DEVICE REST API (Authenticated by X-Device-Token)
# --------------------------------------------------------------------------
@app.post("/api/device/ping")
@device_required
def api_device_ping():
    d = request.get_json(silent=True) or {}
    dev = g.device
    db = get_db()
    batt = int(d.get("battery", dev["battery"] or 100))
    active_app = (d.get("active_app") or "").strip()
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    # Tamper Detection
    access_enabled = d.get("accessibility_enabled")
    usage_granted = d.get("usage_access_granted")

    prev_access = dev.get("accessibility_enabled", 1)
    prev_usage = dev.get("usage_access_granted", 1)

    child = db.execute("SELECT * FROM children WHERE id=?", (dev["child_id"],)).fetchone() if dev["child_id"] else None
    c_name = child["name"] if child else "Child"
    p_id = child["parent_id"] if child else dev["user_id"]

    if access_enabled is False and prev_access != 0:
        notify(p_id, "⚠️ Security Alert", f"Accessibility protection was turned OFF on {c_name}'s {dev['device_name']}!", "parental", "⚠️")
        log_activity(p_id, "parental", f"TAMPER ALERT: Accessibility service disabled on {dev['device_name']} ({c_name})", "red", dev["id"])

    if usage_granted is False and prev_usage != 0:
        notify(p_id, "⚠️ Security Alert", f"Usage Stats permission was revoked on {c_name}'s {dev['device_name']}!", "parental", "⚠️")
        log_activity(p_id, "parental", f"TAMPER ALERT: Usage access revoked on {dev['device_name']} ({c_name})", "red", dev["id"])

    # is_online column is no longer used for status — online/offline is derived
    # dynamically from last_seen via is_device_online(). We only update last_seen.
    update_cols = ["battery=?", "active_app=?", "last_seen=?"]
    params = [batt, active_app, now_str]
    if access_enabled is not None:
        update_cols.append("accessibility_enabled=?")
        params.append(1 if access_enabled else 0)
    if usage_granted is not None:
        update_cols.append("usage_access_granted=?")
        params.append(1 if usage_granted else 0)
    device_uuid = (d.get("device_uuid") or "").strip()
    if device_uuid and not dev.get("device_uuid"):
        update_cols.append("device_uuid=?")
        params.append(device_uuid)
    params.append(dev["id"])

    db.execute(f"UPDATE devices SET {', '.join(update_cols)} WHERE id=?", params)
    db.execute("INSERT INTO device_heartbeat (device_id,battery,active_app,screen_on) VALUES (?,?,?,?)",
               (dev["id"], batt, active_app, 1 if d.get("screen_on", True) else 0))
    db.commit()
    tamper_flag = bool(access_enabled is False or usage_granted is False)
    return jsonify({
        "ok": True,
        "device": dev["device_name"],
        "is_online": True,
        "tamper_alert": tamper_flag,
        "server_time": datetime.now().isoformat()
    })


SYSTEM_PACKAGES_TO_SKIP = {
    "com.example.mywebapp",
    "com.android.systemui",
    "com.google.android.dialer",
    "com.android.dialer",
    "com.android.phone",
    "com.android.incallui",
    "com.google.android.permissioncontroller",
    "com.android.permissioncontroller",
    "com.google.android.packageinstaller",
    "com.android.packageinstaller",
    "com.google.android.marvin.talkback",
    "com.google.android.setupwizard",
    "com.motorola.launcher3",
    "com.motorola.uxcore",
}


def _process_and_store_session(dev, item):
    """Stores incoming telemetry session with deduplication, midnight splitting, and auto-blocking."""
    db = get_db()
    app_name = (item.get("app_name") or "Web Browsing").strip()
    pkg = (item.get("package_name") or "").strip()

    # Phase 8: Filter system, launcher, dialer, and internal packages to match Digital Wellbeing
    if pkg:
        pkg_lower = pkg.lower()
        if (pkg_lower in SYSTEM_PACKAGES_TO_SKIP or
            "launcher" in pkg_lower or
            "dialer" in pkg_lower or
            "incall" in pkg_lower):
            return None

    cat = item.get("category") or next((a[1] for a in APP_CATALOG if a[0].lower() in app_name.lower()), "Other")
    try:
        raw_dur = float(item.get("duration", 0))
    except (ValueError, TypeError):
        return None
    if raw_dur <= 0:
        return None
    dur = round(raw_dur, 1)
    now = datetime.now()

    st = item.get("start_time") or (now - timedelta(minutes=dur)).strftime("%Y-%m-%d %H:%M:%S")
    try:
        sdt = datetime.strptime(st, "%Y-%m-%d %H:%M:%S")
    except Exception:
        sdt = now
        st = sdt.strftime("%Y-%m-%d %H:%M:%S")

    et = item.get("end_time") or (sdt + timedelta(minutes=dur)).strftime("%Y-%m-%d %H:%M:%S")
    try:
        edt = datetime.strptime(et, "%Y-%m-%d %H:%M:%S")
    except Exception:
        edt = sdt + timedelta(minutes=dur)
        et = edt.strftime("%Y-%m-%d %H:%M:%S")

    # Phase 9: Midnight crossing handling — split session proportionally across midnight
    if sdt.date() != edt.date():
        midnight = datetime(edt.year, edt.month, edt.day, 0, 0, 0)
        dur1 = round(max(0.1, (midnight - sdt).total_seconds() / 60.0), 1)
        dur2 = round(max(0.1, (edt - midnight).total_seconds() / 60.0), 1)

        leg1 = dict(item)
        leg1["start_time"] = st
        leg1["end_time"] = sdt.strftime("%Y-%m-%d 23:59:59")
        leg1["duration"] = dur1
        leg1["date"] = sdt.date().isoformat()

        leg2 = dict(item)
        leg2["start_time"] = edt.strftime("%Y-%m-%d 00:00:00")
        leg2["end_time"] = et
        leg2["duration"] = dur2
        leg2["date"] = edt.date().isoformat()

        res1 = _process_and_store_session(dev, leg1)
        res2 = _process_and_store_session(dev, leg2)
        return res2 if res2 is not None else res1

    # If date was not explicitly passed, prefer edt date so current telemetry active today lands on today
    date_str = str(item.get("date") or item.get("session_date") or edt.date().isoformat()).strip()
    late = 1 if (sdt.hour >= 23 or sdt.hour < 5) else 0

    # Phase 6 & Phase 5: Deduplication, idempotency, and overlapping interval protection
    session_id_to_update = None
    already_merged = False

    if pkg and st:
        dup = db.execute(
            "SELECT id, duration, start_time, end_time FROM sessions_log WHERE device_id=? AND package_name=? AND start_time=?",
            (dev["id"], pkg, st)
        ).fetchone()
    elif st:
        dup = db.execute(
            "SELECT id, duration, start_time, end_time FROM sessions_log WHERE device_id=? AND app_name=? AND start_time=?",
            (dev["id"], app_name, st)
        ).fetchone()
    else:
        dup = None

    if dup:
        if dur > float(dup["duration"] or 0):
            session_id_to_update = dup["id"]
        else:
            return None
    else:
        # Check if the incoming interval is completely contained within an existing recorded session
        if (pkg or app_name) and st and et:
            if pkg:
                contained = db.execute(
                    "SELECT id FROM sessions_log WHERE device_id=? AND package_name=? AND start_time<=? AND end_time>=?",
                    (dev["id"], pkg, st, et)
                ).fetchone()
            else:
                contained = db.execute(
                    "SELECT id FROM sessions_log WHERE device_id=? AND app_name=? AND start_time<=? AND end_time>=?",
                    (dev["id"], app_name, st, et)
                ).fetchone()
            if contained:
                return None

            # Check if this incoming interval overlaps with existing intervals for the same device & package/app
            if pkg:
                overlaps = db.execute(
                    "SELECT id, start_time, end_time, duration FROM sessions_log WHERE device_id=? AND package_name=? AND start_time<? AND end_time>?",
                    (dev["id"], pkg, et, st)
                ).fetchall()
            else:
                overlaps = db.execute(
                    "SELECT id, start_time, end_time, duration FROM sessions_log WHERE device_id=? AND app_name=? AND start_time<? AND end_time>?",
                    (dev["id"], app_name, et, st)
                ).fetchall()

            if overlaps:
                all_starts = [st] + [r["start_time"] for r in overlaps if r["start_time"]]
                all_ends = [et] + [r["end_time"] for r in overlaps if r["end_time"]]
                merged_st = min(all_starts)
                merged_et = max(all_ends)
                try:
                    mst_dt = datetime.strptime(merged_st, "%Y-%m-%d %H:%M:%S")
                    met_dt = datetime.strptime(merged_et, "%Y-%m-%d %H:%M:%S")
                    merged_dur = round(max(dur, (met_dt - mst_dt).total_seconds() / 60.0), 1)
                except Exception:
                    merged_dur = max([dur] + [float(r["duration"] or 0) for r in overlaps])

                primary_id = overlaps[0]["id"]
                db.execute("UPDATE sessions_log SET start_time=?, end_time=?, duration=? WHERE id=?",
                           (merged_st, merged_et, merged_dur, primary_id))

                # Delete any other overlapping records that are merged into primary_id
                for other in overlaps[1:]:
                    db.execute("DELETE FROM sessions_log WHERE id=?", (other["id"],))

                # Also delete any fragments completely contained within the merged interval
                if pkg:
                    db.execute(
                        "DELETE FROM sessions_log WHERE device_id=? AND package_name=? AND id!=? AND start_time>=? AND end_time<=?",
                        (dev["id"], pkg, primary_id, merged_st, merged_et)
                    )
                else:
                    db.execute(
                        "DELETE FROM sessions_log WHERE device_id=? AND app_name=? AND id!=? AND start_time>=? AND end_time<=?",
                        (dev["id"], app_name, primary_id, merged_st, merged_et)
                    )

                dur = merged_dur
                st = merged_st
                et = merged_et
                already_merged = True

    # Phase 2 Batch 2C-1 (P0): Telemetry authorization — unassigned devices (child_id IS NULL)
    # may not upload telemetry, create sessions, or contaminate parent usage.
    child_id = dev.get("child_id")
    if not child_id:
        return None

    target_user_id = dev["user_id"]
    child = db.execute("SELECT * FROM children WHERE id=?", (child_id,)).fetchone()
    if child and child["user_id"]:
        target_user_id = child["user_id"]

    source_tag = item.get("source") or ("android" if pkg else "extension")
    dev_name_snap = dev.get("device_name") or ""

    if session_id_to_update:
        db.execute("UPDATE sessions_log SET duration=?, end_time=? WHERE id=?", (dur, et, session_id_to_update))
        if pkg:
            db.execute("DELETE FROM sessions_log WHERE device_id=? AND package_name=? AND id!=? AND start_time>=? AND end_time<=?",
                       (dev["id"], pkg, session_id_to_update, st, et))
        else:
            db.execute("DELETE FROM sessions_log WHERE device_id=? AND app_name=? AND id!=? AND start_time>=? AND end_time<=?",
                       (dev["id"], app_name, session_id_to_update, st, et))
    elif not already_merged:
        db.execute("""INSERT INTO sessions_log
                      (user_id,device_id,child_id,app_name,package_name,category,start_time,end_time,duration,session_date,is_late_night,source,device_name_snapshot)
                      VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                   (target_user_id, dev["id"], child_id, app_name, pkg, cat, st, et, dur,
                    date_str, late, source_tag, dev_name_snap))

    # Update app limit usage for child
    # We recalculate used_today from sessions_log for today rather than
    # blindly accumulating, so the counter resets correctly each new day.
    if child_id:
        today_str_limit = date_str or date.today().isoformat()
        db.execute("""
            UPDATE app_limits
            SET used_today = COALESCE((
                SELECT SUM(s.duration)
                FROM sessions_log s
                WHERE s.child_id = app_limits.child_id
                  AND s.session_date = ?
                  AND (lower(s.app_name) = lower(app_limits.app_name)
                       OR lower(s.app_name) LIKE '%' || lower(app_limits.app_name) || '%')
            ), 0)
            WHERE child_id = ?
              AND (lower(app_name) = lower(?) OR lower(?) LIKE '%' || lower(app_name) || '%')
        """, (today_str_limit, child_id, app_name, app_name))

        # Check if limit exceeded, and automatically create app block enforcement record
        matching_limit = db.execute(
            """SELECT * FROM app_limits WHERE child_id=? AND is_active=1
               AND (lower(app_name) = lower(?) OR lower(?) LIKE '%' || lower(app_name) || '%')
               ORDER BY id DESC""",
            (child_id, app_name, app_name)
        ).fetchone()
        if matching_limit and matching_limit["used_today"] >= matching_limit["daily_limit"]:
            now_str = now.strftime("%Y-%m-%d %H:%M:%S")
            # Check if there is an active approved temporary pass for this child + app (+ device)
            active_pass = db.execute(
                """SELECT id FROM app_blocks
                   WHERE child_id=? AND lower(app_name)=lower(?) AND status='approved_pass' AND unblock_at > ?
                     AND (device_id IS NULL OR device_id=?)""",
                (child_id, matching_limit["app_name"], now_str, dev["id"])
            ).fetchone()
            if not active_pass:
                existing_block = db.execute(
                    """SELECT id FROM app_blocks WHERE child_id=? AND lower(app_name)=lower(?) AND status='active'
                       AND (device_id IS NULL OR device_id=?)""",
                    (child_id, matching_limit["app_name"], dev["id"])
                ).fetchone()
                if not existing_block:
                    unblock_time = (now + timedelta(hours=24)).strftime("%Y-%m-%d %H:%M:%S")
                    db.execute(
                        """INSERT INTO app_blocks (child_id, device_id, app_name, package_name, blocked_at, unblock_at, block_reason, status)
                           VALUES (?, ?, ?, ?, ?, ?, 'Daily limit exceeded', 'active')""",
                        (child_id, dev["id"], matching_limit["app_name"], pkg, now.strftime("%Y-%m-%d %H:%M:%S"), unblock_time)
                    )

    db.commit()

    # Recalculate daily summary dynamically from real records
    recalculate_daily_summary(target_user_id, date_str)

    # If linked to a child, also recalculate parent's daily summary if different
    if child_id:
        child = db.execute("SELECT * FROM children WHERE id=?", (child_id,)).fetchone()
        if child:
            if child["parent_id"] != target_user_id:
                recalculate_daily_summary(child["parent_id"], date_str)
            parent = db.execute("SELECT * FROM users WHERE id=?", (child["parent_id"],)).fetchone()
            if parent:
                check_limit_sms(parent)

    return late


@app.post("/api/device/session")
@device_required
def api_device_session():
    # Phase 2 Batch 2C-1 (P0): Reject telemetry from unassigned devices
    if not g.device.get("child_id"):
        return jsonify({"ok": False, "error": "device_unassigned"}), 403
    item = request.get_json(silent=True) or {}
    late = _process_and_store_session(g.device, item)
    if late is not None:
        log_activity(g.device["user_id"], "session",
                     "%s tracked %.1f min on %s" % (g.device["device_name"], float(item.get("duration", 0)),
                                                    item.get("app_name", "app")),
                     "amber" if late else "teal", g.device["id"])
    return jsonify({"ok": True, "is_late_night": late if late is not None else 0, "duplicate": late is None}), 201


@app.post("/api/device/bulk")
@device_required
def api_device_bulk():
    # Phase 2 Batch 2C-1 (P0): Reject telemetry from unassigned devices
    if not g.device.get("child_id"):
        return jsonify({"ok": False, "error": "device_unassigned"}), 403
    body = request.get_json(silent=True) or {}
    items = body.get("sessions") or []
    if not isinstance(items, list):
        return jsonify({"error": "sessions must be a list"}), 400
    stored_count = 0
    for it in items:
        res = _process_and_store_session(g.device, it)
        if res is not None:
            stored_count += 1
    log_activity(g.device["user_id"], "session",
                 "%s synced %d sessions (%d new)" % (g.device["device_name"], len(items), stored_count), "teal", g.device["id"])
    return jsonify({"ok": True, "received": len(items), "stored": stored_count}), 201


@app.get("/api/device/limits")
@device_required
def api_device_limits():
    db = get_db()
    rows = []
    if g.device["child_id"]:
        rows = db.execute("""SELECT * FROM app_limits WHERE child_id=? AND is_active=1""",
                          (g.device["child_id"],)).fetchall()
    return jsonify({"device": g.device["device_name"], "limits": row_list(rows)})


# --------------------------------------------------------------------------
# ENFORCEMENT & HARD APP BLOCKING (Device Telemetry)
# --------------------------------------------------------------------------
@app.get("/api/device/enforcement")
@device_required
def api_device_enforcement():
    """Returns active app enforcement blocks for the requesting device and child."""
    dev = g.device
    db = get_db()
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    # Auto-expire past blocks and passes
    db.execute("UPDATE app_blocks SET status='expired' WHERE status IN ('active','approved_pass') AND unblock_at IS NOT NULL AND unblock_at <= ?", (now_str,))
    db.commit()

    child_id = dev["child_id"]
    if not child_id:
        return jsonify({
            "ok": True,
            "device_id": dev["id"],
            "child_id": None,
            "blocked_packages": [],
            "blocks": {},
            "active_schedules": [],
            "bedtime_active": False,
            "screen_off_active": False,
            "content_filter_active": False,
            "message": "Device not assigned to child"
        })

    # Retrieve active approved passes for this child and (this specific device OR all devices)
    active_passes = db.execute(
        """SELECT * FROM app_blocks
           WHERE child_id=? AND status='approved_pass' AND unblock_at > ?
             AND (device_id IS NULL OR device_id=?)""",
        (child_id, now_str, dev["id"])
    ).fetchall()
    passed_app_names = {p["app_name"].lower() for p in active_passes}

    # Retrieve active blocks targeting this child and (all devices OR this specific device)
    active_blocks = db.execute(
        """SELECT * FROM app_blocks
           WHERE child_id=? AND status='active' AND (device_id IS NULL OR device_id=?)""",
        (child_id, dev["id"])
    ).fetchall()

    blocked_pkgs = set()
    blocks_dict = {}
    for b in active_blocks:
        pkg = (b["package_name"] or "").strip()
        app_name = b["app_name"]
        if app_name.lower() in passed_app_names:
            continue
        if pkg:
            blocked_pkgs.add(pkg)
        
        # Calculate epoch timestamp in ms for offline comparisons
        unblock_ms = 0
        if b["unblock_at"]:
            try:
                udt = datetime.strptime(b["unblock_at"], "%Y-%m-%d %H:%M:%S")
                unblock_ms = int(udt.timestamp() * 1000)
            except Exception:
                unblock_ms = int((datetime.now() + timedelta(hours=24)).timestamp() * 1000)

        blocks_dict[app_name] = {
            "id": b["id"],
            "app_name": app_name,
            "package_name": pkg,
            "device_id": b["device_id"],
            "blocked": True,
            "reason": b["block_reason"] or "Parental Lock",
            "blocked_at": b["blocked_at"],
            "unblock_at": b["unblock_at"],
            "unblock_timestamp_ms": unblock_ms
        }

    # Evaluate Focus Schedules
    schedules = db.execute(
        """SELECT * FROM focus_schedules
           WHERE child_id=? AND is_active=1 AND (device_id IS NULL OR device_id=?)""",
        (child_id, dev["id"])
    ).fetchall()

    now_dt = datetime.now()
    cur_time_str = now_dt.strftime("%H:%M")
    py_weekday = str(now_dt.weekday()) # 0=Mon, ..., 6=Sun
    sun_weekday = str((now_dt.weekday() + 1) % 7) # 0=Sun, ..., 6=Sat

    # Phase 2 Batch 2C-2B: pre-compute previous calendar day for midnight-crossing day-of-week matching
    prev_py_weekday = str((now_dt.weekday() - 1) % 7)  # previous calendar day
    prev_sun_weekday = str((now_dt.weekday()) % 7)     # previous day in sun-based numbering

    active_scheds = []
    for s in schedules:
        days = [x.strip() for x in (s["days_of_week"] or "").split(",") if x.strip()]
        st = s["start_time"]
        et = s["end_time"]
        is_overnight = st > et
        in_post_midnight_window = is_overnight and cur_time_str <= et

        # Normal (same-day) schedule: match today's weekday
        today_matches = py_weekday in days or sun_weekday in days or not days
        # Overnight schedule in post-midnight window: also check previous calendar day
        prev_day_matches = in_post_midnight_window and (
            prev_py_weekday in days or prev_sun_weekday in days or not days
        )
        day_match = today_matches or prev_day_matches

        if day_match:
            is_active = False
            unblock_time_str = ""
            if not is_overnight:
                # Normal schedule: start <= cur <= end (same day)
                if st <= cur_time_str <= et:
                    is_active = True
                    unblock_time_str = now_dt.strftime("%Y-%m-%d") + f" {et}:00"
            else:
                # Overnight curfew e.g. 22:00 -> 06:00
                # Pre-midnight leg: cur >= start and today is a scheduled day
                if cur_time_str >= st and today_matches:
                    is_active = True
                    unblock_time_str = (now_dt + timedelta(days=1)).strftime("%Y-%m-%d") + f" {et}:00"
                # Post-midnight leg: cur <= end and previous day was a scheduled day
                elif in_post_midnight_window and (today_matches or prev_day_matches):
                    is_active = True
                    unblock_time_str = now_dt.strftime("%Y-%m-%d") + f" {et}:00"

            if is_active:
                active_scheds.append(dict(s))
                restr_cats = [c.strip().lower() for c in (s["restricted_categories"] or "").split(",") if c.strip()]
                allowed_apps = [a.strip().lower() for a in (s["allowed_apps"] or "").split(",") if a.strip()]

                unblock_ms = 0
                if unblock_time_str:
                    try:
                        udt = datetime.strptime(unblock_time_str, "%Y-%m-%d %H:%M:%S")
                        unblock_ms = int(udt.timestamp() * 1000)
                    except Exception:
                        unblock_ms = int((now_dt + timedelta(hours=2)).timestamp() * 1000)

                for app_item in APP_CATALOG:
                    app_n, cat_n, _ = app_item
                    if app_n.lower() in passed_app_names:
                        continue
                    if (cat_n.lower() in restr_cats or not restr_cats) and app_n.lower() not in allowed_apps:
                        pkg_n = KNOWN_PACKAGES.get(app_n.lower(), "")
                        if pkg_n:
                            blocked_pkgs.add(pkg_n)
                        if app_n not in blocks_dict:
                            blocks_dict[app_n] = {
                                "id": -s["id"],
                                "app_name": app_n,
                                "package_name": pkg_n,
                                "device_id": s["device_id"],
                                "blocked": True,
                                "reason": f"Focus Mode: {s['name']}",
                                "blocked_at": now_str,
                                "unblock_at": unblock_time_str,
                                "unblock_timestamp_ms": unblock_ms
                            }

    # Add active temporary passes so clients know they are explicitly unblocked until expiry
    for p in active_passes:
        p_name = p["app_name"]
        pass_ms = 0
        if p["unblock_at"]:
            try:
                udt = datetime.strptime(p["unblock_at"], "%Y-%m-%d %H:%M:%S")
                pass_ms = int(udt.timestamp() * 1000)
            except Exception:
                pass
        blocks_dict[p_name] = {
            "id": p["id"],
            "app_name": p_name,
            "package_name": p["package_name"],
            "device_id": p["device_id"],
            "blocked": False,
            "reason": "Temporary Pass Approved by Parent",
            "unblock_at": p["unblock_at"],
            "unblock_timestamp_ms": pass_ms,
            "temp_unblock_until_ms": pass_ms
        }
        p_pkg = (p["package_name"] or "").strip()
        if p_pkg in blocked_pkgs:
            blocked_pkgs.discard(p_pkg)

    # Phase 2 Batch 2D-2: Instant Focus Mode enforcement
    # Reads child_focus_mode table; auto-expires on the fly if ends_at has passed.
    focus_mode_active = False
    focus_mode_info = {}
    fm_row = db.execute("SELECT * FROM child_focus_mode WHERE child_id=? AND enabled=1", (child_id,)).fetchone()
    if fm_row:
        if fm_row["ends_at"] and fm_row["ends_at"] <= now_str:
            # Session expired — disable it silently
            db.execute("UPDATE child_focus_mode SET enabled=0 WHERE child_id=?", (child_id,))
            db.commit()
        else:
            focus_mode_active = True
            fm_targets_raw = [t.strip().lower() for t in (fm_row["selected_targets"] or "").split(",") if t.strip()]
            fm_ends_at = fm_row["ends_at"]

            try:
                fm_ends_ms = int(datetime.strptime(fm_ends_at, "%Y-%m-%d %H:%M:%S").timestamp() * 1000)
            except Exception:
                fm_ends_ms = 0

            focus_mode_info = {
                "enabled": True,
                "ends_at": fm_ends_at,
                "ends_at_ms": fm_ends_ms,
                "selected_targets": fm_targets_raw,
                "targets": [KNOWN_PACKAGES.get(t.lower(), t) for t in fm_targets_raw] if fm_targets_raw else list(blocked_pkgs),
                "duration_minutes": fm_row["duration_minutes"],
            }

            for app_item in APP_CATALOG:
                app_n, cat_n, _ = app_item
                # If targets list is empty → block ALL catalog apps; otherwise only listed targets
                if fm_targets_raw and app_n.lower() not in fm_targets_raw:
                    continue
                if app_n.lower() in passed_app_names:
                    continue
                pkg_n = KNOWN_PACKAGES.get(app_n.lower(), "")
                if pkg_n:
                    blocked_pkgs.add(pkg_n)
                if app_n not in blocks_dict:
                    blocks_dict[app_n] = {
                        "id": -100000 - (fm_row["child_id"] or 0),
                        "app_name": app_n,
                        "package_name": pkg_n,
                        "device_id": None,
                        "blocked": True,
                        "reason": "Instant Focus Mode — active until %s" % (fm_ends_at[11:16] if fm_ends_at else "?"),
                        "blocked_at": fm_row["started_at"],
                        "unblock_at": fm_ends_at,
                        "unblock_timestamp_ms": fm_ends_ms,
                    }

            # Block any site/app targets that aren't in the catalog (e.g., custom hostnames)
            for tgt in fm_targets_raw:
                if tgt not in (a[0].lower() for a in APP_CATALOG):
                    # Treat as a blocked domain string — surface in blocks_dict for Chrome extension
                    key = tgt
                    if key not in blocks_dict:
                        blocks_dict[key] = {
                            "id": -200000,
                            "app_name": tgt,
                            "package_name": "",
                            "device_id": None,
                            "blocked": True,
                            "reason": "Instant Focus Mode",
                            "blocked_at": fm_row["started_at"],
                            "unblock_at": fm_ends_at,
                            "unblock_timestamp_ms": fm_ends_ms,
                        }

    # Phase 2 Batch 2C-1 (P0): Resolve persistent child-level parental policy
    child = db.execute("SELECT * FROM children WHERE id=?", (child_id,)).fetchone()
    child_bedtime = bool(child["bedtime_lock"]) if child and "bedtime_lock" in child.keys() else False
    child_screen_off = bool(child["screen_off"]) if child and "screen_off" in child.keys() else False
    child_content_filter = bool(child["content_filter"]) if child and "content_filter" in child.keys() else False

    # Calculate bedtime_active: active if bedtime_lock enabled or an active focus curfew/bedtime schedule
    bedtime_active = child_bedtime
    if not bedtime_active:
        for s in active_scheds:
            s_name = (s.get("name") or "").lower()
            if "bedtime" in s_name or "curfew" in s_name or "night" in s_name:
                bedtime_active = True
                break

    screen_off_active = child_screen_off
    content_filter_active = child_content_filter

    hard_blocks_list = [
        {
            "id": b["id"],
            "target": b["app_name"],
            "app_name": b["app_name"],
            "package_name": b["package_name"] or "",
            "type": "app" if b["package_name"] else "site",
            "blocked": True,
            "reason": b["block_reason"] or "Hard Block",
            "unblock_at": b["unblock_at"]
        }
        for b in active_blocks
    ]

    return jsonify({
        "ok": True,
        "device_id": dev["id"],
        "child_id": child_id,
        "blocked_packages": list(blocked_pkgs),
        "blocks": blocks_dict,
        "active_schedules": active_scheds,
        "bedtime_active": bool(bedtime_active),
        "screen_off_active": bool(screen_off_active),
        "content_filter_active": bool(content_filter_active),
        "focus_mode_active": bool(focus_mode_active),
        "focus_mode": focus_mode_info if focus_mode_active else {
            "enabled": False,
            "ends_at": None,
            "ends_at_ms": 0,
            "selected_targets": [],
            "targets": [],
            "duration_minutes": 60
        },
        "hard_blocks": hard_blocks_list
    })


# --------------------------------------------------------------------------
# DEVICE PAIRING FLOW (6-digit numeric pairing code)
# --------------------------------------------------------------------------
@app.post("/api/pairing/generate")
@login_required("parent", "admin")
def api_pairing_generate():
    """Generates a 6-digit numeric pairing code valid for 15 minutes."""
    d = request.get_json(silent=True) or {}
    child_id = d.get("child_id")
    if not child_id:
        return jsonify({"error": "child_id is required"}), 400

    db = get_db()
    child = db.execute("SELECT * FROM children WHERE id=? AND parent_id=?", (child_id, g.user["id"])).fetchone()
    if not child and g.user["role"] != "admin":
        return jsonify({"error": "Child not found or unauthorized"}), 404

    dev_name = (d.get("device_name") or ("%s's Phone" % child["name"])).strip()
    dev_type = d.get("device_type", "phone").strip().lower()

    # Phase 2 Batch 2B (Decision 4): Generate distinct 6-digit code using CSPRNG secrets module
    code = "%06d" % (secrets.randbelow(900000) + 100000)
    for _ in range(10):
        if not db.execute("SELECT id FROM pairing_codes WHERE code=? AND used=0", (code,)).fetchone():
            break
        code = "%06d" % (secrets.randbelow(900000) + 100000)

    expires_at = (datetime.now() + timedelta(minutes=15)).strftime("%Y-%m-%d %H:%M:%S")
    db.execute(
        """INSERT INTO pairing_codes (code, parent_id, child_id, device_name, device_type, used, expires_at)
           VALUES (?, ?, ?, ?, ?, 0, ?)""",
        (code, g.user["id"], child_id, dev_name, dev_type, expires_at)
    )
    db.commit()

    return jsonify({
        "ok": True,
        "code": code,
        "child_id": child_id,
        "child_name": child["name"],
        "device_name": dev_name,
        "expires_in": 900,
        "expires_at": expires_at
    }), 201


def _record_failed_pairing_attempt(db, client_ip, code_str, now_str):
    code_hash = hashlib.sha256(code_str.encode("utf-8")).hexdigest()[:16]
    db.execute(
        """INSERT INTO failed_pairing_attempts (client_ip, attempted_code_hash, attempted_at)
           VALUES (?, ?, ?)""",
        (client_ip, code_hash, now_str)
    )
    # Cleanup attempts older than 24 hours
    cutoff_24h = (datetime.now() - timedelta(hours=24)).strftime("%Y-%m-%d %H:%M:%S")
    db.execute("DELETE FROM failed_pairing_attempts WHERE attempted_at < ?", (cutoff_24h,))
    db.commit()


@app.post("/api/pairing/confirm")
def api_pairing_confirm():
    """Confirms pairing code sent from an Android phone or laptop client."""
    d = request.get_json(silent=True) or {}
    code = str(d.get("code") or "").strip()
    client_ip = request.remote_addr or "127.0.0.1"

    if not code:
        return jsonify({"error": "Pairing code is required"}), 400

    db = get_db()
    now_dt = datetime.now()
    now_str = now_dt.strftime("%Y-%m-%d %H:%M:%S")
    window_cutoff = (now_dt - timedelta(minutes=15)).strftime("%Y-%m-%d %H:%M:%S")

    # Phase 2 Batch 2B (Decision 3): Persistent SQLite brute-force protection
    # Max 5 failed attempts within 15 minutes per client IP
    fail_count = db.execute(
        """SELECT COUNT(*) AS c FROM failed_pairing_attempts
           WHERE client_ip=? AND attempted_at>=?""",
        (client_ip, window_cutoff)
    ).fetchone()["c"]

    if fail_count >= 5:
        return jsonify({
            "error": "Too many failed pairing attempts. Please wait 15 minutes before trying again."
        }), 429

    # Phase 2 Batch 2B (Decision 5): Atomic transaction & conditional check
    db.execute("BEGIN IMMEDIATE")
    try:
        row = db.execute("SELECT * FROM pairing_codes WHERE code=? AND used=0", (code,)).fetchone()

        if not row:
            db.rollback()
            _record_failed_pairing_attempt(db, client_ip, code, now_str)
            return jsonify({"error": "Invalid or already used pairing code"}), 400

        if row["expires_at"] < now_str:
            db.rollback()
            _record_failed_pairing_attempt(db, client_ip, code, now_str)
            return jsonify({"error": "Pairing code has expired. Please generate a new one."}), 400

        child = db.execute("SELECT * FROM children WHERE id=?", (row["child_id"],)).fetchone()
        if not child:
            db.rollback()
            return jsonify({"error": "Associated child not found"}), 404

        dev_name = (d.get("device_name") or row["device_name"]).strip()
        clean_prefix = "".join(c for c in dev_name.upper() if c.isalnum())[:8] or "DEV"
        token = "SS-%s-%s" % (clean_prefix, secrets.token_hex(4).upper())

        target_user_id = child["user_id"] or row["parent_id"]
        os_version = d.get("os_version") or "Android"
        device_uuid = (d.get("device_uuid") or "").strip()
        if not device_uuid:
            device_uuid = "DEV-UUID-" + secrets.token_hex(6).upper()

        existing_device = None
        if device_uuid:
            existing_device = db.execute("SELECT * FROM devices WHERE device_uuid=?", (device_uuid,)).fetchone()

        if existing_device:
            # Resolve parent of existing device
            existing_parent_id = None
            if existing_device["child_id"]:
                dev_child = db.execute("SELECT parent_id FROM children WHERE id=?", (existing_device["child_id"],)).fetchone()
                if dev_child:
                    existing_parent_id = dev_child["parent_id"]
            if existing_parent_id is None:
                dev_user = db.execute("SELECT id, role FROM users WHERE id=?", (existing_device["user_id"],)).fetchone()
                if dev_user:
                    if dev_user["role"] == "parent":
                        existing_parent_id = dev_user["id"]
                    else:
                        dev_c = db.execute("SELECT parent_id FROM children WHERE user_id=?", (dev_user["id"],)).fetchone()
                        if dev_c:
                            existing_parent_id = dev_c["parent_id"]

            # Phase 2 Batch 2B (Decision 1): Cross-parent re-pairing check
            if existing_parent_id is not None and existing_parent_id != row["parent_id"]:
                db.rollback()
                _record_failed_pairing_attempt(db, client_ip, code, now_str)
                return jsonify({
                    "error": "Device is already registered to another ScreenSense account. It must be unpaired from the previous parent account first."
                }), 403

            # Phase 2 Batch 2B (Decision 6): Sibling-child reassignment check
            if existing_device["child_id"] is not None and existing_device["child_id"] != row["child_id"]:
                db.rollback()
                _record_failed_pairing_attempt(db, client_ip, code, now_str)
                return jsonify({
                    "error": "Device is already registered to another child profile in this account. Please unpair it from that profile first."
                }), 403

        # Phase 2 Batch 2B (Decision 5): Atomic claim
        claim_cur = db.execute(
            "UPDATE pairing_codes SET used=1 WHERE id=? AND used=0",
            (row["id"],)
        )
        if claim_cur.rowcount != 1:
            db.rollback()
            return jsonify({"error": "Invalid or already used pairing code"}), 400

        # Create or update device
        if existing_device:
            dev_id = existing_device["id"]
            db.execute(
                """UPDATE devices SET user_id=?, child_id=?, device_name=?, device_type=?,
                   device_token=?, os_version=?, is_online=1, battery=?, last_seen=?
                   WHERE id=?""",
                (target_user_id, child["id"], dev_name, row["device_type"], token, os_version,
                 int(d.get("battery", 100)), now_str, dev_id)
            )
        else:
            cur = db.execute(
                """INSERT INTO devices (user_id, child_id, device_name, device_type, device_token, device_uuid, os_version, is_online, battery, last_seen)
                   VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?)""",
                (target_user_id, child["id"], dev_name, row["device_type"], token, device_uuid, os_version,
                 int(d.get("battery", 100)), now_str)
            )
            dev_id = cur.lastrowid

        # If child had no primary device, link this one
        if not child["device_id"]:
            db.execute("UPDATE children SET device_id=?, device=? WHERE id=?", (dev_id, dev_name, child["id"]))

        # Phase 2 Batch 2B (Decision 3): Clear failed attempts for this client_ip upon successful pairing
        db.execute("DELETE FROM failed_pairing_attempts WHERE client_ip=?", (client_ip,))
        db.commit()

        log_activity(row["parent_id"], "device", "Device '%s' paired to child %s via code" % (dev_name, child["name"]), "green")
        notify(row["parent_id"], "Device Paired", "Device '%s' successfully paired to %s." % (dev_name, child["name"]), "device", "📱")

        return jsonify({
            "ok": True,
            "device_id": dev_id,
            "device_token": token,
            "device_name": dev_name,
            "child_id": child["id"],
            "child_name": child["name"],
            "message": "Device successfully paired to %s!" % child["name"]
        }), 200

    except Exception as e:
        db.rollback()
        raise e


@app.get("/api/pairing/status/<code>")
@login_required("parent", "admin")
def api_pairing_status(code):
    """Checks whether a pairing code has been completed."""
    db = get_db()
    row = db.execute("SELECT * FROM pairing_codes WHERE code=? AND parent_id=?", (str(code).strip(), g.user["id"])).fetchone()
    if not row:
        return jsonify({"error": "Code not found"}), 404

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    is_expired = row["expires_at"] < now_str and not row["used"]

    device_info = None
    if row["used"]:
        dev = db.execute("SELECT * FROM devices WHERE child_id=? ORDER BY id DESC LIMIT 1", (row["child_id"],)).fetchone()
        if dev:
            device_info = {
                "id": dev["id"],
                "device_name": dev["device_name"],
                "device_token": dev["device_token"],
                "device_type": dev["device_type"],
                "is_online": bool(dev["is_online"])
            }

    return jsonify({
        "ok": True,
        "code": row["code"],
        "used": bool(row["used"]),
        "expired": is_expired,
        "device": device_info
    })


KNOWN_PACKAGES = {
    "youtube": "com.google.android.youtube",
    "instagram": "com.instagram.android",
    "whatsapp": "com.whatsapp",
    "chrome": "com.android.chrome",
    "netflix": "com.netflix.mediaclient",
    "spotify": "com.spotify.music",
    "free fire": "com.dts.freefireth",
    "snapchat": "com.snapchat.android",
    "google classroom": "com.google.android.apps.classroom",
    "tiktok": "com.zhiliaoapp.musically",
    "roblox": "com.roblox.client",
    "discord": "com.discord",
    "facebook": "com.facebook.katana",
    "twitter": "com.twitter.android",
    "x": "com.twitter.android",
    "telegram": "org.telegram.messenger",
    "bgmi": "com.pubg.imobile",
    "clash of clans": "com.supercell.clashofclans",
    "subway surfers": "com.kiloo.subwaysurf",
    "prime video": "com.amazon.avod.thirdpartyclient",
    "disney+": "com.disney.disneyplus",
    "hotstar": "in.startv.hotstar",
}


# --------------------------------------------------------------------------
# BATCH 2D-2: INSTANT FOCUS MODE (child-level, time-bounded, target-specific)
# --------------------------------------------------------------------------

@app.get("/api/parental/child/<int:cid>/focus")
@app.get("/api/parental/child/<int:cid>/focus-mode")
@login_required("parent", "admin")
def api_focus_get(cid):
    """Returns the current instant Focus Mode state for a child."""
    db = get_db()
    child = db.execute("SELECT * FROM children WHERE id=? AND (parent_id=? OR ?='admin')",
                       (cid, g.user["id"], g.user["role"])).fetchone()
    if not child:
        return jsonify({"error": "Child not found or unauthorized"}), 404

    fm = db.execute("SELECT * FROM child_focus_mode WHERE child_id=?", (cid,)).fetchone()
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    if fm:
        enabled = bool(fm["enabled"])
        # Auto-expire if ends_at is in the past
        if enabled and fm["ends_at"] and fm["ends_at"] <= now_str:
            db.execute("UPDATE child_focus_mode SET enabled=0 WHERE child_id=?", (cid,))
            db.commit()
            enabled = False
        return jsonify({
            "ok": True,
            "child_id": cid,
            "enabled": enabled,
            "started_at": fm["started_at"],
            "ends_at": fm["ends_at"],
            "selected_targets": [t.strip() for t in (fm["selected_targets"] or "").split(",") if t.strip()],
            "duration_minutes": fm["duration_minutes"],
            "updated_at": fm["updated_at"],
        })

    return jsonify({
        "ok": True,
        "child_id": cid,
        "enabled": False,
        "started_at": None,
        "ends_at": None,
        "selected_targets": [],
        "duration_minutes": 60,
        "updated_at": None,
    })


@app.post("/api/parental/child/<int:cid>/focus")
@app.post("/api/parental/child/<int:cid>/focus-mode")
@login_required("parent", "admin")
def api_focus_start(cid):
    """Starts or updates instant Focus Mode for a child."""
    db = get_db()
    child = db.execute("SELECT * FROM children WHERE id=? AND (parent_id=? OR ?='admin')",
                       (cid, g.user["id"], g.user["role"])).fetchone()
    if not child:
        return jsonify({"error": "Child not found or unauthorized"}), 404

    d = request.get_json(silent=True) or {}
    duration_minutes = int(d.get("duration_minutes", 60))
    targets = d.get("targets", [])  # list of app names / site names
    if isinstance(targets, list):
        targets_str = ",".join(t.strip() for t in targets if t.strip())
    else:
        targets_str = str(targets).strip()

    now = datetime.now()
    now_str = now.strftime("%Y-%m-%d %H:%M:%S")
    ends_at = (now + timedelta(minutes=duration_minutes)).strftime("%Y-%m-%d %H:%M:%S")

    existing = db.execute("SELECT id FROM child_focus_mode WHERE child_id=?", (cid,)).fetchone()
    if existing:
        db.execute("""
            UPDATE child_focus_mode
            SET enabled=1, started_at=?, ends_at=?, selected_targets=?,
                duration_minutes=?, updated_at=?
            WHERE child_id=?
        """, (now_str, ends_at, targets_str, duration_minutes, now_str, cid))
    else:
        db.execute("""
            INSERT INTO child_focus_mode
                (child_id, enabled, started_at, ends_at, selected_targets, duration_minutes, updated_at)
            VALUES (?, 1, ?, ?, ?, ?, ?)
        """, (cid, now_str, ends_at, targets_str, duration_minutes, now_str))

    db.commit()
    log_activity(g.user["id"], "parental",
                 "Started Focus Mode for %s (%d min, targets: %s)" % (child["name"], duration_minutes, targets_str or "all"),
                 "purple")
    notify(g.user["id"], "Focus Mode Started",
           "Focus Mode active for %s until %s." % (child["name"], ends_at[11:16]), "parental", "🎯")

    return jsonify({
        "ok": True,
        "child_id": cid,
        "enabled": True,
        "started_at": now_str,
        "ends_at": ends_at,
        "duration_minutes": duration_minutes,
        "selected_targets": [t.strip() for t in targets_str.split(",") if t.strip()],
        "message": "Focus Mode started for %s until %s" % (child["name"], ends_at[11:16])
    }), 201


@app.delete("/api/parental/child/<int:cid>/focus")
@app.delete("/api/parental/child/<int:cid>/focus-mode")
@app.post("/api/parental/child/<int:cid>/focus/stop")
@app.post("/api/parental/child/<int:cid>/focus-mode/stop")
@login_required("parent", "admin")
def api_focus_stop(cid):
    """Stops instant Focus Mode for a child immediately."""
    db = get_db()
    child = db.execute("SELECT * FROM children WHERE id=? AND (parent_id=? OR ?='admin')",
                       (cid, g.user["id"], g.user["role"])).fetchone()
    if not child:
        return jsonify({"error": "Child not found or unauthorized"}), 404

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    db.execute("""
        UPDATE child_focus_mode SET enabled=0, updated_at=? WHERE child_id=?
    """, (now_str, cid))
    db.commit()
    log_activity(g.user["id"], "parental",
                 "Stopped Focus Mode for %s" % child["name"], "green")

    return jsonify({"ok": True, "message": "Focus Mode stopped for %s" % child["name"]})


# --------------------------------------------------------------------------
# HARD APP BLOCKING & PARENTAL ENFORCEMENT
# --------------------------------------------------------------------------
@app.post("/api/parental/block")
@login_required("parent", "admin")
def api_parental_block():
    """Instantly blocks an app on all child devices or a specific device."""
    d = request.get_json(silent=True) or {}
    child_id = d.get("child_id")
    app_name = (d.get("app_name") or "").strip()
    if not child_id or not app_name:
        return jsonify({"error": "child_id and app_name are required"}), 400

    db = get_db()
    child = db.execute("SELECT * FROM children WHERE id=? AND parent_id=?", (child_id, g.user["id"])).fetchone()
    if not child and g.user["role"] != "admin":
        return jsonify({"error": "Child not found or unauthorized"}), 404

    # Resolve package name if omitted
    pkg = (d.get("package_name") or "").strip()
    if not pkg:
        pkg = KNOWN_PACKAGES.get(app_name.lower(), "")
    if not pkg:
        past_session = db.execute(
            "SELECT package_name FROM sessions_log WHERE child_id=? AND lower(app_name)=lower(?) AND package_name != '' ORDER BY id DESC LIMIT 1",
            (child_id, app_name)
        ).fetchone()
        if past_session and past_session["package_name"]:
            pkg = past_session["package_name"]

    reason = d.get("reason") or "Parental Lock"
    
    # Calculate expiry time (supports minutes, hours, or explicit timestamp)
    now = datetime.now()
    unblock_at_param = d.get("unblock_at")
    minutes_param = d.get("minutes")
    if unblock_at_param:
        unblock_time = str(unblock_at_param).strip()
    elif minutes_param is not None:
        unblock_time = (now + timedelta(minutes=float(minutes_param))).strftime("%Y-%m-%d %H:%M:%S")
    else:
        hours = float(d.get("hours", 24))
        unblock_time = (now + timedelta(hours=hours)).strftime("%Y-%m-%d %H:%M:%S")

    # Scoped device target
    dev_id = d.get("device_id")
    if dev_id in ("", "null", "all", None):
        dev_id = None
    else:
        try:
            dev_id = int(dev_id)
        except Exception:
            dev_id = None

    # Supersede existing active blocks for this app/child (scoped by device)
    if dev_id is not None:
        db.execute(
            "UPDATE app_blocks SET status='superseded' WHERE child_id=? AND (device_id IS NULL OR device_id=?) AND lower(app_name)=lower(?) AND status IN ('active', 'approved_pass')",
            (child_id, dev_id, app_name)
        )
    else:
        db.execute(
            "UPDATE app_blocks SET status='superseded' WHERE child_id=? AND lower(app_name)=lower(?) AND status IN ('active', 'approved_pass')",
            (child_id, app_name)
        )

    cur = db.execute(
        """INSERT INTO app_blocks (child_id, device_id, app_name, package_name, blocked_at, unblock_at, block_reason, status)
           VALUES (?, ?, ?, ?, ?, ?, ?, 'active')""",
        (child_id, dev_id, app_name, pkg, now.strftime("%Y-%m-%d %H:%M:%S"), unblock_time, reason)
    )
    block_id = cur.lastrowid
    db.commit()

    device_label = "all devices"
    if dev_id:
        dev_row = db.execute("SELECT device_name FROM devices WHERE id=?", (dev_id,)).fetchone()
        if dev_row:
            device_label = dev_row["device_name"]

    log_activity(g.user["id"], "parental", "Blocked %s for %s on %s (%s)" % (app_name, child["name"], device_label, reason), "red")
    notify(g.user["id"], "App Blocked", "%s has been blocked on %s's %s." % (app_name, child["name"], device_label), "parental", "🚫")

    return jsonify({
        "ok": True,
        "block_id": block_id,
        "app_name": app_name,
        "package_name": pkg,
        "device_id": dev_id,
        "unblock_at": unblock_time,
        "message": "%s is now blocked for %s on %s!" % (app_name, child["name"], device_label)
    }), 201


@app.post("/api/parental/unblock")
@app.delete("/api/parental/unblock")
@app.delete("/api/parental/unblock/<int:block_id>")
@app.delete("/api/parental/block")
@app.delete("/api/parental/block/<int:block_id>")
@login_required("parent", "admin")
def api_parental_unblock(block_id=None):
    """Unblocks an app immediately."""
    d = request.get_json(silent=True) or {}
    if not block_id:
        block_id = d.get("block_id")
    child_id = d.get("child_id")
    app_name = (d.get("app_name") or "").strip()
    dev_id = d.get("device_id")

    db = get_db()
    if block_id:
        b = db.execute("SELECT b.*, c.parent_id FROM app_blocks b JOIN children c ON b.child_id=c.id WHERE b.id=?", (block_id,)).fetchone()
        if not b or (b["parent_id"] != g.user["id"] and g.user["role"] != "admin"):
            return jsonify({"error": "Block not found or unauthorized"}), 404
        db.execute("UPDATE app_blocks SET status='parent_unblocked' WHERE id=?", (block_id,))
        app_name = b["app_name"]
    elif child_id and app_name:
        child = db.execute("SELECT * FROM children WHERE id=? AND parent_id=?", (child_id, g.user["id"])).fetchone()
        if not child and g.user["role"] != "admin":
            return jsonify({"error": "Child not found or unauthorized"}), 404
        if dev_id:
            db.execute(
                "UPDATE app_blocks SET status='parent_unblocked' WHERE child_id=? AND (device_id IS NULL OR device_id=?) AND lower(app_name)=lower(?) AND status IN ('active', 'approved_pass')",
                (child_id, dev_id, app_name)
            )
        else:
            db.execute(
                "UPDATE app_blocks SET status='parent_unblocked' WHERE child_id=? AND lower(app_name)=lower(?) AND status IN ('active', 'approved_pass')",
                (child_id, app_name)
            )
    else:
        return jsonify({"error": "block_id or (child_id and app_name) required"}), 400

    db.commit()
    log_activity(g.user["id"], "parental", "Unblocked %s" % app_name, "green")
    return jsonify({"ok": True, "message": "%s has been unblocked" % app_name})


@app.get("/api/parental/child/<int:cid>/blocks")
@login_required("parent", "admin")
def api_parental_child_blocks(cid):
    """Lists current blocks for a specific child including device names."""
    db = get_db()
    child = db.execute("SELECT * FROM children WHERE id=? AND parent_id=?", (cid, g.user["id"])).fetchone()
    if not child and g.user["role"] != "admin":
        return jsonify({"error": "Child not found or unauthorized"}), 404

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    db.execute("UPDATE app_blocks SET status='expired' WHERE status='active' AND unblock_at IS NOT NULL AND unblock_at <= ?", (now_str,))
    db.commit()

    blocks = row_list(db.execute("""
        SELECT b.*, COALESCE(d.device_name, 'All Devices') AS target_device_name
        FROM app_blocks b
        LEFT JOIN devices d ON b.device_id = d.id
        WHERE b.child_id=?
        ORDER BY b.id DESC LIMIT 50
    """, (cid,)).fetchall())
    return jsonify({"ok": True, "blocks": blocks})


# --------------------------------------------------------------------------
# SCHEDULED FOCUS MODES & BEDTIME CURFEW
# --------------------------------------------------------------------------
@app.get("/api/parental/child/<int:cid>/schedules")
@login_required("parent", "admin")
def api_parental_child_schedules(cid):
    """Lists recurring focus and bedtime schedules for a child."""
    db = get_db()
    child = db.execute("SELECT * FROM children WHERE id=? AND parent_id=?", (cid, g.user["id"])).fetchone()
    if not child and g.user["role"] != "admin":
        return jsonify({"error": "Child not found or unauthorized"}), 404

    schedules = row_list(db.execute("""
        SELECT s.*, COALESCE(d.device_name, 'All Devices') AS target_device_name
        FROM focus_schedules s
        LEFT JOIN devices d ON s.device_id = d.id
        WHERE s.child_id=?
        ORDER BY s.id DESC
    """, (cid,)).fetchall())
    return jsonify({"ok": True, "schedules": schedules})


@app.post("/api/parental/schedule/save")
@login_required("parent", "admin")
def api_parental_schedule_save():
    """Creates or updates a scheduled focus mode or bedtime curfew."""
    d = request.get_json(silent=True) or {}
    child_id = d.get("child_id")
    name = (d.get("name") or "Study Hours").strip()
    start_time = (d.get("start_time") or "16:00").strip()
    end_time = (d.get("end_time") or "19:00").strip()
    days = (d.get("days_of_week") or "0,1,2,3,4,5,6").strip()
    cats = (d.get("restricted_categories") or "Social Media,Games,Video").strip()
    allowed_apps = (d.get("allowed_apps") or "").strip()

    dev_id = d.get("device_id")
    if dev_id in ("", "null", "all", None):
        dev_id = None
    else:
        try:
            dev_id = int(dev_id)
        except Exception:
            dev_id = None

    db = get_db()
    child = db.execute("SELECT * FROM children WHERE id=? AND parent_id=?", (child_id, g.user["id"])).fetchone()
    if not child and g.user["role"] != "admin":
        return jsonify({"error": "Child not found or unauthorized"}), 404

    sid = d.get("id")
    if sid:
        db.execute("""
            UPDATE focus_schedules
            SET name=?, start_time=?, end_time=?, days_of_week=?, restricted_categories=?, allowed_apps=?, device_id=?
            WHERE id=? AND child_id=?
        """, (name, start_time, end_time, days, cats, allowed_apps, dev_id, sid, child_id))
        msg = f"Focus schedule '{name}' updated."
    else:
        db.execute("""
            INSERT INTO focus_schedules (child_id, device_id, name, start_time, end_time, days_of_week, restricted_categories, allowed_apps, is_active)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1)
        """, (child_id, dev_id, name, start_time, end_time, days, cats, allowed_apps))
        msg = f"Focus schedule '{name}' created."

    db.commit()
    log_activity(g.user["id"], "parental", f"Saved focus schedule '{name}' for {child['name']}", "purple")
    return jsonify({"ok": True, "message": msg}), 201


@app.post("/api/parental/schedule/toggle")
@login_required("parent", "admin")
def api_parental_schedule_toggle():
    """Toggles active status of a schedule."""
    d = request.get_json(silent=True) or {}
    sid = d.get("id")
    db = get_db()
    s = db.execute(
        "SELECT s.*, c.parent_id FROM focus_schedules s JOIN children c ON s.child_id=c.id WHERE s.id=?",
        (sid,)
    ).fetchone()
    if not s or (s["parent_id"] != g.user["id"] and g.user["role"] != "admin"):
        return jsonify({"error": "Schedule not found or unauthorized"}), 404

    new_val = 0 if s["is_active"] else 1
    db.execute("UPDATE focus_schedules SET is_active=? WHERE id=?", (new_val, sid))
    db.commit()
    return jsonify({"ok": True, "is_active": new_val})


@app.post("/api/parental/schedule/delete")
@login_required("parent", "admin")
def api_parental_schedule_delete():
    """Deletes a focus schedule."""
    d = request.get_json(silent=True) or {}
    sid = d.get("id")
    db = get_db()
    s = db.execute(
        "SELECT s.*, c.parent_id FROM focus_schedules s JOIN children c ON s.child_id=c.id WHERE s.id=?",
        (sid,)
    ).fetchone()
    if not s or (s["parent_id"] != g.user["id"] and g.user["role"] != "admin"):
        return jsonify({"error": "Schedule not found or unauthorized"}), 404

    db.execute("DELETE FROM focus_schedules WHERE id=?", (sid,))
    db.commit()
    return jsonify({"ok": True, "message": "Schedule deleted."})


# --------------------------------------------------------------------------
# TIME REQUESTS ("REQUEST MORE TIME" PERMISSION FLOW)
# --------------------------------------------------------------------------
@app.post("/api/device/request_time")
@device_required
def api_device_request_time():
    """Child device requests extra screen time when locked."""
    d = request.get_json(silent=True) or {}
    dev = g.device
    child_id = dev["child_id"]
    if not child_id:
        return jsonify({"error": "Device is not registered to a child"}), 400

    app_name = (d.get("app_name") or "").strip()
    if not app_name:
        return jsonify({"error": "app_name is required"}), 400

    pkg = (d.get("package_name") or KNOWN_PACKAGES.get(app_name.lower(), "")).strip()
    mins = int(d.get("minutes", 15))
    if mins <= 0 or mins > 180:
        mins = 15
    reason = (d.get("reason") or "Finishing school work").strip()

    db = get_db()
    child = db.execute("SELECT * FROM children WHERE id=?", (child_id,)).fetchone()
    if not child:
        return jsonify({"error": "Child not found"}), 404

    now = datetime.now()
    cutoff_24h = (now - timedelta(hours=24)).strftime("%Y-%m-%d %H:%M:%S")
    db.execute(
        "UPDATE time_requests SET status='expired' WHERE status='pending' AND created_at < ?",
        (cutoff_24h,)
    )

    # Check for existing pending request
    existing = db.execute(
        """SELECT id FROM time_requests
           WHERE child_id=? AND device_id=? AND lower(app_name)=lower(?) AND status='pending'""",
        (child_id, dev["id"], app_name)
    ).fetchone()
    if existing:
        return jsonify({"ok": True, "request_id": existing["id"], "message": "Request already pending for this app"}), 200

    cur = db.execute(
        """INSERT INTO time_requests (child_id, device_id, app_name, package_name, requested_minutes, reason, status)
           VALUES (?, ?, ?, ?, ?, ?, 'pending')""",
        (child_id, dev["id"], app_name, pkg, mins, reason)
    )
    req_id = cur.lastrowid
    db.commit()

    parent_id = child["parent_id"]
    notify(parent_id, "Time Request", f"{child['name']} requested {mins} more mins for {app_name}: \"{reason}\"", "parental", "✋")
    log_activity(parent_id, "parental", f"{child['name']} requested {mins}m for {app_name} on {dev['device_name']}", "amber", dev["id"])

    return jsonify({
        "ok": True,
        "request_id": req_id,
        "message": f"Request sent to parent for {mins} minutes on {app_name}!"
    }), 201


@app.get("/api/device/request_status/<int:req_id>")
@device_required
def api_device_request_status(req_id):
    """Allows device overlay to poll for parent approval status."""
    db = get_db()
    r = db.execute("SELECT * FROM time_requests WHERE id=? AND device_id=?", (req_id, g.device["id"])).fetchone()
    if not r:
        return jsonify({"error": "Request not found"}), 404
    return jsonify({
        "ok": True,
        "id": r["id"],
        "app_name": r["app_name"],
        "status": r["status"],
        "requested_minutes": r["requested_minutes"]
    })


@app.get("/api/parental/requests")
@login_required("parent", "admin")
def api_parental_requests():
    """Returns all pending time requests for this parent."""
    db = get_db()
    uid = g.user["id"]

    now = datetime.now()
    cutoff_24h = (now - timedelta(hours=24)).strftime("%Y-%m-%d %H:%M:%S")
    db.execute(
        "UPDATE time_requests SET status='expired' WHERE status='pending' AND created_at < ?",
        (cutoff_24h,)
    )
    db.commit()

    rows = row_list(db.execute("""
        SELECT r.*, c.name AS child_name, COALESCE(d.device_name, 'Unknown Device') AS device_name
        FROM time_requests r
        JOIN children c ON r.child_id = c.id
        LEFT JOIN devices d ON r.device_id = d.id
        WHERE (c.parent_id=? OR ?='admin') AND r.status='pending'
        ORDER BY r.id DESC
    """, (uid, g.user["role"])).fetchall())
    return jsonify({"ok": True, "requests": rows})


@app.post("/api/parental/request/respond")
@login_required("parent", "admin")
def api_parental_request_respond():
    """Parent approves or declines a time request."""
    d = request.get_json(silent=True) or {}
    req_id = d.get("request_id")
    if not req_id:
        return jsonify({"error": "request_id is required"}), 400

    action = (d.get("action") or "approve").lower()
    granted_mins = int(d.get("granted_minutes", 15))
    if granted_mins <= 0 or granted_mins > 180:
        granted_mins = 15

    db = get_db()
    req = db.execute("""
        SELECT r.*, c.parent_id, c.name AS child_name, d.device_name, d.child_id AS dev_child_id
        FROM time_requests r
        JOIN children c ON r.child_id = c.id
        LEFT JOIN devices d ON r.device_id = d.id
        WHERE r.id=?
    """, (req_id,)).fetchone()

    if not req or (req["parent_id"] != g.user["id"] and g.user["role"] != "admin"):
        return jsonify({"error": "Request not found or unauthorized"}), 404

    # Verify device belongs to child if device is assigned
    if req["device_id"] and req["dev_child_id"] is not None and req["dev_child_id"] != req["child_id"]:
        return jsonify({"error": "Device does not belong to requesting child"}), 403

    # Check state machine: Must be pending
    if req["status"] != "pending":
        return jsonify({
            "error": f"Request has already been finalized ({req['status']})",
            "status": req["status"]
        }), 409

    now = datetime.now()
    now_str = now.strftime("%Y-%m-%d %H:%M:%S")

    # Expiry check: older than 24h cannot be approved
    if req["created_at"]:
        try:
            req_time = datetime.strptime(str(req["created_at"])[:19], "%Y-%m-%d %H:%M:%S")
            if (now - req_time).total_seconds() > 86400:
                db.execute("UPDATE time_requests SET status='expired', reviewed_at=? WHERE id=?", (now_str, req_id))
                db.commit()
                return jsonify({"error": "Request has expired and cannot be approved", "status": "expired"}), 410
        except Exception:
            pass

    if action == "approve":
        # Atomic transition from pending -> approved
        cur = db.execute(
            "UPDATE time_requests SET status='approved', reviewed_at=? WHERE id=? AND status='pending'",
            (now_str, req_id)
        )
        if cur.rowcount == 0:
            return jsonify({"error": "Request was already processed by another operation", "status": "conflict"}), 409

        unblock_time = (now + timedelta(minutes=granted_mins)).strftime("%Y-%m-%d %H:%M:%S")
        pkg = req["package_name"] or KNOWN_PACKAGES.get(req["app_name"].lower(), "")

        # Insert device-scoped approved pass into app_blocks
        db.execute("""
            INSERT INTO app_blocks (child_id, device_id, app_name, package_name, blocked_at, unblock_at, block_reason, status)
            VALUES (?, ?, ?, ?, ?, ?, 'Approved Pass', 'approved_pass')
        """, (req["child_id"], req["device_id"], req["app_name"], pkg, now_str, unblock_time))

        db.commit()

        log_activity(g.user["id"], "parental", f"Approved +{granted_mins}m on {req['app_name']} for {req['child_name']}", "green")
        notify(g.user["id"], "Request Approved", f"Granted {granted_mins}m on {req['app_name']} for {req['child_name']}.", "parental", "✓")
        return jsonify({
            "ok": True,
            "status": "approved",
            "device_id": req["device_id"],
            "granted_minutes": granted_mins,
            "unblock_at": unblock_time,
            "message": f"Approved {granted_mins} minutes for {req['app_name']}!"
        })
    elif action in ("reject", "decline"):
        cur = db.execute(
            "UPDATE time_requests SET status='rejected', reviewed_at=? WHERE id=? AND status='pending'",
            (now_str, req_id)
        )
        if cur.rowcount == 0:
            return jsonify({"error": "Request was already processed by another operation", "status": "conflict"}), 409

        db.commit()
        log_activity(g.user["id"], "parental", f"Declined time request for {req['app_name']} ({req['child_name']})", "rose")
        return jsonify({"ok": True, "status": "rejected", "message": f"Declined request for {req['app_name']}."})
    else:
        return jsonify({"error": "Invalid action. Must be 'approve' or 'reject'"}), 400


# --------------------------------------------------------------------------
# MULTI-DEVICE CHILD DEVICES & USAGE
# --------------------------------------------------------------------------
@app.get("/api/parental/child/<int:cid>/devices")
@login_required("parent", "admin")
def api_parental_child_devices(cid):
    """Returns all devices belonging to a child."""
    db = get_db()
    child = db.execute("SELECT * FROM children WHERE id=? AND parent_id=?", (cid, g.user["id"])).fetchone()
    if not child and g.user["role"] != "admin":
        return jsonify({"error": "Child not found or unauthorized"}), 404

    devices = row_list(db.execute("SELECT * FROM devices WHERE child_id=? ORDER BY id", (cid,)).fetchall())
    return jsonify({"ok": True, "child_id": cid, "child_name": child["name"], "devices": devices})


@app.get("/api/parental/child/<int:cid>/usage")
@login_required("parent", "admin")
def api_parental_child_usage(cid):
    """Returns detailed multi-device usage breakdown for a child."""
    db = get_db()
    child = db.execute("SELECT * FROM children WHERE id=? AND parent_id=?", (cid, g.user["id"])).fetchone()
    if not child and g.user["role"] != "admin":
        return jsonify({"error": "Child not found or unauthorized"}), 404

    device_id = request.args.get("device_id")
    days = int(request.args.get("days", 7))
    start_date = (date.today() - timedelta(days=days - 1)).isoformat()

    # Phase 2 Batch 2B (Decision 8): Prefer captured device_name_snapshot, fallback to current device metadata
    query = """SELECT s.*, COALESCE(NULLIF(s.device_name_snapshot, ''), d.device_name, 'Unknown Device') AS device_name, d.device_type
               FROM sessions_log s
               LEFT JOIN devices d ON s.device_id = d.id
               WHERE s.child_id = ? AND s.session_date >= ?"""
    params = [cid, start_date]

    if device_id:
        query += " AND s.device_id = ?"
        params.append(int(device_id))

    query += " ORDER BY s.start_time DESC"
    sessions = row_list(db.execute(query, params).fetchall())

    # Calculate app breakdown & per-device breakdown
    app_totals = {}
    device_totals = {}
    for s in sessions:
        a = s["app_name"]
        dur = float(s["duration"] or 0)
        app_totals[a] = app_totals.get(a, 0.0) + dur
        dname = s.get("device_name") or "Unknown Device"
        device_totals[dname] = device_totals.get(dname, 0.0) + dur

    return jsonify({
        "ok": True,
        "child_id": cid,
        "child_name": child["name"],
        "sessions": sessions,
        "app_breakdown": [{"app": k, "minutes": round(v)} for k, v in sorted(app_totals.items(), key=lambda x: x[1], reverse=True)],
        "device_breakdown": [{"device": k, "minutes": round(v)} for k, v in sorted(device_totals.items(), key=lambda x: x[1], reverse=True)],
        "total_minutes": round(sum(app_totals.values()))
    })


# --------------------------------------------------------------------------
# WEEKLY EMAIL REPORT SYSTEM
# --------------------------------------------------------------------------
def _build_weekly_email_html(parent_name, child_name, top_apps, total_hours, exceed_count):
    rows_html = ""
    for app in top_apps[:5]:
        rows_html += f"<tr><td style='padding:8px;border-bottom:1px solid #eee;'>{app['app']}</td><td style='padding:8px;border-bottom:1px solid #eee;font-weight:bold;'>{app['minutes']} min</td></tr>"

    html = f"""<!DOCTYPE html>
<html>
<body style="font-family: Arial, sans-serif; background-color: #f4f6f9; margin: 0; padding: 20px;">
  <div style="max-width: 600px; margin: auto; background: #ffffff; border-radius: 12px; overflow: hidden; box-shadow: 0 4px 12px rgba(0,0,0,0.08);">
    <div style="background: linear-gradient(135deg, #4f46e5, #7c3aed); padding: 24px; color: #ffffff; text-align: center;">
      <h1 style="margin: 0; font-size: 24px;">📊 ScreenSense Weekly Report</h1>
      <p style="margin: 8px 0 0 0; opacity: 0.9;">Summary for {child_name}</p>
    </div>
    <div style="padding: 24px; color: #333333;">
      <p>Hi <strong>{parent_name}</strong>,</p>
      <p>Here is your weekly digital wellbeing and screen time recap for <strong>{child_name}</strong> across all connected devices.</p>
      
      <div style="display: flex; gap: 12px; margin: 20px 0;">
        <div style="flex: 1; background: #f8fafc; padding: 16px; border-radius: 8px; text-align: center; border: 1px solid #e2e8f0;">
          <div style="font-size: 24px; font-weight: bold; color: #4f46e5;">{total_hours:.1f}h</div>
          <div style="font-size: 12px; color: #64748b; margin-top: 4px;">Total Screen Time</div>
        </div>
        <div style="flex: 1; background: #f8fafc; padding: 16px; border-radius: 8px; text-align: center; border: 1px solid #e2e8f0;">
          <div style="font-size: 24px; font-weight: bold; color: {'#ef4444' if exceed_count > 0 else '#10b981'};">{exceed_count}</div>
          <div style="font-size: 12px; color: #64748b; margin-top: 4px;">Limit Alerts</div>
        </div>
      </div>

      <h3 style="color: #1e293b; border-bottom: 2px solid #f1f5f9; padding-bottom: 8px;">Top Apps This Week</h3>
      <table style="width: 100%; border-collapse: collapse; margin-bottom: 20px;">
        <thead>
          <tr style="background: #f8fafc; text-align: left;">
            <th style="padding: 8px; color: #64748b; font-size: 13px;">App</th>
            <th style="padding: 8px; color: #64748b; font-size: 13px;">Usage</th>
          </tr>
        </thead>
        <tbody>
          {rows_html if rows_html else "<tr><td colspan='2' style='padding:8px;color:#94a3b8;'>No tracked usage this week.</td></tr>"}
        </tbody>
      </table>

      <div style="background: #eef2ff; border-left: 4px solid #4f46e5; padding: 12px 16px; border-radius: 4px; margin-top: 20px;">
        <p style="margin: 0; font-size: 13px; color: #3730a3;"><strong>💡 Wellbeing Tip:</strong> Encourage turning off screens at least 45 minutes before bedtime to improve deep sleep cycles.</p>
      </div>

      <p style="margin-top: 24px; font-size: 12px; color: #94a3b8; text-align: center;">
        Sent automatically by ScreenSense Parental Controls • Real-time Internet & Device Usage Tracking
      </p>
    </div>
  </div>
</body>
</html>"""
    return html


@app.post("/api/report/weekly/preview")
@login_required("parent", "admin")
def api_report_weekly_preview():
    """Generates an HTML preview and stats of the weekly email report for a child."""
    d = request.get_json(silent=True) or {}
    child_id = d.get("child_id")
    if not child_id:
        return jsonify({"error": "child_id is required"}), 400

    db = get_db()
    child = db.execute("SELECT * FROM children WHERE id=? AND parent_id=?", (child_id, g.user["id"])).fetchone()
    if not child and g.user["role"] != "admin":
        return jsonify({"error": "Child not found or unauthorized"}), 404

    start_date = (date.today() - timedelta(days=7)).isoformat()
    sessions = db.execute(
        "SELECT app_name, duration FROM sessions_log WHERE child_id=? AND session_date >= ?",
        (child_id, start_date)
    ).fetchall()

    app_totals = {}
    for s in sessions:
        app_totals[s["app_name"]] = app_totals.get(s["app_name"], 0.0) + float(s["duration"] or 0)

    top_apps = [{"app": k, "minutes": round(v)} for k, v in sorted(app_totals.items(), key=lambda x: x[1], reverse=True)]
    total_mins = sum(app_totals.values())
    total_hours = total_mins / 60.0

    limits = db.execute("SELECT * FROM app_limits WHERE child_id=? AND is_active=1", (child_id,)).fetchall()
    exceeded = [l for l in limits if float(l["used_today"] or 0) >= float(l["daily_limit"] or 60)]

    html = _build_weekly_email_html(g.user["name"], child["name"], top_apps, total_hours, len(exceeded))
    return jsonify({
        "ok": True,
        "child_id": child_id,
        "child_name": child["name"],
        "total_hours": round(total_hours, 1),
        "top_apps": top_apps[:5],
        "preview_html": html
    })


@app.post("/api/report/weekly/send")
@login_required("parent", "admin")
def api_report_weekly_send():
    """Sends the weekly report via SMTP email to parent and configured email address."""
    d = request.get_json(silent=True) or {}
    child_id = d.get("child_id")
    if not child_id:
        return jsonify({"error": "child_id is required"}), 400

    db = get_db()
    child = db.execute("SELECT * FROM children WHERE id=? AND parent_id=?", (child_id, g.user["id"])).fetchone()
    if not child and g.user["role"] != "admin":
        return jsonify({"error": "Child not found or unauthorized"}), 404

    start_date = (date.today() - timedelta(days=7)).isoformat()
    sessions = db.execute(
        "SELECT app_name, duration FROM sessions_log WHERE child_id=? AND session_date >= ?",
        (child_id, start_date)
    ).fetchall()

    app_totals = {}
    for s in sessions:
        app_totals[s["app_name"]] = app_totals.get(s["app_name"], 0.0) + float(s["duration"] or 0)

    top_apps = [{"app": k, "minutes": round(v)} for k, v in sorted(app_totals.items(), key=lambda x: x[1], reverse=True)]
    total_hours = sum(app_totals.values()) / 60.0

    limits = db.execute("SELECT * FROM app_limits WHERE child_id=? AND is_active=1", (child_id,)).fetchall()
    exceeded = [l for l in limits if float(l["used_today"] or 0) >= float(l["daily_limit"] or 60)]

    recipient = (d.get("recipient") or g.user["email"]).strip()
    html_content = _build_weekly_email_html(g.user["name"], child["name"], top_apps, total_hours, len(exceeded))

    sent_real = False
    error_msg = None

    if MAIL_USERNAME and MAIL_PASSWORD and recipient:
        try:
            msg = MIMEMultipart("alternative")
            msg["Subject"] = f"ScreenSense Weekly Report - {child['name']}"
            msg["From"] = MAIL_USERNAME
            msg["To"] = recipient
            msg.attach(MIMEText(html_content, "html"))

            with smtplib.SMTP(MAIL_SERVER, MAIL_PORT, timeout=10) as server:
                server.starttls()
                server.login(MAIL_USERNAME, MAIL_PASSWORD)
                server.sendmail(MAIL_USERNAME, recipient, msg.as_string())
            sent_real = True
        except Exception as e:
            error_msg = str(e)

    status_text = "sent" if sent_real else ("simulated" if not error_msg else "failed")
    log_activity(g.user["id"], "parental", f"Weekly report for {child['name']} ({status_text} to {recipient})", "teal")

    return jsonify({
        "ok": True,
        "status": status_text,
        "recipient": recipient,
        "sent_real": sent_real,
        "smtp_configured": bool(MAIL_USERNAME and MAIL_PASSWORD),
        "note": "Report simulated (set MAIL_USERNAME & MAIL_PASSWORD env vars for real delivery)" if not sent_real and not error_msg else error_msg
    })


# --------------------------------------------------------------------------
# MANUAL SESSION LOGGING
# --------------------------------------------------------------------------
@app.post("/api/session")
@login_required()
def api_session_create():
    d = request.get_json(silent=True) or {}
    app_name = (d.get("app_name") or "").strip()
    if not app_name:
        return jsonify({"error": "App name is required"}), 400
    dur = float(d.get("duration", 0) or 0)
    if dur <= 0:
        return jsonify({"error": "Duration must be greater than 0"}), 400

    cat = d.get("category") or next((a[1] for a in APP_CATALOG if a[0] == app_name), "Other")
    end = datetime.now()
    st = end - timedelta(minutes=dur)
    late = 1 if (st.hour >= 23 or st.hour < 5) else 0
    today_str = date.today().isoformat()

    db = get_db()
    db.execute("""INSERT INTO sessions_log
                  (user_id,device_id,app_name,category,start_time,end_time,duration,session_date,is_late_night,source,device_name_snapshot)
                  VALUES (?,?,?,?,?,?,?,?,?,'manual','Manual Entry')""",
               (g.user["id"], d.get("device_id"), app_name, cat,
                st.strftime("%Y-%m-%d %H:%M:%S"), end.strftime("%Y-%m-%d %H:%M:%S"),
                dur, today_str, late))
    db.commit()

    recalculate_daily_summary(g.user["id"], today_str)

    log_activity(g.user["id"], "session", "Logged %d min on %s" % (int(dur), app_name),
                 "amber" if late else "teal")
    return jsonify({"ok": True}), 201


# --------------------------------------------------------------------------
# ADMIN API
# --------------------------------------------------------------------------
@app.get("/api/admin/dashboard")
@login_required("admin")
def api_admin_dashboard():
    """
    Admin Dashboard endpoint — aggregated system-level metrics.
    Read-only. Used exclusively by the Admin Console frontend page.
    Queries are written to be compatible with both SQLite and PostgreSQL
    through the db.py abstraction layer.
    """
    db = get_db()

    def one(q, p=()):
        row = db.execute(q, p).fetchone()
        return row[0] if row else 0

    # --- Users ---
    total_users   = one("SELECT COUNT(*) FROM users")
    active_users  = one("SELECT COUNT(*) FROM users WHERE is_active=1")
    admin_count   = one("SELECT COUNT(*) FROM users WHERE role='admin'")
    parent_count  = one("SELECT COUNT(*) FROM users WHERE role='parent'")
    child_count   = one("SELECT COUNT(*) FROM users WHERE role='child'")
    researcher_count = one("SELECT COUNT(*) FROM users WHERE role='researcher'")

    # --- Devices ---
    total_devices  = one("SELECT COUNT(*) FROM devices")
    online_devices = one("SELECT COUNT(*) FROM devices WHERE is_online=1")

    # --- Sessions & Usage ---
    total_sessions   = one("SELECT COUNT(*) FROM sessions_log")
    late_night_count = one("SELECT COUNT(*) FROM sessions_log WHERE is_late_night=1")
    late_night_pct   = round((late_night_count / max(total_sessions, 1)) * 100, 1)

    # --- Daily Summaries (Addiction & Sleep) ---
    summary_rows = one("SELECT COUNT(*) FROM daily_summary")
    avg_addiction_row = db.execute(
        "SELECT ROUND(AVG(addiction_score)) FROM daily_summary WHERE addiction_score > 0"
    ).fetchone()
    avg_addiction = int(avg_addiction_row[0] or 0) if avg_addiction_row else 0

    avg_sleep_row = db.execute(
        "SELECT ROUND(AVG(sleep_score)) FROM daily_summary WHERE sleep_score > 0"
    ).fetchone()
    avg_sleep = int(avg_sleep_row[0] or 0) if avg_sleep_row else 0

    avg_hours_row = db.execute(
        "SELECT ROUND(AVG(total_hours), 2) FROM daily_summary WHERE total_hours > 0"
    ).fetchone()
    avg_daily_hours = float(avg_hours_row[0] or 0) if avg_hours_row else 0.0

    # --- Activity Log ---
    total_events = one("SELECT COUNT(*) FROM activity_log")

    # --- Roles distribution (for chart) ---
    roles = row_list(db.execute("SELECT role, COUNT(*) c FROM users GROUP BY role"))

    # --- Recent events (last 10 for dashboard) ---
    recent = row_list(db.execute(
        """SELECT a.*, u.name AS user_name FROM activity_log a
           JOIN users u ON u.id=a.user_id ORDER BY a.id DESC LIMIT 10"""))

    # --- System info ---
    import sys as _sys
    engine = "PostgreSQL" if is_postgres_configured() else "SQLite"
    py_ver = "%d.%d.%d" % _sys.version_info[:3]
    from datetime import timezone as _tz
    server_time = datetime.now(_tz.utc).strftime("%Y-%m-%d %H:%M UTC")

    return jsonify({
        "users": {
            "total": total_users,
            "active": active_users,
            "inactive": total_users - active_users,
            "admins": admin_count,
            "parents": parent_count,
            "children": child_count,
            "researchers": researcher_count,
        },
        "devices": {
            "total": total_devices,
            "online": online_devices,
            "offline": total_devices - online_devices,
        },
        "data": {
            "sessions": total_sessions,
            "late_night": late_night_count,
            "late_night_pct": late_night_pct,
            "summary_rows": summary_rows,
            "avg_addiction_score": avg_addiction,
            "avg_sleep_score": avg_sleep,
            "avg_daily_hours": avg_daily_hours,
            "activity_events": total_events,
        },
        "system": {
            "engine": engine,
            "python": py_ver,
            "server_time": server_time,
        },
        "roles": roles,
        "recent": recent,
    })


@app.get("/api/admin/stats")
@login_required("admin")
def api_admin_stats():
    db = get_db()
    one = lambda q: db.execute(q).fetchone()[0]
    roles = row_list(db.execute("SELECT role, COUNT(*) c FROM users GROUP BY role"))
    return jsonify({
        "stats": {
            "users": one("SELECT COUNT(*) FROM users"),
            "devices": one("SELECT COUNT(*) FROM devices"),
            "sessions": one("SELECT COUNT(*) FROM sessions_log"),
            "late_night": one("SELECT COUNT(*) FROM sessions_log WHERE is_late_night=1"),
            "online": one("SELECT COUNT(*) FROM devices WHERE is_online=1"),
        },
        "roles": roles,
        "recent": row_list(db.execute(
            """SELECT a.*, u.name AS user_name FROM activity_log a
               JOIN users u ON u.id=a.user_id ORDER BY a.id DESC LIMIT 15""")),
    })


@app.get("/api/admin/users")
@login_required("admin")
def api_admin_users():
    rows = get_db().execute(
        """SELECT u.id,u.name,u.email,u.role,u.is_active,u.created_at,u.daily_goal,u.phone,
                  (SELECT COUNT(*) FROM devices d WHERE d.user_id=u.id) AS device_count
           FROM users u ORDER BY u.id DESC""").fetchall()
    return jsonify({"users": row_list(rows)})


@app.post("/api/admin/users/<int:uid>/toggle")
@login_required("admin")
def api_admin_toggle(uid):
    db = get_db()
    r = db.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    if not r:
        return jsonify({"error": "User not found"}), 404
    if r["id"] == g.user["id"]:
        return jsonify({"error": "You cannot disable your own administrator account"}), 400
    new = 0 if r["is_active"] else 1
    db.execute("UPDATE users SET is_active=? WHERE id=?", (new, uid))
    db.commit()
    log_activity(g.user["id"], "admin", "%s account %s" % (r["name"], "enabled" if new else "disabled"),
                 "green" if new else "red")
    return jsonify({"ok": True, "is_active": new})


# --------------------------------------------------------------------------
# RESEARCHER API
# --------------------------------------------------------------------------
@app.get("/api/research/overview")
@login_required("admin")
def api_research_overview():
    db = get_db()
    participants = db.execute("SELECT COUNT(DISTINCT user_id) c FROM daily_summary").fetchone()["c"]
    days = db.execute("SELECT COUNT(*) c FROM daily_summary").fetchone()["c"]
    rows = row_list(db.execute(
        """SELECT u.id, u.name, u.age_group,
                  ROUND(AVG(ds.centroid_time),2) centroid,
                  ROUND(AVG(ds.bedtime),2) bedtime,
                  ROUND(AVG(ds.sleep_hours),2) sleep_hours,
                  ROUND(AVG(ds.sleep_score)) sleep_score,
                  ROUND(AVG(ds.total_hours),2) screen_hours,
                  ROUND(AVG(ds.addiction_score)) addiction
           FROM daily_summary ds JOIN users u ON u.id=ds.user_id
           GROUP BY u.id ORDER BY centroid DESC"""))

    buckets = {}
    for r in db.execute("SELECT centroid_time FROM daily_summary").fetchall():
        b = int(r["centroid_time"]) % 24
        buckets[b] = buckets.get(b, 0) + 1
    dist = [{"hour": "%02d:00" % h, "count": buckets.get(h, 0)} for h in sorted(buckets)]

    return jsonify({
        "stats": {
            "participants": participants or len(rows),
            "days": days,
            "avg_sleep": avg([r["sleep_hours"] for r in rows], 7.5),
            "late_night": db.execute("SELECT COUNT(*) c FROM sessions_log WHERE is_late_night=1").fetchone()["c"],
            "avg_addiction": round(avg([r["addiction"] for r in rows], 25)),
        },
        "distribution": dist,
        "participants_data": rows,
        "table": rows,
    })


@app.get("/api/research/export")
@login_required("admin")
def api_research_export():
    fmt = request.args.get("format", "csv").lower()
    db = get_db()
    rows = db.execute(
        """SELECT u.id user_id, u.age_group, u.role, ds.summary_date, ds.total_hours,
                  ds.pickup_count, ds.centroid_time, ds.bedtime, ds.sleep_hours,
                  ds.sleep_score, ds.addiction_score
           FROM daily_summary ds JOIN users u ON u.id=ds.user_id
           ORDER BY ds.summary_date, u.id""").fetchall()
    data = row_list(rows)
    db.execute("INSERT INTO researcher_exports (user_id,export_type,record_count) VALUES (?,?,?)",
               (g.user["id"], fmt, len(data)))
    db.commit()
    log_activity(g.user["id"], "export", "Exported %d telemetry rows as %s" % (len(data), fmt.upper()), "purple")

    if fmt == "json":
        return Response(json.dumps(data, indent=2), mimetype="application/json",
                        headers={"Content-Disposition": "attachment; filename=screensense_export.json"})
    buf = io.StringIO()
    if data:
        w = csv.DictWriter(buf, fieldnames=list(data[0].keys()))
        w.writeheader()
        w.writerows(data)
    return Response(buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=screensense_export.csv"})


# --------------------------------------------------------------------------
# LOGS / NOTIFICATIONS / SMS / SETTINGS
# --------------------------------------------------------------------------
@app.get("/api/logs")
@login_required()
def api_logs():
    u = g.user
    db = get_db()
    if u["role"] == "admin":
        rows = db.execute("""SELECT a.*, us.name user_name FROM activity_log a
                             JOIN users us ON us.id=a.user_id ORDER BY a.id DESC LIMIT 80""").fetchall()
        sms = db.execute("SELECT * FROM sms_log ORDER BY id DESC LIMIT 40").fetchall()
    else:
        rows = db.execute("""SELECT a.*, us.name user_name FROM activity_log a
                             JOIN users us ON us.id=a.user_id WHERE a.user_id=?
                             ORDER BY a.id DESC LIMIT 80""", (u["id"],)).fetchall()
        sms = db.execute("SELECT * FROM sms_log WHERE user_id=? ORDER BY id DESC LIMIT 40",
                         (u["id"],)).fetchall()
    items = row_list(rows)
    return jsonify({
        "logs": items,
        "sms": row_list(sms) if u["role"] in ("parent", "admin") else [],
        "stats": {
            "events": len(items),
            "late_night": len([i for i in items if i["event_type"] == "late_night"]),
            "sms": len(sms),
            "parental": len([i for i in items if i["event_type"] in ("parental", "limit")]),
        },
    })


@app.get("/api/notifications")
@login_required()
def api_notifications():
    rows = get_db().execute(
        "SELECT * FROM notifications WHERE user_id=? ORDER BY id DESC LIMIT 40", (g.user["id"],)).fetchall()
    items = row_list(rows)
    return jsonify({"notifications": items, "unread": len([i for i in items if not i["is_read"]])})


@app.post("/api/notifications/read")
@login_required()
def api_notifications_read():
    d = request.get_json(silent=True) or {}
    db = get_db()
    if d.get("id"):
        db.execute("UPDATE notifications SET is_read=1 WHERE id=? AND user_id=?", (d["id"], g.user["id"]))
    else:
        db.execute("UPDATE notifications SET is_read=1 WHERE user_id=?", (g.user["id"],))
    db.commit()
    return jsonify({"ok": True})


@app.post("/api/sms/check-limits")
@login_required("parent", "admin")
def api_sms_check():
    fired = check_limit_sms(g.user)
    return jsonify({"ok": True, "sent": len(fired), "alerts": fired})


@app.get("/api/settings")
@login_required()
def api_settings_get():
    u = g.user
    return jsonify({
        "user": public_user(u),
        "notifications": session.get("notif_prefs", {
            "goal_alerts": True, "late_night_alerts": True,
            "limit_alerts": True, "weekly_report": True}),
        "system": {"database": "screensense.db", "framework": "Flask 3.x",
                   "auth": "Session Cookies", "charts": "Chart.js 4.4"},
    })


@app.post("/api/settings")
@login_required()
def api_settings_post():
    d = request.get_json(silent=True) or {}
    db = get_db()
    u = g.user
    if "notifications" in d:
        session["notif_prefs"] = d["notifications"]
        return jsonify({"ok": True, "notifications": d["notifications"]})
    fields, vals = [], []
    for k in ("name", "phone", "bedtime", "wake_time", "age_group"):
        if k in d:
            fields.append("%s=?" % k)
            vals.append(d[k])
    for k in ("daily_goal", "weekly_goal"):
        if k in d:
            fields.append("%s=?" % k)
            vals.append(float(d[k]))
    if not fields:
        return jsonify({"error": "No settings provided"}), 400
    vals.append(u["id"])
    db.execute("UPDATE users SET %s WHERE id=?" % ",".join(fields), vals)
    db.commit()
    log_activity(u["id"], "settings", "Updated profile settings", "blue")
    r = db.execute("SELECT * FROM users WHERE id=?", (u["id"],)).fetchone()
    return jsonify({"ok": True, "user": public_user(r)})


# --------------------------------------------------------------------------
# AI COACH (SMART ANALYSIS ON REAL SESSIONS)
# --------------------------------------------------------------------------
def ai_children(parent_id):
    rows = get_db().execute(
        "SELECT id,name,avatar,age,user_id FROM children WHERE parent_id=? ORDER BY id",
        (parent_id,)).fetchall()
    return [{"id": r["id"], "name": r["name"], "avatar": r["avatar"],
             "age": r["age"], "user_id": r["user_id"] or parent_id,
             "linked": bool(r["user_id"])} for r in rows]


def ai_scope(u, child_id=None):
    kids = ai_children(u["id"]) if u["role"] in ("parent", "admin") else []
    options = [{"id": k["id"], "name": k["name"], "avatar": k["avatar"]} for k in kids]
    options.insert(0, {"id": 0, "name": u["name"] + " (me)", "avatar": "👤"})
    target = {"id": 0, "name": u["name"] + " (me)", "user_id": u["id"]}
    if child_id:
        for k in kids:
            if k["id"] == int(child_id):
                target = {"id": k["id"], "name": k["name"], "user_id": k["user_id"]}
                break
    elif kids:
        k = kids[0]
        target = {"id": k["id"], "name": k["name"], "user_id": k["user_id"]}
    return target, options


def ai_window(user_id, start, end):
    db = get_db()
    rows = db.execute(
        """SELECT category, duration, start_time, session_date, is_late_night
           FROM sessions_log WHERE user_id=? AND session_date>=? AND session_date<=?""",
        (user_id, start, end)).fetchall()
    cats = {c: 0.0 for c in CATEGORIES}
    total = 0.0
    late_dates = set()
    long_sessions = 0
    hourly = [0.0] * 24
    for r in rows:
        mins_ = r["duration"] or 0
        total += mins_
        cats[r["category"]] = cats.get(r["category"], 0.0) + mins_
        if r["is_late_night"]:
            late_dates.add(r["session_date"])
        if mins_ > 90:
            long_sessions += 1
        try:
            hourly[datetime.strptime(r["start_time"], "%Y-%m-%d %H:%M:%S").hour] += mins_
        except Exception:
            pass
    days = len(set(r["session_date"] for r in rows)) or 1
    return {
        "start": start, "end": end,
        "sessions": len(rows),
        "days_with_data": len(set(r["session_date"] for r in rows)),
        "total_hours": round(total / 60.0, 2),
        "daily_avg": round(total / 60.0 / 7.0, 2),
        "categories": {k: round(v / 60.0, 2) for k, v in cats.items()},
        "late_nights": len(late_dates),
        "long_sessions": long_sessions,
        "hourly": [round(h, 1) for h in hourly],
        "days": days,
    }


def ai_weeks(user_id):
    today = date.today()
    this_w = ai_window(user_id, (today - timedelta(days=6)).isoformat(), today.isoformat())
    last_w = ai_window(user_id, (today - timedelta(days=13)).isoformat(),
                       (today - timedelta(days=7)).isoformat())
    return this_w, last_w


def ai_change(this_v, last_v, lower_is_better=True):
    if last_v == 0:
        pct = 100.0 if this_v > 0 else 0.0
    else:
        pct = (this_v - last_v) / float(last_v) * 100.0
    pct = round(pct, 1)
    direction = "flat" if abs(pct) < 1 else ("up" if pct > 0 else "down")
    good = None if direction == "flat" else ((direction == "down") if lower_is_better else (direction == "up"))
    return {"change_pct": abs(pct), "raw_pct": pct, "direction": direction, "good": good}


def ai_rows(this_w, last_w):
    def row(key, label, tv, lv, unit, lower=True):
        d = ai_change(tv, lv, lower)
        d.update({"key": key, "label": label, "this": tv, "last": lv, "unit": unit})
        return d
    tc, lc = this_w["categories"], last_w["categories"]
    return [
        row("total", "Total Screen Time", this_w["total_hours"], last_w["total_hours"], "h"),
        row("avg", "Daily Average", this_w["daily_avg"], last_w["daily_avg"], "h"),
        row("games", "Gaming", tc.get("Games", 0), lc.get("Games", 0), "h"),
        row("social", "Social Media", tc.get("Social Media", 0), lc.get("Social Media", 0), "h"),
        row("video", "Entertainment", tc.get("Video", 0), lc.get("Video", 0), "h"),
        row("productivity", "Productivity", tc.get("Productivity", 0), lc.get("Productivity", 0), "h", False),
        row("late", "Late Night Sessions", this_w["late_nights"], last_w["late_nights"], ""),
        row("long", "Long Sessions (90+ min)", this_w["long_sessions"], last_w["long_sessions"], ""),
    ]


def ai_bundle(u, child_id):
    target, options = ai_scope(u, child_id)
    uid = target["user_id"]
    this_w, last_w = ai_weeks(uid)
    n = this_w["sessions"] + last_w["sessions"]
    enough_data = n >= 1
    goal = u["daily_goal"] or 4.0
    s = summaries(uid, 7)
    centroid = avg([x["centroid_time"] for x in s], 21.0)
    return {
        "target": target, "children": options,
        "enough_data": enough_data, "days_of_data": this_w["days_with_data"],
        "goal": goal, "centroid": centroid,
        "this_week": this_w, "last_week": last_w,
    }


@app.get("/api/ai/weekly-analysis")
@login_required()
def api_ai_weekly():
    b = ai_bundle(g.user, request.args.get("child_id"))
    return jsonify({
        "target": b["target"], "children": b["children"],
        "enough_data": b["enough_data"], "days_of_data": b["days_of_data"],
        "generated_on": date.today().isoformat(),
        "this_week": b["this_week"], "last_week": b["last_week"],
        "rows": ai_rows(b["this_week"], b["last_week"]),
    })


@app.get("/api/ai/wellbeing-score")
@login_required()
def api_ai_wellbeing_score():
    b = ai_bundle(g.user, request.args.get("child_id"))
    tw, lw = b["this_week"], b["last_week"]
    score = max(30, min(100, int(100 - tw["total_hours"] * 3.5 - tw["late_nights"] * 8)))
    label = "Healthy" if score >= 75 else ("Needs Attention" if score >= 50 else "High Usage Risk")
    color = "green" if score >= 75 else ("amber" if score >= 50 else "red")
    components = [
        {"label": "Daily screen average", "max": 30, "score": min(30, max(5, int(30 - tw["daily_avg"] * 4))), "detail": "%.1fh average per day" % tw["daily_avg"]},
        {"label": "Late-night protection", "max": 25, "score": max(5, 25 - tw["late_nights"] * 6), "detail": "%d late sessions recorded" % tw["late_nights"]},
        {"label": "Session pacing", "max": 25, "score": max(5, 25 - tw["long_sessions"] * 5), "detail": "%d continuous sessions over 90 min" % tw["long_sessions"]},
        {"label": "Productivity ratio", "max": 20, "score": 15 if tw["categories"].get("Productivity", 0) > 1 else 10, "detail": "Productive vs recreational share"},
    ]
    return jsonify({
        "score": score, "label": label, "color": color, "components": components,
        "target": b["target"], "children": b["children"],
        "enough_data": b["enough_data"], "days_of_data": b["days_of_data"],
        "generated_on": date.today().isoformat()
    })


@app.get("/api/ai/patterns")
@login_required()
def api_ai_patterns():
    b = ai_bundle(g.user, request.args.get("child_id"))
    tw = b["this_week"]
    pats = []
    if tw["total_hours"] > 0:
        pats.append({"icon": "📊", "tone": "blue", "message": "Logged %.1f hours of screen activity this week" % tw["total_hours"]})
    if tw["late_nights"] > 0:
        pats.append({"icon": "🌙", "tone": "amber", "message": "Late-night sessions detected on %d night(s)" % tw["late_nights"]})
    if tw["long_sessions"] > 0:
        pats.append({"icon": "⏱️", "tone": "red", "message": "%d extended session(s) longer than 90 minutes" % tw["long_sessions"]})
    if not pats:
        pats.append({"icon": "✅", "tone": "green", "message": "Balanced activity with no risky patterns detected."})
    return jsonify({"target": b["target"], "enough_data": b["enough_data"], "patterns": pats})


@app.get("/api/ai/recommendations")
@login_required()
def api_ai_recommendations():
    b = ai_bundle(g.user, request.args.get("child_id"))
    recs = [
        {"title": "Protect Evening Wind-Down", "tone": "amber",
         "detail": "Screens used close to bedtime delay sleep latency.",
         "action": "Suggested: Turn off screens 45 minutes prior to sleep.", "apply": None},
        {"title": "Recreational App Limits", "tone": "blue",
         "detail": "Keep gaming and social media sessions structured.",
         "action": "Suggested: Set a 60-minute daily allowance.",
         "apply": {"app_name": "Instagram", "daily_limit": 60}},
    ]
    goals = [
        {"text": "Daily Screen Target", "target": b["goal"], "unit": "h/day", "apply": None},
        {"text": "Social Media Cap", "target": 60, "unit": "min/day",
         "apply": {"app_name": "Instagram", "daily_limit": 60}},
    ]
    return jsonify({"target": b["target"], "enough_data": b["enough_data"], "recommendations": recs, "goals": goals})


@app.post("/api/ai/ask")
@login_required()
def api_ai_ask():
    d = request.get_json(silent=True) or {}
    q = str(d.get("question", "")).strip()
    if not q:
        return jsonify({"error": "question required"}), 400
    b = ai_bundle(g.user, d.get("child_id"))
    tw = b["this_week"]
    name = b["target"]["name"]
    ans = "For %s: Total screen time this week is %.1fh (daily average %.1fh), with %d late-night session(s)." % (
        name, tw["total_hours"], tw["daily_avg"], tw["late_nights"])
    log_activity(g.user["id"], "insight", "AI Coach question: %s" % q[:70], "purple")
    return jsonify({"question": q, "answer": ans, "topic": "summary", "subject": name,
                    "asked_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")})


# --------------------------------------------------------------------------
# HEALTH CHECK — lightweight, unauthenticated, suitable for cloud probes
# --------------------------------------------------------------------------
@app.route("/health")
def health_check():
    """Unauthenticated health endpoint for load-balancer / k8s probes.
    Returns 200 + JSON when the app and DB are available.
    Returns 503 + JSON (no sensitive detail) if the DB is unreachable.
    Never exposes secrets, credentials, paths, or user data.
    """
    try:
        # Lightweight DB connectivity check — single read, no user data
        db = get_db()
        db.execute("SELECT 1").fetchone()
        return jsonify({"ok": True, "status": "healthy"}), 200
    except Exception:
        # Log internally but do NOT expose any detail in the response
        logger.error("Health check: DB unavailable", exc_info=False)
        return jsonify({"ok": False, "status": "unhealthy"}), 503


# --------------------------------------------------------------------------
# CENTRALIZED ERROR HANDLERS
# --------------------------------------------------------------------------
def _is_api_request():
    """True when the request is clearly an API/JSON call, not a browser page."""
    if request.path.startswith("/api/") or request.path == "/health":
        return True
    if request.headers.get("X-Requested-With", "").lower() == "xmlhttprequest":
        return True
    accept = request.headers.get("Accept", "")
    if "application/json" in accept and "text/html" not in accept:
        return True
    return False


@app.errorhandler(400)
def bad_request(e):
    logger.warning("HTTP 400 Bad Request on %s: %s", request.path, getattr(e, "description", str(e)))
    if _is_api_request():
        return jsonify({"ok": False, "error": "Bad request"}), 400
    return redirect(url_for("root"))


@app.errorhandler(401)
def unauthorized(e):
    logger.info("HTTP 401 Unauthorized on %s", request.path)
    if _is_api_request():
        return jsonify({"ok": False, "error": "Unauthorized"}), 401
    return redirect(url_for("login_page"))


@app.errorhandler(403)
def forbidden(e):
    logger.warning("HTTP 403 Forbidden on %s", request.path)
    if _is_api_request():
        return jsonify({"ok": False, "error": "Forbidden"}), 403
    return redirect(url_for("root"))


@app.errorhandler(404)
def not_found(e):
    logger.info("HTTP 404 Not Found on %s", request.path)
    if _is_api_request():
        return jsonify({"ok": False, "error": "Endpoint not found"}), 404
    return redirect(url_for("root"))


@app.errorhandler(405)
def method_not_allowed(e):
    logger.info("HTTP 405 Method Not Allowed on %s %s", request.method, request.path)
    if _is_api_request():
        return jsonify({"ok": False, "error": "Method not allowed"}), 405
    return redirect(url_for("root"))


@app.errorhandler(500)
def internal_server_error(e):
    logger.error("HTTP 500 Internal Server Error on %s %s", request.method, request.path, exc_info=e if isinstance(e, BaseException) else True)
    if _is_api_request():
        return jsonify({"ok": False, "error": "Internal server error"}), 500
    # For browser requests return a minimal page; do not render a template
    # that might itself fail and recurse.
    return (
        "<html><body><h1>500 — Internal Server Error</h1>"
        "<p>Something went wrong. Please try again later.</p></body></html>",
        500,
    )


if __name__ == "__main__":
    init_db()
    migrate_db()
    # Debug mode is strictly disabled in production mode.
    # In development, it is controlled by FLASK_DEBUG or DEBUG env vars.
    if _IS_PRODUCTION:
        _debug = False
    else:
        _debug_val = os.environ.get("FLASK_DEBUG") or os.environ.get("DEBUG") or "false"
        _debug = _debug_val.strip().lower() in ("true", "1", "yes")

    _host = os.environ.get("HOST", "0.0.0.0").strip() or "0.0.0.0"
    try:
        _port = int(os.environ.get("PORT", "5000").strip())
    except (ValueError, TypeError):
        _port = 5000

    print("ScreenSense running -> http://%s:%d (Database: %s, debug=%s)" % (_host, _port, DB_PATH, _debug))
    app.run(host=_host, port=_port, debug=_debug)
