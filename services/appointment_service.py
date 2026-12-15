"""
ShifaFlow AI - appointment operations: proposals, confirmation, rejection and reception views.

Golden rule (contract sections 4 and 13): the AI never changes an appointment.
``propose_*`` only store a PENDING proposal. ``confirm_proposal`` is the ONLY function
that books, moves or cancels an appointment, and it revalidates everything inside the
database transaction that performs the change.

Public functions (MASTER ENGINEERING CONTRACT section 10)
---------------------------------------------------------
Return the standard result dict {success, message, data, error_code}; failure => data=None:
    propose_booking(user_id, doctor_id, requested_start, reason=None)
    propose_reschedule(user_id, appointment_id, new_start)
    propose_cancel(user_id, appointment_id)
    confirm_proposal(user_id, proposal_id)
    reject_proposal(user_id, proposal_id)
    reset_demo_data(user_id)                        (RECEPTION only)
Return plain lists, as the contract signatures say:
    get_my_appointments(user_id) -> list[dict]
    get_all_appointments(doctor_id=None, requested_date=None, *, user_id=None) -> list[dict]
    get_change_history(*, user_id=None) -> list[dict]
Re-exported from scheduling for convenience:
    list_doctors(), get_available_slots(doctor_id, requested_date, exclude_appointment_id=None)

NOT in the contract (needs coordinator approval, see handover):
    * ``user_id`` keyword on get_all_appointments / get_change_history - the contract requires
      reception-only authorization in the backend but gave these two functions no user.
      Without a RECEPTION user_id they raise PermissionError (fail closed).
    * get_pending_proposal(user_id) - lets the UI restore a confirmation card after a refresh.

Error handling
--------------
Functions returning a result dict never raise for database failures: they return
``DATABASE_ERROR`` with a user-safe message. The three list functions follow the contract's
``list[dict]`` signature, so a database failure raises ``DatabaseError`` (safe ``.message``),
and a non-reception caller of the reception-only lists raises ``PermissionError``.

Proposal dict (data of propose_*, reject_proposal, get_pending_proposal)
------------------------------------------------------------------------
proposal_id, action (BOOK|RESCHEDULE|CANCEL), appointment_id (None for BOOK), doctor_id,
doctor_name, speciality, full_date_time ("Thursday, 17 December 2026 at 11:00 AM": the
appointment slot after the change; for CANCEL, the slot being cancelled), old_full_date_time
(None for BOOK), old_start / new_start (aware clinic-time datetimes or None), reason,
status, created_at.
"""
from __future__ import annotations

import logging
from datetime import date, datetime, timedelta
from functools import wraps
from typing import Any, Callable

import psycopg

from database.connection import DatabaseError, fetch_all, get_connection, is_slot_conflict
from database.seed import restore_demo_data
from services.auth_service import verify_role
from services.scheduling import (  # list_doctors / get_available_slots are re-exported, see __all__
    clinic_today,
    get_available_slots,
    list_doctors,
    validate_slot,
)
from utils.constants import (
    APPOINTMENT_MINUTES,
    CHANGE_BOOKED,
    CHANGE_CANCELLED,
    CHANGE_RESCHEDULED,
    ERR_APPOINTMENT_NOT_FOUND,
    ERR_DATABASE_ERROR,
    ERR_DATE_IN_PAST,
    ERR_PROPOSAL_EXPIRED,
    ERR_PROPOSAL_NOT_FOUND,
    ERR_SLOT_UNAVAILABLE,
    ERR_VALIDATION_ERROR,
    PROPOSAL_ACTION_BOOK,
    PROPOSAL_ACTION_CANCEL,
    PROPOSAL_ACTION_RESCHEDULE,
    PROPOSAL_CONFIRMED,
    PROPOSAL_EXPIRED,
    PROPOSAL_PENDING,
    PROPOSAL_REJECTED,
    ROLE_PATIENT,
    ROLE_RECEPTION,
    STATUS_BOOKED,
    STATUS_CANCELLED,
)
from utils.helpers import (
    as_clinic_date,
    clinic_midnight,
    failure_result,
    format_full_datetime,
    format_time,
    normalize_uuid,
    success_result,
    to_clinic_time,
)

logger = logging.getLogger(__name__)

