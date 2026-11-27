"""
ScreenSense - Database Compatibility & Abstraction Layer
Phase 3B-2: PostgreSQL Compatibility Implementation

Provides a unified database interface supporting:
1. Development / Test Mode: SQLite (default, WAL mode, foreign keys enforced)
2. Production Mode: PostgreSQL (via DATABASE_URL / SCREENSENSE_DATABASE_URL)

Transparently handles:
- Positional parameter placeholders ('?' for SQLite -> '%s' for PostgreSQL)
- Primary key ID retrieval via cur.lastrowid (using RETURNING id on PostgreSQL)
- Dictionary and tuple-like row access (row['col'] and row[idx])
- Transaction management (commit, rollback, context managers)
"""

import os
import re
import sys
import sqlite3
import logging
from typing import Any, Dict, List, Optional, Tuple, Union

logger = logging.getLogger("screensense")


def get_database_url() -> Optional[str]:
    """Returns configured PostgreSQL database URL or None if running in SQLite mode."""
    url = os.environ.get("DATABASE_URL") or os.environ.get("SCREENSENSE_DATABASE_URL")
    if url:
        url = url.strip()
        if url.startswith(("postgres://", "postgresql://")):
            # Standardize postgres:// to postgresql:// if needed for psycopg
            if url.startswith("postgres://"):
                url = "postgresql://" + url[len("postgres://"):]
            return url
    return None


def is_postgres_configured() -> bool:
    """True if a PostgreSQL DATABASE_URL is configured in environment."""
    return get_database_url() is not None


def translate_query_for_postgres(sql: str) -> str:
    """
    Translates SQLite SQL to PostgreSQL-compatible SQL:
    1. Converts '?' positional placeholders to '%s' placeholders,
       safely ignoring question marks inside string literals.
    2. Rewrites boolean column comparisons from SQLite integer style
       (column=1 / column=0) to PostgreSQL boolean style (column=TRUE / column=FALSE).
       Handles columns known to be boolean: is_active, screen_on, is_admin, used_today
       comparisons in WHERE/AND/OR/SET contexts.
    """
    import re

    out = []
    in_quote = False
    quote_char = None
    i = 0
    while i < len(sql):
        c = sql[i]
        if in_quote:
            out.append(c)
            if c == quote_char:
                # Check for escaped quote ''
                if i + 1 < len(sql) and sql[i + 1] == quote_char:
                    out.append(sql[i + 1])
                    i += 1
                else:
                    in_quote = False
        else:
            if c in ("'", '"'):
                in_quote = True
                quote_char = c
                out.append(c)
            elif c == "?":
                out.append("%s")
            else:
                out.append(c)
        i += 1
    result = "".join(out)

    # Rewrite boolean integer comparisons for known boolean columns.
    # Pattern: <bool_col>=1 or <bool_col>=0 (with optional spaces)
    # Replaces with <bool_col>=TRUE or <bool_col>=FALSE respectively.
    BOOL_COLUMNS = (
        "is_active", "screen_on", "is_admin", "is_verified",
        "is_blocked", "is_used", "focus_active", "active",
    )
    bool_col_pattern = "(?:" + "|".join(re.escape(c) for c in BOOL_COLUMNS) + ")"
    # Match: column_name = 1 or column_name = 0 (outside string literals since we already processed)
    result = re.sub(
        rf'\b({bool_col_pattern})\s*=\s*1\b',
        r'\1=TRUE',
        result,
        flags=re.IGNORECASE,
    )
    result = re.sub(
        rf'\b({bool_col_pattern})\s*=\s*0\b',
        r'\1=FALSE',
        result,
        flags=re.IGNORECASE,
    )
    # Also handle SET col=1 / SET col=0 patterns (used in UPDATE statements)
    result = re.sub(
        rf'(SET\s+.*?\b)({bool_col_pattern})\s*=\s*1\b',
        r'\g<1>\2=TRUE',
        result,
        flags=re.IGNORECASE | re.DOTALL,
    )
    result = re.sub(
        rf'(SET\s+.*?\b)({bool_col_pattern})\s*=\s*0\b',
        r'\g<1>\2=FALSE',
        result,
        flags=re.IGNORECASE | re.DOTALL,
    )
    return result


class CompatRow:
    """
    Universal row wrapper providing both dictionary-style key access (row['name'])
    and sequence/tuple index access (row[0]), compatible across SQLite and PostgreSQL.
    """
    __slots__ = ("_data", "_keys", "_values")

    def __init__(self, data_dict: Dict[str, Any], keys: List[str]):
        self._data = data_dict
        self._keys = keys
        self._values = [data_dict.get(k) for k in keys]

    def __getitem__(self, key: Union[str, int]) -> Any:
        if isinstance(key, int):
            return self._values[key]
        return self._data[key]

    def get(self, key: str, default: Any = None) -> Any:
        return self._data.get(key, default)

    def keys(self) -> List[str]:
        return list(self._keys)

    def values(self) -> List[Any]:
        return list(self._values)

    def items(self):
        return [(k, self._data.get(k)) for k in self._keys]

    def __contains__(self, key: str) -> bool:
        return key in self._data

    def __repr__(self) -> str:
        return f"CompatRow({self._data})"


