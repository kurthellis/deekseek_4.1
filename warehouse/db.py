"""SQLite connections, migrations and the single write transaction boundary."""
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

MIGRATIONS = Path(__file__).parent / "migrations"


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def connect(path, read_only: bool = False) -> sqlite3.Connection:
    # isolation_level=None: we issue BEGIN/COMMIT ourselves, nothing is implicit.
    conn = sqlite3.connect(str(path), timeout=15, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 15000")
    conn.execute("PRAGMA synchronous = FULL")
    if read_only:
        conn.execute("PRAGMA query_only = ON")
    return conn


def migrate(path) -> None:
    """Apply numbered migrations newer than PRAGMA user_version, each atomically."""
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = connect(path)
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        scripts = sorted(MIGRATIONS.glob("*.sql"))
        current = conn.execute("PRAGMA user_version").fetchone()[0]
        if current > len(scripts):
            raise RuntimeError(f"{path} was written by a newer version (schema {current}).")
        for number, script in enumerate(scripts, start=1):
            if number <= current:
                continue
            try:
                conn.executescript(
                    f"BEGIN IMMEDIATE;\n{script.read_text(encoding='utf-8')}\n"
                    f"PRAGMA user_version = {number};\nCOMMIT;")
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
    finally:
        conn.close()


@contextmanager
def write_transaction(conn: sqlite3.Connection):
    """BEGIN IMMEDIATE takes SQLite's single write lock before any read, so every
    check-then-act sequence inside is serialised across threads and processes."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


@contextmanager
def read_snapshot(path):
    """A query-only connection seeing one consistent snapshot."""
    conn = connect(path, read_only=True)
    try:
        conn.execute("BEGIN")
        yield conn
    finally:
        conn.close()