__all__ = [
    "list_doctors",
    "get_available_slots",
    "get_my_appointments",
    "propose_booking",
    "propose_reschedule",
    "propose_cancel",
    "confirm_proposal",
    "reject_proposal",
    "get_pending_proposal",
    "get_all_appointments",
    "get_change_history",
    "reset_demo_data",
    "PROPOSAL_TTL_MINUTES",
]

PROPOSAL_TTL_MINUTES = 60   # a pending proposal can no longer be confirmed after this long
MAX_REASON_LENGTH = 500

_APPOINTMENT_SELECT = """
SELECT a.id, a.patient_id, u.name AS patient_name, a.doctor_id, d.name AS doctor_name,
       d.speciality, a.start_time, a.status, a.reason, a.created_at, a.updated_at
FROM appointments a
JOIN users u ON u.id = a.patient_id
JOIN doctors d ON d.id = a.doctor_id
"""

_PROPOSAL_SELECT = """
SELECT p.id, p.patient_id, p.appointment_id, p.action, p.old_start, p.new_start, p.status,
       p.created_at, p.reason,
       COALESCE(p.doctor_id, a.doctor_id) AS doctor_id,
       d.name AS doctor_name, d.speciality,
       (p.created_at < now() - make_interval(mins => %(ttl)s)) AS timed_out
FROM pending_proposals p
LEFT JOIN appointments a ON a.id = p.appointment_id
LEFT JOIN doctors d ON d.id = COALESCE(p.doctor_id, a.doctor_id)
"""


# --- Plumbing ---------------------------------------------------------------
def _db_guard(func: Callable[..., dict]) -> Callable[..., dict]:
    """Turn a DatabaseError (user-safe message) into a standard DATABASE_ERROR result."""

    @wraps(func)
    def wrapper(*args: Any, **kwargs: Any) -> dict:
        try:
            return func(*args, **kwargs)
        except DatabaseError as exc:
            return failure_result(exc.message, ERR_DATABASE_ERROR)

    return wrapper


def _require_patient(user_id: Any) -> dict:
    """verify_role(PATIENT): success => data is the user dict; failure => UNAUTHORIZED result."""
    return verify_role(user_id, ROLE_PATIENT)


def _require_reception(user_id: Any) -> None:
    """Raise PermissionError unless ``user_id`` is a RECEPTION user (list functions only)."""
    check = verify_role(user_id, ROLE_RECEPTION)
    if not check["success"]:
        raise PermissionError(check["message"])


def _clean_reason(reason: Any) -> tuple[str | None, dict | None]:
    if reason is None:
        return None, None
    if not isinstance(reason, str):
        return None, failure_result("The appointment reason must be text.", ERR_VALIDATION_ERROR)
    cleaned = reason.strip()[:MAX_REASON_LENGTH]
    return (cleaned or None), None


def _display(value: datetime | None) -> str | None:
    return format_full_datetime(value) if value is not None else None


def _appointment_dict(row: dict) -> dict:
    start = to_clinic_time(row["start_time"])
    return {
        "id": row["id"],
        "patient_id": row["patient_id"],
        "patient_name": row["patient_name"],
        "doctor_id": row["doctor_id"],
        "doctor_name": row["doctor_name"],
        "speciality": row["speciality"],
        "start_time": start,
        "end_time": start + timedelta(minutes=APPOINTMENT_MINUTES),
        "date": start.date(),
        "time_display": format_time(start),
        "full_date_time": format_full_datetime(start),
        "status": row["status"],
        "reason": row["reason"],
        "created_at": to_clinic_time(row["created_at"]),
        "updated_at": to_clinic_time(row["updated_at"]),
    }


def _proposal_dict(row: dict) -> dict:
    old_start = to_clinic_time(row["old_start"]) if row["old_start"] else None
    new_start = to_clinic_time(row["new_start"]) if row["new_start"] else None
    shown = new_start if row["action"] != PROPOSAL_ACTION_CANCEL else old_start
    return {
        "proposal_id": row["id"],
        "action": row["action"],
        "appointment_id": row["appointment_id"],
        "doctor_id": row["doctor_id"],
        "doctor_name": row["doctor_name"],
        "speciality": row["speciality"],
        "full_date_time": _display(shown),
        "old_full_date_time": _display(old_start),
        "old_start": old_start,
        "new_start": new_start,
        "reason": row["reason"],
        "status": row["status"],
        "created_at": to_clinic_time(row["created_at"]),
    }


