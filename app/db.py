"""SQLite connection management, schema migration and transaction helpers."""

import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP_DIR = os.path.dirname(os.path.abspath(__file__))
SCHEMA_PATH = os.path.join(APP_DIR, "schema.sql")
SCHEMA_VERSION = 2
BUSY_TIMEOUT_MS = 15000
MIGRATIONS = {
    2: ("002_immutable_posted_documents", "migrate_v2.sql"),
}
INITIAL_MIGRATION = (1, "001_initial_warehouse_schema")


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


def _record_migrations(conn, entries):
    conn.execute("BEGIN IMMEDIATE")
    try:
        for version, name in entries:
            conn.execute(
                "INSERT INTO schema_migrations(version, name, applied_at) VALUES (?, ?, ?)",
                (version, name, utcnow()),
            )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise


def _apply_schema(conn):
    with open(SCHEMA_PATH, "r", encoding="utf-8") as fh:
        script = fh.read()
    conn.executescript("BEGIN IMMEDIATE;\n" + script + "\nCOMMIT;")
    # executescript leaves autocommit mode; record all migrations included in schema.sql.
    entries = [INITIAL_MIGRATION] + [
        (version, name) for version, (name, _path) in sorted(MIGRATIONS.items())]
    _record_migrations(conn, entries)


def _apply_migrations(conn, current_version):
    """Apply forward-only SQL migrations to an existing database."""
    for version in sorted(MIGRATIONS):
        if version <= current_version:
            continue
        name, filename = MIGRATIONS[version]
        with open(os.path.join(APP_DIR, filename), "r", encoding="utf-8") as fh:
            script = fh.read()
        conn.executescript("BEGIN IMMEDIATE;\n" + script + "\nCOMMIT;")
        _record_migrations(conn, [(version, name)])


def init_db(db_path):
    """Create the database file and latest schema, or migrate older databases. Idempotent."""
    directory = os.path.dirname(os.path.abspath(db_path))
    os.makedirs(directory, exist_ok=True)
    conn = connect(db_path)
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = FULL")
        row = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='schema_migrations'"
        ).fetchone()
        have = None
        if row is not None:
            have = conn.execute(
                "SELECT version FROM schema_migrations ORDER BY version DESC LIMIT 1"
            ).fetchone()
        if row is None or have is None:
            _apply_schema(conn)
        elif have["version"] > SCHEMA_VERSION:
            raise RuntimeError(
                "Database schema version %s is newer than this application supports (%s)."
                % (have["version"], SCHEMA_VERSION)
            )
        elif have["version"] < SCHEMA_VERSION:
            _apply_migrations(conn, have["version"])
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
def read_tx(db_path):
    """Consistent read snapshot across multiple SELECTs (WAL) without blocking writers.

    Closing the connection rolls back the deferred read transaction.
    """
    conn = connect(db_path)
    try:
        conn.execute("BEGIN")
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
