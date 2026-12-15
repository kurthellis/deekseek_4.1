"""SQLite connection management, schema migration and transaction helpers."""

import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCHEMA_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "schema.sql")
SCHEMA_VERSION = 2
SCHEMA_V2_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "schema_v2.sql")
BUSY_TIMEOUT_MS = 15000


def utcnow():
    """Return a sortable UTC ISO-8601 timestamp with milliseconds."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def connect(db_path):
    """Open a configured connection. Callers own closing it.

    isolation_level=None puts us in explicit-transaction mode: no implicit BEGIN
    is issued by the sqlite3 module, so write transaction boundaries are under
    the control of write_tx() (BEGIN IMMEDIATE).
    """
    conn = sqlite3.connect(db_path, timeout=BUSY_TIMEOUT_MS / 1000.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = %d" % BUSY_TIMEOUT_MS)
    return conn


def _apply_schema(conn):
    with open(SCHEMA_PATH, "r", encoding="utf-8") as fh:
        script = fh.read()
    conn.executescript("BEGIN IMMEDIATE;\n" + script + "\nCOMMIT;")
    # executescript leaves autocommit mode; record the migration explicitly.
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute(
            "INSERT INTO schema_migrations(version, name, applied_at) VALUES (?, ?, ?)",
            (1, "001_initial_warehouse_schema", utcnow()),
        )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise


def _apply_v2(conn):
    """Additive migration: no table or data changes, safe to repeat."""
    with open(SCHEMA_V2_PATH, "r", encoding="utf-8") as fh:
        script = fh.read()
    conn.executescript(
        "BEGIN IMMEDIATE;\n" + script
        + "INSERT OR IGNORE INTO schema_migrations(version, name, applied_at)"
        + " VALUES (2, '002_immutable_documents', '%s');\nCOMMIT;" % utcnow())


def init_db(db_path):
    """Create the database file and v1 schema if needed. Idempotent."""
    directory = os.path.dirname(os.path.abspath(db_path))
    os.makedirs(directory, exist_ok=True)
    conn = connect(db_path)
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = FULL")
        row = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='schema_migrations'"
        ).fetchone()
        if row is None:
            _apply_schema(conn)
        else:
            have = conn.execute(
                "SELECT version FROM schema_migrations ORDER BY version DESC LIMIT 1"
            ).fetchone()
            if have is None:
                _apply_schema(conn)
            elif have["version"] > SCHEMA_VERSION:
                raise RuntimeError(
                    "Database schema version %s is newer than this application supports (%s)."
                    % (have["version"], SCHEMA_VERSION)
                )
        _apply_v2(conn)
    finally:
        conn.close()


def schema_version(db_path):
    conn = connect(db_path)
    try:
        row = conn.execute("SELECT MAX(version) AS v FROM schema_migrations").fetchone()
        return row["v"] if row else None
    finally:
        conn.close()


@contextmanager
def read_conn(db_path):
    conn = connect(db_path)
    try:
        yield conn
    finally:
        conn.close()


@contextmanager
def write_tx(db_path):
    """Serialized, all-or-nothing write transaction using BEGIN IMMEDIATE.

    BEGIN IMMEDIATE acquires SQLite's single RESERVED write lock before any read
    performed inside the block. Concurrent writers therefore queue on the busy
    timeout and observe each other's committed state; an exception rolls back
    every statement in the block.
    """
    conn = connect(db_path)
    started = False
    try:
        conn.execute("BEGIN IMMEDIATE")
        started = True
        yield conn
        conn.execute("COMMIT")
    except Exception:
        if started:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
        raise
    finally:
        conn.close()