def _load_proposal(cur: Any, proposal_id: str, *, for_update: bool = False) -> dict | None:
    sql = _PROPOSAL_SELECT + " WHERE p.id = %(id)s" + (" FOR UPDATE OF p" if for_update else "")
    cur.execute(sql, {"ttl": PROPOSAL_TTL_MINUTES, "id": proposal_id})
    return cur.fetchone()


def _load_appointment(cur: Any, appointment_id: str, *, patient_id: str | None = None, for_update: bool = False) -> dict | None:
    sql = _APPOINTMENT_SELECT + " WHERE a.id = %s"
    params: list[Any] = [appointment_id]
    if patient_id is not None:
        sql += " AND a.patient_id = %s"
        params.append(patient_id)
    if for_update:
        sql += " FOR UPDATE OF a"
    cur.execute(sql, params)
    return cur.fetchone()


def _insert_proposal(
    cur: Any,
    *,
    patient_id: str,
    action: str,
    appointment_id: str | None,
    old_start: datetime | None,
    new_start: datetime | None,
    doctor_id: str | None,
    reason: str | None,
) -> str:
    """Store a PENDING proposal, superseding any earlier pending one of the same patient."""
    cur.execute(
        "UPDATE pending_proposals SET status = %s WHERE patient_id = %s AND status = %s",
        (PROPOSAL_EXPIRED, patient_id, PROPOSAL_PENDING),
    )
    cur.execute(
        """
        INSERT INTO pending_proposals
            (patient_id, appointment_id, action, old_start, new_start, status, doctor_id, reason)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
        RETURNING id
        """,
        (patient_id, appointment_id, action, old_start, new_start, PROPOSAL_PENDING, doctor_id, reason),
    )
    return cur.fetchone()["id"]


def _log_change(
    cur: Any, appointment_id: str, action: str, old_start: datetime | None, new_start: datetime | None, user_id: str
) -> None:
    cur.execute(
        "INSERT INTO change_logs (appointment_id, action, old_start, new_start, changed_by) "
        "VALUES (%s, %s, %s, %s, %s)",
        (appointment_id, action, old_start, new_start, user_id),
    )


def _set_proposal_status(cur: Any, proposal_id: str, status: str) -> None:
    cur.execute("UPDATE pending_proposals SET status = %s WHERE id = %s", (status, proposal_id))


def _expire_and_fail(cur: Any, proposal_id: str, failure: dict) -> dict:
    """The proposal can no longer succeed: mark it EXPIRED (committed with the transaction)."""
    cur.execute(
        "UPDATE pending_proposals SET status = %s WHERE id = %s AND status = %s",
        (PROPOSAL_EXPIRED, proposal_id, PROPOSAL_PENDING),
    )
    return failure


# --- Proposals (never change appointments) -----------------------------------
@_db_guard
def propose_booking(
    user_id: str,
    doctor_id: str,
    requested_start: datetime,
    reason: str | None = None,
) -> dict:
    """
    Validate a new booking against the doctor's schedule and the database, then store a
    PENDING proposal. No appointment is created. data = proposal dict.
    """
    auth = _require_patient(user_id)
    if not auth["success"]:
        return auth
    patient = auth["data"]
    cleaned_reason, error = _clean_reason(reason)
    if error:
        return error

    with get_connection() as conn:
        with conn.cursor() as cur:
            check = validate_slot(doctor_id, requested_start, cur=cur)
            if not check["success"]:
                return check
            doctor, start = check["data"]["doctor"], check["data"]["start_time"]
            proposal_id = _insert_proposal(
                cur,
                patient_id=patient["id"],
                action=PROPOSAL_ACTION_BOOK,
                appointment_id=None,
                old_start=None,
                new_start=start,
                doctor_id=doctor["id"],
                reason=cleaned_reason,
            )
            proposal = _proposal_dict(_load_proposal(cur, proposal_id))
    return success_result(
        f"Appointment proposal created: {proposal['doctor_name']} on {proposal['full_date_time']}. "
        "Nothing is booked until you confirm.",
        proposal,
    )


