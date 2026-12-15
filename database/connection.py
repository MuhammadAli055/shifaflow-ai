"""
ShifaFlow AI - PostgreSQL (Supabase) connection layer.

The single place that opens database connections. Everything here is
server-side only; credentials come from ``config`` and are never logged.

Behaviour other modules can rely on
-----------------------------------
* UUID columns come back as plain ``str`` (not ``uuid.UUID``).
* ``timestamptz`` columns come back as timezone-aware ``datetime`` objects
  (UTC). Convert for display with ``config.CLINIC_TZ``.
* Rows are ``dict``s keyed by column name.
* All failures of the database layer raise ``DatabaseError`` with a message
  that is safe to show to a user. Check ``is_slot_conflict(exc)`` to detect a
  double-booking race (violation of ``unique_active_doctor_slot``).
* Use only parameterized SQL: ``fetch_one("... WHERE id = %s", (user_id,))``.

Typical multi-statement transaction
-----------------------------------
    from database.connection import get_connection, DatabaseError, is_slot_conflict

    try:
        with get_connection() as conn:        # commits on success, rolls back on error
            with conn.cursor() as cur:
                cur.execute("UPDATE appointments SET start_time = %s WHERE id = %s", (t, appt_id))
                cur.execute("INSERT INTO change_logs (...) VALUES (...)", (...))
    except DatabaseError as exc:
        if is_slot_conflict(exc):
            ...  # slot was taken: return SLOT_UNAVAILABLE and offer alternatives
        else:
            ...  # return DATABASE_ERROR with exc.message
"""
from __future__ import annotations

import logging
from contextlib import contextmanager
from typing import Any, Iterator, Mapping, Sequence

import psycopg
from psycopg.rows import dict_row
from psycopg.types.string import TextLoader

import config
from utils.constants import ERR_DATABASE_ERROR, SLOT_UNIQUE_INDEX

logger = logging.getLogger(__name__)

Params = Sequence[Any] | Mapping[str, Any] | None

CONNECT_TIMEOUT_SECONDS = 10
UNIQUE_VIOLATION_SQLSTATE = "23505"


class DatabaseError(Exception):
    """
    A database failure with a user-safe message.

    ``str(exc)`` / ``exc.message`` never contain SQL, hostnames or credentials.
    The original exception is available as ``exc.__cause__`` for server logs.
    """

    error_code = ERR_DATABASE_ERROR

    def __init__(
        self,
        message: str = "A database error occurred. Please try again.",
        *,
        sqlstate: str | None = None,
        constraint: str | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.sqlstate = sqlstate
        self.constraint = constraint


def _wrap(exc: psycopg.Error) -> DatabaseError:
    """Convert a psycopg error into a DatabaseError without leaking internals."""
    sqlstate = getattr(exc, "sqlstate", None)
    constraint = None
    diag = getattr(exc, "diag", None)
    if diag is not None:
        constraint = getattr(diag, "constraint_name", None)
    logger.error("Database error: %s (sqlstate=%s)", type(exc).__name__, sqlstate)
    if isinstance(exc, psycopg.OperationalError):
        message = "The database is temporarily unavailable. Please try again."
    else:
        message = "A database error occurred. Please try again."
    err = DatabaseError(message, sqlstate=sqlstate, constraint=constraint)
    err.__cause__ = exc
    return err


@contextmanager
def get_connection() -> Iterator[psycopg.Connection]:
    """
    Open a connection and run the ``with`` body as ONE transaction.

    Commits when the body finishes normally, rolls back if it raises, and always
    closes the connection. psycopg errors raised in the body (or while
    connecting/committing) are re-raised as ``DatabaseError``; any other
    exception propagates unchanged after the rollback.
    """
    try:
        url = config.require_database_url()
    except config.ConfigurationError as exc:
        logger.error("Database is not configured.")
        raise DatabaseError("The database is not configured.") from exc

    try:
        conn = psycopg.connect(
            url,
            row_factory=dict_row,
            connect_timeout=CONNECT_TIMEOUT_SECONDS,
            prepare_threshold=None,  # required for Supabase's pgbouncer-style poolers
        )
    except psycopg.Error as exc:
        raise _wrap(exc) from exc

    try:
        # Return UUIDs as str so ids are JSON/session-state friendly everywhere.
        conn.adapters.register_loader("uuid", TextLoader)
        yield conn
        conn.commit()
    except psycopg.Error as exc:
        _safe_rollback(conn)
        raise _wrap(exc) from exc
    except BaseException:
        _safe_rollback(conn)
        raise
    finally:
        try:
            conn.close()
        except psycopg.Error:  # pragma: no cover
            pass


def _safe_rollback(conn: psycopg.Connection) -> None:
    try:
        conn.rollback()
    except psycopg.Error:  # connection may already be broken
        pass


def fetch_all(query: str, params: Params = None) -> list[dict]:
    """Run a SELECT (or INSERT/UPDATE ... RETURNING) and return all rows as dicts."""
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(query, params)
            return cur.fetchall()


def fetch_one(query: str, params: Params = None) -> dict | None:
    """Run a query and return the first row as a dict, or None if there is none."""
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(query, params)
            return cur.fetchone()


def execute(query: str, params: Params = None) -> int:
    """Run a statement that returns no rows and report how many rows it affected."""
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(query, params)
            return cur.rowcount


def is_slot_conflict(exc: BaseException) -> bool:
    """
    True if ``exc`` is a violation of the double-booking index
    (``unique_active_doctor_slot``). Accepts a DatabaseError or a raw psycopg error.
    """
    if isinstance(exc, DatabaseError):
        return exc.sqlstate == UNIQUE_VIOLATION_SQLSTATE and exc.constraint == SLOT_UNIQUE_INDEX
    if isinstance(exc, psycopg.errors.UniqueViolation):
        return getattr(exc.diag, "constraint_name", None) == SLOT_UNIQUE_INDEX
    return False


def check_connection() -> bool:
    """Return True if the database is reachable. Never raises."""
    try:
        row = fetch_one("SELECT 1 AS ok")
        return bool(row and row["ok"] == 1)
    except Exception:
        return False
