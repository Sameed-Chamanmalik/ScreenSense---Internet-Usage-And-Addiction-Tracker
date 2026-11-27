#!/usr/bin/env python3
"""
ScreenSense - Secure Administrator Provisioning Script
Controlled command-line utility for authorized operator provisioning of Admin accounts.

Usage:
    python scripts/create_admin.py --name "Admin Name" --email "admin@example.com" --password "SecureAdminPassword"
Or run interactively (prompts securely for password without echo):
    python scripts/create_admin.py
"""

import os
import sys
import argparse
import getpass
import sqlite3
from werkzeug.security import generate_password_hash

# Resolve paths relative to project root
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_PATH = os.path.join(BASE_DIR, "screensense.db")

if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

try:
    from app import log_security_event
except Exception:
    def log_security_event(event_name, **kwargs):
        pass


def create_admin(name: str, email: str, password: str, db_path: str = DB_PATH) -> int:
    name = (name or "").strip()
    email = (email or "").strip().lower()
    password = password or ""

    if not name:
        log_security_event("admin_provision_failed", reason="name_empty")
        print("[ERROR] Administrator name cannot be empty.", file=sys.stderr)
        return 1

    if not email or "@" not in email:
        log_security_event("admin_provision_failed", reason="invalid_email", email=email)
        print("[ERROR] A valid email address is required.", file=sys.stderr)
        return 1

    if len(password) < 8:
        log_security_event("admin_provision_failed", reason="password_too_short", email=email)
        print("[ERROR] Administrator password must be at least 8 characters long.", file=sys.stderr)
        return 1

    if not os.path.exists(db_path):
        log_security_event("admin_provision_failed", reason="database_not_found", email=email)
        print(f"[ERROR] Database file not found at: {db_path}", file=sys.stderr)
        return 1

    conn = sqlite3.connect(db_path, timeout=15)
    conn.row_factory = sqlite3.Row

    try:
        # Check for existing account with this email
        existing = conn.execute("SELECT id, role FROM users WHERE lower(email)=?", (email,)).fetchone()
        if existing:
            log_security_event("admin_provision_failed", reason="duplicate_email", email=email)
            print(f"[ERROR] An account with email '{email}' already exists (Role: {existing['role']}). Duplicate Admin creation prevented.", file=sys.stderr)
            return 1

        hashed_password = generate_password_hash(password)

        cur = conn.execute(
            """INSERT INTO users (name, email, password, role, age_group, daily_goal, weekly_goal, phone, is_active)
               VALUES (?, ?, ?, 'admin', 'adult', 4.0, 28.0, '', 1)""",
            (name, email, hashed_password)
        )
        conn.commit()
        admin_id = cur.lastrowid
        log_security_event("admin_provisioned", admin_id=admin_id, email=email)
        print(f"[SUCCESS] Administrator account created successfully (User ID: {admin_id}, Email: {email}, Role: admin).")
        return 0
    except Exception as e:
        log_security_event("admin_provision_failed", reason="database_exception", email=email)
        print(f"[ERROR] Failed to create administrator account: {e}", file=sys.stderr)
        return 1
    finally:
        conn.close()


def main():
    parser = argparse.ArgumentParser(description="Provision a ScreenSense Administrator account securely.")
    parser.add_argument("--name", help="Full name of administrator")
    parser.add_argument("--email", help="Administrator email address")
    parser.add_argument("--password", help="Administrator password (optional, prompted securely if omitted)")
    parser.add_argument("--db", default=DB_PATH, help="Path to SQLite database")

    args = parser.parse_args()

    name = args.name
    email = args.email
    password = args.password

    if not name:
        name = input("Enter Administrator Full Name: ").strip()

    if not email:
        email = input("Enter Administrator Email: ").strip()

    if not password:
        password = getpass.getpass("Enter Administrator Password (min 8 chars): ")
        confirm = getpass.getpass("Confirm Administrator Password: ")
        if password != confirm:
            print("[ERROR] Passwords do not match.", file=sys.stderr)
            sys.exit(1)

    exit_code = create_admin(name=name, email=email, password=password, db_path=args.db)
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