@_db_guard
def propose_reschedule(user_id: str, appointment_id: str, new_start: datetime) -> dict:
    """
    Validate moving one of the patient's own appointments to ``new_start`` (same doctor) and
    store a PENDING proposal. The appointment is not changed. data = proposal dict.
    """
    auth = _require_patient(user_id)
    if not auth["success"]:
        return auth
    patient = auth["data"]
    appt_key = normalize_uuid(appointment_id)
    if appt_key is None:
        return failure_result("That appointment could not be found.", ERR_APPOINTMENT_NOT_FOUND)
    if not isinstance(new_start, datetime):
        return failure_result("Please provide a valid new date and time.", ERR_VALIDATION_ERROR)

    with get_connection() as conn:
        with conn.cursor() as cur:
            appt = _load_appointment(cur, appt_key, patient_id=patient["id"])
            if appt is None or appt["status"] != STATUS_BOOKED:
                return failure_result("That appointment could not be found.", ERR_APPOINTMENT_NOT_FOUND)
            old_start = to_clinic_time(appt["start_time"])
            if old_start.date() < clinic_today():
                return failure_result("That appointment has already passed and cannot be changed.", ERR_DATE_IN_PAST)
            if to_clinic_time(new_start) == old_start:
                return failure_result(
                    f"Your appointment is already at {format_full_datetime(old_start)}.", ERR_VALIDATION_ERROR
                )
            check = validate_slot(appt["doctor_id"], new_start, exclude_appointment_id=appt["id"], cur=cur)
            if not check["success"]:
                return check
            proposal_id = _insert_proposal(
                cur,
                patient_id=patient["id"],
                action=PROPOSAL_ACTION_RESCHEDULE,
                appointment_id=appt["id"],
                old_start=appt["start_time"],
                new_start=check["data"]["start_time"],
                doctor_id=None,  # derived from the appointment (schema: NULL for RESCHEDULE / CANCEL)
                reason=None,
            )
            proposal = _proposal_dict(_load_proposal(cur, proposal_id))
    return success_result(
        f"Reschedule proposal created: {proposal['doctor_name']}, from {proposal['old_full_date_time']} "
        f"to {proposal['full_date_time']}. Your appointment does not change until you confirm.",
        proposal,
    )


@_db_guard
def propose_cancel(user_id: str, appointment_id: str) -> dict:
    """Store a PENDING proposal to cancel one of the patient's own appointments. data = proposal dict."""
    auth = _require_patient(user_id)
    if not auth["success"]:
        return auth
    patient = auth["data"]
    appt_key = normalize_uuid(appointment_id)
    if appt_key is None:
        return failure_result("That appointment could not be found.", ERR_APPOINTMENT_NOT_FOUND)

    with get_connection() as conn:
        with conn.cursor() as cur:
            appt = _load_appointment(cur, appt_key, patient_id=patient["id"])
            if appt is None or appt["status"] != STATUS_BOOKED:
                return failure_result("That appointment could not be found.", ERR_APPOINTMENT_NOT_FOUND)
            if to_clinic_time(appt["start_time"]).date() < clinic_today():
                return failure_result("That appointment has already passed and cannot be cancelled.", ERR_DATE_IN_PAST)
            proposal_id = _insert_proposal(
                cur,
                patient_id=patient["id"],
                action=PROPOSAL_ACTION_CANCEL,
                appointment_id=appt["id"],
                old_start=appt["start_time"],
                new_start=None,
                doctor_id=None,
                reason=None,
            )
            proposal = _proposal_dict(_load_proposal(cur, proposal_id))
    return success_result(
        f"Cancellation proposal created: {proposal['doctor_name']} on {proposal['full_date_time']}. "
        "Your appointment is not cancelled until you confirm.",
        proposal,
    )


