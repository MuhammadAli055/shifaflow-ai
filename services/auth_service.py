"""
ShifaFlow AI - authentication and role verification.

Public functions
----------------
authenticate_user(email, password) -> dict | None      (contract signature)
get_user_by_id(user_id) -> dict | None
verify_role(user_id, required_role) -> dict             (standard result dict)
is_reception(user_id) -> bool
hash_password(plain) -> str
verify_password(plain, password_hash) -> bool

Design notes
------------
* Passwords are hashed with bcrypt (random salt, cost ``BCRYPT_ROUNDS``).
* Login returns ``None`` for any invalid credentials; it raises
  ``database.connection.DatabaseError`` if the database fails, so callers can
  distinguish "wrong password" from "service down".
* Role checks always re-read the role from the database using the supplied
  ``user_id``. Never trust a role or id from the UI, a chat message, or the AI.
* The password hash is never returned from any function here.
"""
from __future__ import annotations

import uuid
from typing import Any

import bcrypt

from database.connection import fetch_one
from utils.constants import (
    BCRYPT_ROUNDS,
    ERR_UNAUTHORIZED,
    ROLE_RECEPTION,
    VALID_ROLES,
)

_dummy_hash: str | None = None  # lazily created; used to equalize login timing


# --- Password hashing -------------------------------------------------------
def hash_password(plain: str) -> str:
    """Return a bcrypt hash (str) for ``plain``. Raises ValueError for empty or >72-byte input."""
    if not isinstance(plain, str) or not plain:
        raise ValueError("Password must be a non-empty string.")
    raw = plain.encode("utf-8")
    if len(raw) > 72:
        raise ValueError("Password must be at most 72 bytes (bcrypt limit).")
    return bcrypt.hashpw(raw, bcrypt.gensalt(rounds=BCRYPT_ROUNDS)).decode("ascii")


def verify_password(plain: str, password_hash: str) -> bool:
    """Return True if ``plain`` matches ``password_hash``. Never raises for bad input."""
    if not isinstance(plain, str) or not isinstance(password_hash, str) or not plain:
        return False
    try:
        return bcrypt.checkpw(plain.encode("utf-8"), password_hash.encode("ascii"))
    except (ValueError, TypeError, UnicodeEncodeError):
        return False


def _get_dummy_hash() -> str:
    global _dummy_hash
    if _dummy_hash is None:
        _dummy_hash = hash_password("not-a-real-password")
    return _dummy_hash


# --- Helpers ----------------------------------------------------------------
def _is_valid_uuid(value: Any) -> bool:
    try:
        uuid.UUID(str(value))
        return True
    except (ValueError, AttributeError, TypeError):
        return False


def _public_user(row: dict) -> dict:
    """Build the contract user dict (no password hash)."""
    return {
        "id": str(row["id"]),
        "name": row["name"],
        "email": row["email"],
        "role": row["role"],
    }


def _result(success: bool, message: str, data: Any = None, error_code: str | None = None) -> dict:
    """Standard contract result dict (contract section 11)."""
    return {"success": success, "message": message, "data": data, "error_code": error_code}


# --- Public API -------------------------------------------------------------
def authenticate_user(email: str, password: str) -> dict | None:
    """
    Verify login credentials.

    Returns ``{"id", "name", "email", "role"}`` on success, or ``None`` for
    invalid credentials. Raises ``DatabaseError`` if the database is unavailable.
    """
    if not isinstance(email, str) or not isinstance(password, str):
        return None
    email = email.strip().lower()
    if not email or not password:
        return None

    row = fetch_one(
        "SELECT id, name, email, password_hash, role FROM users WHERE email = %s",
        (email,),
    )
    if row is None:
        verify_password(password, _get_dummy_hash())  # keep timing similar for unknown emails
        return None
    if not verify_password(password, row["password_hash"]):
        return None
    return _public_user(row)


def get_user_by_id(user_id: str) -> dict | None:
    """Return ``{"id", "name", "email", "role"}`` for a user id, or None if unknown/invalid."""
    if not _is_valid_uuid(user_id):
        return None
    row = fetch_one(
        "SELECT id, name, email, role FROM users WHERE id = %s",
        (str(user_id),),
    )
    return _public_user(row) if row else None


def verify_role(user_id: str, required_role: str) -> dict:
    """
    Check, against the database, that ``user_id`` belongs to a user with ``required_role``.

    Returns a standard result dict:
      success -> {"success": True, "message": "...", "data": <user dict>, "error_code": None}
      failure -> {"success": False, "message": "...", "data": None, "error_code": "UNAUTHORIZED"}
    Raises ValueError if ``required_role`` is not a valid role (programming error) and
    ``DatabaseError`` if the database fails.
    """
    if required_role not in VALID_ROLES:
        raise ValueError(f"Unknown role: {required_role!r}")
    user = get_user_by_id(user_id)
    if user is None or user["role"] != required_role:
        return _result(False, "You do not have permission to perform this action.", None, ERR_UNAUTHORIZED)
    return _result(True, "Authorized.", user, None)


def is_reception(user_id: str) -> bool:
    """True only if ``user_id`` exists and has the RECEPTION role."""
    return bool(verify_role(user_id, ROLE_RECEPTION)["success"])
