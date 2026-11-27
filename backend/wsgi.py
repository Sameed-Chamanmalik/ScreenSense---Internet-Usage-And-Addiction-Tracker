"""
wsgi.py - Production WSGI entry point for ScreenSense.

Usage with Gunicorn:
    gunicorn -w 2 -b 0.0.0.0:5000 wsgi:app

Usage with uWSGI:
    uwsgi --http :5000 --module wsgi:app

This file is intentionally separate from app.py so that:
  1. Gunicorn/uWSGI can import `app` without executing `if __name__ == "__main__":`
  2. Database initialization and migration run exactly once per worker startup.
  3. debug=True is never accidentally activated in production.

Environment variables required in production:
  SCREENSENSE_SECRET        Flask session signing key (long random string)
  SESSION_COOKIE_SECURE     Set to "true" when serving over HTTPS
  ALLOWED_ORIGINS           Comma-separated list of allowed CORS origins
                            e.g. "https://screensense.example.com"
"""

import os

# Ensure DB is initialized/migrated before the first request hits any worker.
# Both functions are idempotent and non-destructive:
#   - init_db() uses CREATE TABLE IF NOT EXISTS
#   - migrate_db() uses safe ALTER TABLE (ignores errors on existing columns)
from app import app, init_db, migrate_db

init_db()
migrate_db()

# `app` is the WSGI callable exposed to Gunicorn.
# Do NOT call app.run() here - Gunicorn manages the server.

if __name__ == "__main__":
    # Allow running directly for quick local testing without debug.
    # For real development with hot-reload use: FLASK_DEBUG=true python app.py
    _host = os.environ.get("HOST", "0.0.0.0").strip() or "0.0.0.0"
    try:
        _port = int(os.environ.get("PORT", "5000").strip())
    except (ValueError, TypeError):
        _port = 5000
    app.run(host=_host, port=_port, debug=False)