# --- Confirmation (the only mutation path) -----------------------------------
@_db_guard
def confirm_proposal(user_id: str, proposal_id: str) -> dict:
    """
    Execute a PENDING proposal belonging to the patient, in ONE transaction:
    lock the proposal, re-check ownership/status/age, revalidate the schedule and slot
    availability, change the appointment, write the change log, mark the proposal CONFIRMED.

    Safe to call twice: the second call fails (VALIDATION_ERROR) and changes nothing.
    If the slot was taken in the meantime the result is SLOT_UNAVAILABLE with real
    alternatives in the message, the appointment is untouched and the proposal is EXPIRED.
    data on success = {"action", "proposal", "appointment"}.
    """
    auth = _require_patient(user_id)
    if not auth["success"]:
        return auth
    patient = auth["data"]
    proposal_key = normalize_uuid(proposal_id)
    if proposal_key is None:
        return failure_result("That proposal could not be found.", ERR_PROPOSAL_NOT_FOUND)

    with get_connection() as conn:
        with conn.cursor() as cur:
            prop = _load_proposal(cur, proposal_key, for_update=True)
            if prop is None or prop["patient_id"] != patient["id"]:
                return failure_result("That proposal could not be found.", ERR_PROPOSAL_NOT_FOUND)

            if prop["status"] == PROPOSAL_CONFIRMED:
                return failure_result("This proposal has already been confirmed.", ERR_VALIDATION_ERROR)
            if prop["status"] == PROPOSAL_REJECTED:
                return failure_result("This proposal was declined and can no longer be confirmed.", ERR_VALIDATION_ERROR)
            if prop["status"] == PROPOSAL_EXPIRED:
                return failure_result(
                    "This proposal has expired. Please make a new request.", ERR_PROPOSAL_EXPIRED
                )
            if prop["timed_out"]:
                return _expire_and_fail(
                    cur,
                    prop["id"],
                    failure_result("This proposal has expired. Please make a new request.", ERR_PROPOSAL_EXPIRED),
                )

            if prop["action"] == PROPOSAL_ACTION_BOOK:
                return _confirm_book(conn, cur, patient, prop)
            if prop["action"] == PROPOSAL_ACTION_RESCHEDULE:
                return _confirm_reschedule(conn, cur, patient, prop)
            if prop["action"] == PROPOSAL_ACTION_CANCEL:
                return _confirm_cancel(cur, patient, prop)
            return failure_result("This proposal cannot be processed.", ERR_VALIDATION_ERROR)


def _slot_taken_failure(cur: Any, doctor_id: str, start: datetime, exclude: str | None = None) -> dict:
    """Re-run validation after losing a race to obtain the standard SLOT_UNAVAILABLE failure."""
    check = validate_slot(doctor_id, start, exclude_appointment_id=exclude, cur=cur)
    if check["success"]:  # should not happen; fail safe rather than pretend
        return failure_result("That slot is no longer available. Please choose another time.", ERR_SLOT_UNAVAILABLE)
    return check


def _confirmed(cur: Any, prop: dict, appointment_id: str, message: str) -> dict:
    _set_proposal_status(cur, prop["id"], PROPOSAL_CONFIRMED)
    appointment = _appointment_dict(_load_appointment(cur, appointment_id))
    proposal = _proposal_dict(_load_proposal(cur, prop["id"]))
    return success_result(message, {"action": prop["action"], "proposal": proposal, "appointment": appointment})


def _confirm_book(conn: Any, cur: Any, patient: dict, prop: dict) -> dict:
    check = validate_slot(prop["doctor_id"], prop["new_start"], cur=cur)
    if not check["success"]:
        return _expire_and_fail(cur, prop["id"], check)
    start = check["data"]["start_time"]
    try:
        with conn.transaction():  # savepoint: a unique violation must not abort the whole transaction
            cur.execute(
                "INSERT INTO appointments (patient_id, doctor_id, start_time, status, reason) "
                "VALUES (%s, %s, %s, %s, %s) RETURNING id",
                (patient["id"], prop["doctor_id"], start, STATUS_BOOKED, prop["reason"]),
            )
            appointment_id = cur.fetchone()["id"]
    except psycopg.errors.UniqueViolation as exc:
        if not is_slot_conflict(exc):
            raise
        return _expire_and_fail(cur, prop["id"], _slot_taken_failure(cur, prop["doctor_id"], start))
    _log_change(cur, appointment_id, CHANGE_BOOKED, None, start, patient["id"])
    return _confirmed(
        cur,
        prop,
        appointment_id,
        f"Your appointment with {prop['doctor_name']} is confirmed for {format_full_datetime(start)}.",
    )