class PostgresCursorWrapper:
    """
    Cursor wrapper for PostgreSQL connections that translates '?' placeholders to '%s',
    captures generated IDs via 'RETURNING id' into .lastrowid, and returns CompatRow objects.
    """
    def __init__(self, raw_cursor):
        self._cursor = raw_cursor
        self._lastrowid = None

    @property
    def lastrowid(self) -> Optional[int]:
        return self._lastrowid

    @property
    def rowcount(self) -> int:
        return getattr(self._cursor, "rowcount", -1)

    def execute(self, sql: str, params: Optional[Union[tuple, list, dict]] = None):
        sql_pg = translate_query_for_postgres(sql)
        self._lastrowid = None

        # Check if INSERT needs automatic RETURNING id
        is_insert = bool(re.match(r"^\s*INSERT\s+INTO\s+", sql_pg, re.IGNORECASE))
        has_returning = bool(re.search(r"\bRETURNING\b", sql_pg, re.IGNORECASE))

        if is_insert and not has_returning:
            # Append RETURNING id to capture primary key
            sql_pg = sql_pg.rstrip().rstrip(";") + " RETURNING id"
            if params is not None:
                self._cursor.execute(sql_pg, params)
            else:
                self._cursor.execute(sql_pg)
            try:
                row = self._cursor.fetchone()
                if row:
                    if isinstance(row, (dict, CompatRow)):
                        self._lastrowid = row.get("id") or (row[0] if len(row) > 0 else None)
                    elif isinstance(row, (tuple, list)):
                        self._lastrowid = row[0]
            except Exception:
                pass
            return self

        if params is not None:
            self._cursor.execute(sql_pg, params)
        else:
            self._cursor.execute(sql_pg)
        return self

    def executemany(self, sql: str, params_seq):
        sql_pg = translate_query_for_postgres(sql)
        self._cursor.executemany(sql_pg, params_seq)
        return self

    def fetchone(self) -> Optional[CompatRow]:
        row = self._cursor.fetchone()
        if row is None:
            return None
        if isinstance(row, CompatRow):
            return row
        if isinstance(row, dict):
            return CompatRow(row, list(row.keys()))
        if hasattr(self._cursor, "description") and self._cursor.description:
            keys = [col[0] for col in self._cursor.description]
            data = {k: v for k, v in zip(keys, row)}
            return CompatRow(data, keys)
        return row

    def fetchall(self) -> List[CompatRow]:
        rows = self._cursor.fetchall()
        if not rows:
            return []
        if isinstance(rows[0], CompatRow):
            return rows
        if hasattr(self._cursor, "description") and self._cursor.description:
            keys = [col[0] for col in self._cursor.description]
            return [CompatRow(dict(zip(keys, r)) if isinstance(r, (tuple, list)) else dict(r), keys) for r in rows]
        return rows

    def close(self):
        if hasattr(self._cursor, "close"):
            self._cursor.close()

    def __iter__(self):
        return iter(self.fetchall())


class PostgresConnectionWrapper:
    """
    Connection wrapper for PostgreSQL exposing identical API to SQLite connection.
    """
    def __init__(self, raw_conn):
        self._conn = raw_conn

    def execute(self, sql: str, params: Optional[Union[tuple, list, dict]] = None) -> PostgresCursorWrapper:
        cur = self.cursor()
        cur.execute(sql, params)
        return cur

    def executemany(self, sql: str, params_seq) -> PostgresCursorWrapper:
        cur = self.cursor()
        cur.executemany(sql, params_seq)
        return cur

    def cursor(self) -> PostgresCursorWrapper:
        raw_cur = self._conn.cursor()
        return PostgresCursorWrapper(raw_cur)

    def commit(self):
        self._conn.commit()

    def rollback(self):
        self._conn.rollback()

    def close(self):
        self._conn.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        if exc_type is not None:
            self.rollback()
        else:
            self.commit()


def get_sqlite_connection(db_path: str) -> sqlite3.Connection:
    """Creates a configured SQLite connection with WAL mode and foreign keys enabled."""
    conn = sqlite3.connect(db_path, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def get_postgres_connection(database_url: str) -> PostgresConnectionWrapper:
    """Creates a configured PostgreSQL connection using psycopg (v3) or psycopg2."""
    try:
        # Try psycopg (v3) first
        import psycopg
        from psycopg.rows import dict_row
        conn = psycopg.connect(database_url, row_factory=dict_row)
        return PostgresConnectionWrapper(conn)
    except ImportError:
        try:
            # Fall back to psycopg2
            import psycopg2
            import psycopg2.extras
            conn = psycopg2.connect(database_url, cursor_factory=psycopg2.extras.RealDictCursor)
            return PostgresConnectionWrapper(conn)
        except ImportError:
            raise RuntimeError(
                "[ScreenSense] PostgreSQL driver not found. "
                "Install psycopg with: pip install 'psycopg[binary]>=3.1.0'"
            )


def get_db_connection(db_path: Optional[str] = None, database_url: Optional[str] = None):
    """
    Factory function providing universal database connections:
    - If database_url (or DATABASE_URL env) is set -> returns PostgreSQL connection.
    - Otherwise -> returns SQLite connection.
    """
    pg_url = database_url or get_database_url()
    if pg_url:
        return get_postgres_connection(pg_url)

    target_path = db_path or os.environ.get("DB_PATH") or os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "screensense.db"
    )
    return get_sqlite_connection(target_path)
