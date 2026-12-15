"""Errors and input validation shared by the command handlers."""
import datetime

MAX_QTY = 1_000_000_000


class DomainError(Exception):
    """A rejected operation. Raising it rolls the whole transaction back."""
    status = 422


class NotFound(DomainError):
    status = 404


class Conflict(DomainError):
    status = 409


def integer(value, label, minimum=1, maximum=MAX_QTY) -> int:
    # bool is an int subclass and 2.5 must not be truncated: accept real integers only.
    if type(value) is not int:
        raise DomainError(f"{label} must be a whole number.")
    if value < minimum or value > maximum:
        raise DomainError(f"{label} must be between {minimum} and {maximum}.")
    return value


def text(value, label, required=True, limit=300) -> str:
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise DomainError(f"{label} must be text.")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise DomainError(f"{label} contains characters that cannot be stored.")
    value = value.strip()
    if required and not value:
        raise DomainError(f"{label} is required.")
    if len(value) > limit:
        raise DomainError(f"{label} is longer than {limit} characters.")
    return value


def date_or_none(value, label):
    if value in (None, ""):
        return None
    try:
        return datetime.date.fromisoformat(value).isoformat()
    except (TypeError, ValueError):
        raise DomainError(f"{label} must be a date (YYYY-MM-DD).")


def items(value, label):
    if not isinstance(value, list) or not value or not all(isinstance(v, dict) for v in value):
        raise DomainError(f"{label} must contain at least one line.")
    if len(value) > 500:
        raise DomainError(f"{label} has too many lines.")
    return value


def row(conn, table, ident, label):
    if ident is None:
        raise DomainError(f"Choose a {label.lower()}.")
    ident = integer(ident, label + " id", 1, 2**62)
    found = conn.execute(f"SELECT * FROM {table} WHERE id = ?", (ident,)).fetchone()
    if found is None:
        raise NotFound(f"{label} {ident} does not exist.")
    return found