def _confirm_reschedule(conn: Any, cur: Any, patient: dict, prop: dict) -> dict:
    appt = (
        _load_appointment(cur, prop["appointment_id"], patient_id=patient["id"], for_update=True)
        if prop["appointment_id"]
        else None
    )
    if appt is None or appt["status"] != STATUS_BOOKED:
        return _expire_and_fail(
            cur,
            prop["id"],
            failure_result("That appointment no longer exists or has been cancelled.", ERR_APPOINTMENT_NOT_FOUND),
        )
    if appt["start_time"] != prop["old_start"]:
        return _expire_and_fail(
            cur,
            prop["id"],
            failure_result(
                "Your appointment has changed since this proposal was made. Please make a new request.",
                ERR_PROPOSAL_EXPIRED,
            ),
        )
    check = validate_slot(appt["doctor_id"], prop["new_start"], exclude_appointment_id=appt["id"], cur=cur)
    if not check["success"]:
        return _expire_and_fail(cur, prop["id"], check)
    new_start = check["data"]["start_time"]
    try:
        with conn.transaction():
            cur.execute(
                "UPDATE appointments SET start_time = %s WHERE id = %s AND status = %s",
                (new_start, appt["id"], STATUS_BOOKED),
            )
    except psycopg.errors.UniqueViolation as exc:
        if not is_slot_conflict(exc):
            raise
        return _expire_and_fail(
            cur, prop["id"], _slot_taken_failure(cur, appt["doctor_id"], new_start, appt["id"])
        )
    _log_change(cur, appt["id"], CHANGE_RESCHEDULED, appt["start_time"], new_start, patient["id"])
    return _confirmed(
        cur,
        prop,
        appt["id"],
        f"Your appointment with {appt['doctor_name']} has been moved from "
        f"{format_full_datetime(appt['start_time'])} to {format_full_datetime(new_start)}.",
    )


def _confirm_cancel(cur: Any, patient: dict, prop: dict) -> dict:
    appt = (
        _load_appointment(cur, prop["appointment_id"], patient_id=patient["id"], for_update=True)
        if prop["appointment_id"]
        else None
    )
    if appt is None or appt["status"] != STATUS_BOOKED:
        return _expire_and_fail(
            cur,
            prop["id"],
            failure_result("That appointment no longer exists or has already been cancelled.", ERR_APPOINTMENT_NOT_FOUND),
        )
    cur.execute("UPDATE appointments SET status = %s WHERE id = %s", (STATUS_CANCELLED, appt["id"]))
    _log_change(cur, appt["id"], CHANGE_CANCELLED, appt["start_time"], None, patient["id"])
    return _confirmed(
        cur,
        prop,
        appt["id"],
        f"Your appointment with {appt['doctor_name']} on {format_full_datetime(appt['start_time'])} has been cancelled.",
    )


@_db_guard
def reject_proposal(user_id: str, proposal_id: str) -> dict:
    """Decline a PENDING proposal of the patient. Appointments are never touched. data = proposal dict."""
    auth = _require_patient(user_id)
    if not auth["success"]:
        return auth
    patient = auth["data"]
    proposal_key = normalize_uuid(proposal_id)
    if proposal_key is None:
        return failure_result("That proposal could not be found.", ERR_PROPOSAL_NOT_FOUND)

    with get_connection() as conn:
        with conn.cursor() as cur:
            prop = _load_proposal(cur, proposal_key, for_update=True)
            if prop is None or prop["patient_id"] != patient["id"]:
                return failure_result("That proposal could not be found.", ERR_PROPOSAL_NOT_FOUND)
            if prop["status"] == PROPOSAL_CONFIRMED:
                return failure_result("This proposal was already confirmed and cannot be declined.", ERR_VALIDATION_ERROR)
            if prop["status"] == PROPOSAL_REJECTED:
                return failure_result("This proposal has already been declined.", ERR_VALIDATION_ERROR)
            if prop["status"] == PROPOSAL_EXPIRED:
                return failure_result("This proposal has already expired.", ERR_PROPOSAL_EXPIRED)
            _set_proposal_status(cur, prop["id"], PROPOSAL_REJECTED)
            proposal = _proposal_dict(_load_proposal(cur, prop["id"]))
    return success_result("Proposal declined. No changes were made to your appointments.", proposal)


@_db_guard
def get_pending_proposal(user_id: str) -> dict:
    """
    The patient's current PENDING (and not yet timed-out) proposal, so the UI can show the
    confirmation card again after a refresh. data = proposal dict, or {} if there is none.
    """
    auth = _require_patient(user_id)
    if not auth["success"]:
        return auth
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                _PROPOSAL_SELECT
                + " WHERE p.patient_id = %(patient)s AND p.status = %(status)s"
                " AND p.created_at >= now() - make_interval(mins => %(ttl)s)"
                " ORDER BY p.created_at DESC LIMIT 1",
                {"ttl": PROPOSAL_TTL_MINUTES, "patient": auth["data"]["id"], "status": PROPOSAL_PENDING},
            )
            row = cur.fetchone()
    if row is None:
        return success_result("There is no pending proposal.", {})
    return success_result("Pending proposal found.", _proposal_dict(row))


