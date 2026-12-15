"""
ShifaFlow AI - shared helpers (standard results, ids, clinic-time formatting).

Pure helpers: no database access. Used by services/scheduling.py and
services/appointment_service.py; other modules may import them too.

Standard result (MASTER ENGINEERING CONTRACT section 11)
--------------------------------------------------------
    success_result("Done.", {...})  -> {"success": True,  "message": "Done.", "data": {...}, "error_code": None}
    failure_result("Nope.", "CODE") -> {"success": False, "message": "Nope.", "data": None,  "error_code": "CODE"}

Time handling
-------------
* A naive datetime is interpreted as clinic-local time (``config.CLINIC_TZ``).
* An aware datetime is converted to clinic time.
* Display strings never depend on the machine's locale or OS (no ``%-I``).
"""
from __future__ import annotations

import uuid
from datetime import date, datetime, time
from typing import Any

import config
from utils.constants import WEEKDAY_NAMES

MONTH_NAMES = (
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
)


# --- Standard results -------------------------------------------------------
def success_result(message: str, data: Any = None) -> dict:
    """Standard success result. ``data`` defaults to an empty dict."""
    return {"success": True, "message": message, "data": {} if data is None else data, "error_code": None}


def failure_result(message: str, error_code: str) -> dict:
    """Standard failure result. ``data`` is always None."""
    return {"success": False, "message": message, "data": None, "error_code": error_code}


# --- Identifiers ------------------------------------------------------------
def normalize_uuid(value: Any) -> str | None:
    """Return the canonical lowercase UUID string, or None if ``value`` is not a valid UUID."""
    if value is None or isinstance(value, bool):
        return None
    try:
        return str(uuid.UUID(str(value)))
    except (ValueError, AttributeError, TypeError):
        return None


# --- Clinic time ------------------------------------------------------------
def to_clinic_time(value: datetime) -> datetime:
    """Return ``value`` as an aware datetime in the clinic timezone (naive = clinic-local)."""
    if value.tzinfo is None or value.tzinfo.utcoffset(value) is None:
        return value.replace(tzinfo=config.CLINIC_TZ)
    return value.astimezone(config.CLINIC_TZ)


def as_clinic_date(value: Any) -> date | None:
    """Convert a date or datetime to a clinic-local ``date``; None for anything else."""
    if isinstance(value, datetime):
        return to_clinic_time(value).date()
    if isinstance(value, date):
        return value
    return None


def clinic_midnight(day: date) -> datetime:
    """Aware datetime for 00:00 of ``day`` in the clinic timezone."""
    return datetime.combine(day, time.min, tzinfo=config.CLINIC_TZ)


# --- Patient-facing formatting ----------------------------------------------
def format_time(value: datetime | time) -> str:
    """'10:00 AM' / '1:30 PM' (12-hour clock, no leading zero on the hour)."""
    hour, minute = value.hour, value.minute
    suffix = "AM" if hour < 12 else "PM"
    return f"{hour % 12 or 12}:{minute:02d} {suffix}"


def format_date(value: date | datetime) -> str:
    """'Thursday, 17 December 2026'."""
    if isinstance(value, datetime):
        value = to_clinic_time(value).date()
    return f"{WEEKDAY_NAMES[value.weekday()]}, {value.day} {MONTH_NAMES[value.month - 1]} {value.year}"


def format_full_datetime(value: datetime) -> str:
    """'Thursday, 17 December 2026 at 11:00 AM' (clinic time)."""
    local = to_clinic_time(value)
    return f"{format_date(local)} at {format_time(local)}"