# --- Patient view --------------------------------------------------------------
def get_my_appointments(user_id: str) -> list[dict]:
    """
    The patient's own BOOKED appointments, soonest first (cancelled ones are not listed).
    Scoped by ``user_id`` inside the SQL, so no other patient's data can be returned;
    an unknown or malformed id yields []. Raises DatabaseError if the database fails.
    Dict keys: id, patient_id, patient_name, doctor_id, doctor_name, speciality, start_time,
    end_time, date, time_display, full_date_time, status, reason, created_at, updated_at.
    """
    patient_key = normalize_uuid(user_id)
    if patient_key is None:
        return []
    rows = fetch_all(
        _APPOINTMENT_SELECT + " WHERE a.patient_id = %s AND a.status = %s ORDER BY a.start_time",
        (patient_key, STATUS_BOOKED),
    )
    return [_appointment_dict(row) for row in rows]


# --- Reception ------------------------------------------------------------------
def get_all_appointments(
    doctor_id: str | None = None,
    requested_date: date | None = None,
    *,
    user_id: str | None = None,
) -> list[dict]:
    """
    Every appointment (BOOKED and CANCELLED), soonest first, optionally filtered by doctor
    and/or clinic-local date. RECEPTION only: raises PermissionError unless ``user_id`` is a
    reception user. A malformed doctor_id or date filter yields [].
    """
    _require_reception(user_id)
    sql = _APPOINTMENT_SELECT
    clauses: list[str] = []
    params: list[Any] = []
    if doctor_id is not None:
        doctor_key = normalize_uuid(doctor_id)
        if doctor_key is None:
            return []
        clauses.append("a.doctor_id = %s")
        params.append(doctor_key)
    if requested_date is not None:
        day = as_clinic_date(requested_date)
        if day is None:
            return []
        clauses.append("a.start_time >= %s AND a.start_time < %s")
        params.extend([clinic_midnight(day), clinic_midnight(day + timedelta(days=1))])
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    rows = fetch_all(sql + " ORDER BY a.start_time, d.name", params)
    return [_appointment_dict(row) for row in rows]


def get_change_history(*, user_id: str | None = None) -> list[dict]:
    """
    Appointment change log, newest first. RECEPTION only: raises PermissionError otherwise.
    Dict keys: id, appointment_id, action (BOOKED|RESCHEDULED|CANCELLED), old_start, new_start,
    old_full_date_time, new_full_date_time, patient_name, doctor_name, changed_by,
    changed_by_name, changed_at, changed_at_display.
    """
    _require_reception(user_id)
    rows = fetch_all(
        """
        SELECT c.id, c.appointment_id, c.action, c.old_start, c.new_start, c.changed_by,
               cu.name AS changed_by_name, c.changed_at, pu.name AS patient_name, d.name AS doctor_name
        FROM change_logs c
        JOIN appointments a ON a.id = c.appointment_id
        JOIN users pu ON pu.id = a.patient_id
        JOIN doctors d ON d.id = a.doctor_id
        JOIN users cu ON cu.id = c.changed_by
        ORDER BY c.changed_at DESC, c.id
        """
    )
    history = []
    for row in rows:
        old_start = to_clinic_time(row["old_start"]) if row["old_start"] else None
        new_start = to_clinic_time(row["new_start"]) if row["new_start"] else None
        changed_at = to_clinic_time(row["changed_at"])
        history.append(
            {
                "id": row["id"],
                "appointment_id": row["appointment_id"],
                "action": row["action"],
                "old_start": old_start,
                "new_start": new_start,
                "old_full_date_time": _display(old_start),
                "new_full_date_time": _display(new_start),
                "patient_name": row["patient_name"],
                "doctor_name": row["doctor_name"],
                "changed_by": row["changed_by"],
                "changed_by_name": row["changed_by_name"],
                "changed_at": changed_at,
                "changed_at_display": format_full_datetime(changed_at),
            }
        )
    return history


@_db_guard
def reset_demo_data(user_id: str) -> dict:
    """
    RECEPTION only. Delete appointments, chat messages, pending proposals and change logs, then
    restore exactly the three seed appointments, in one transaction (database.seed.restore_demo_data).
    Users, doctors and doctor schedules are preserved. data = {"deleted": {...}, "appointments_restored": 3}.
    """
    auth = verify_role(user_id, ROLE_RECEPTION)
    if not auth["success"]:
        return auth
    summary = restore_demo_data()
    return success_result(
        f"Demo data has been reset. The {summary['appointments_restored']} original appointments were restored.",
        summary,
    )
