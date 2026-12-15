"""
ShifaFlow AI - scheduling: doctors, working hours, slot availability and slot validation.

Read-only. Nothing in this module changes the database. All state-changing
operations live in ``services/appointment_service.py``.

Public functions (MASTER ENGINEERING CONTRACT section 10)
---------------------------------------------------------
list_doctors() -> list[dict]
get_available_slots(doctor_id, requested_date, exclude_appointment_id=None) -> list[dict]

Additional helpers used by appointment_service (and usable by the AI layer)
---------------------------------------------------------------------------
validate_slot(doctor_id, start, *, exclude_appointment_id=None, cur=None) -> dict   (standard result)
find_alternative_slots(doctor_id, from_date, limit=3, near=None, exclude_appointment_id=None) -> list[dict]
clinic_today() -> date

Behaviour other modules can rely on
-----------------------------------
* The list functions return plain lists of dicts. They return ``[]`` for an unknown or
  inactive doctor, a malformed id, a closed day, a day the doctor does not work, or a
  date before the clinic date. A database failure raises ``DatabaseError`` (its
  ``message`` is safe to show to a user), exactly like ``auth_service.authenticate_user``.
* Slot dict keys: doctor_id, doctor_name, speciality, start_time (aware datetime in clinic
  time), end_time, date, time_display ("10:00 AM"), full_date_time
  ("Thursday, 17 December 2026 at 10:00 AM").
* A slot is free when the doctor works then, the clinic is open, it is on the 30-minute
  grid, the last appointment starts 30 minutes before closing, and no BOOKED appointment
  holds it. CANCELLED appointments never block a slot.
* "Past" means a date earlier than ``config.CLINIC_TODAY``. The configured demo clock has a
  date but no time of day, so every slot on the clinic date itself is treated as bookable.
* Naive datetimes passed in are interpreted as clinic-local time; aware ones are converted.
* ``validate_slot`` failure messages for an unavailable slot already contain real
  alternatives read from the database (never invented).
"""
from __future__ import annotations

import logging
from contextlib import contextmanager
from datetime import date, datetime, time, timedelta
from typing import Any, Iterator

import config
from database.connection import get_connection
from utils.constants import (
    APPOINTMENT_MINUTES,
    CLOSED_WEEKDAYS,
    ERR_CLINIC_CLOSED,
    ERR_DATE_IN_PAST,
    ERR_DOCTOR_NOT_WORKING,
    ERR_INVALID_TIME,
    ERR_SLOT_UNAVAILABLE,
    ERR_VALIDATION_ERROR,
    STATUS_BOOKED,
    WEEKDAY_NAMES,
)
from utils.helpers import (
    as_clinic_date,
    clinic_midnight,
    failure_result,
    format_date,
    format_full_datetime,
    format_time,
    normalize_uuid,
    success_result,
    to_clinic_time,
)

logger = logging.getLogger(__name__)

SLOT_DURATION = timedelta(minutes=APPOINTMENT_MINUTES)
ALTERNATIVE_SEARCH_DAYS = 14   # how far ahead alternatives are searched
DEFAULT_ALTERNATIVES = 3       # how many alternatives a failure message lists


# --- Small internals --------------------------------------------------------
def clinic_today() -> date:
    """The configured clinic date (never the computer's real date). Read at call time."""
    return config.CLINIC_TODAY


@contextmanager
def _use_cursor(cur: Any) -> Iterator[Any]:
    """Use the caller's cursor (inside its transaction) or open one connection for this call."""
    if cur is not None:
        yield cur
        return
    with get_connection() as conn:
        with conn.cursor() as own:
            yield own


def _load_doctor(cur: Any, doctor_id: str) -> dict | None:
    cur.execute("SELECT id, name, speciality, active FROM doctors WHERE id = %s", (doctor_id,))
    return cur.fetchone()


def _load_schedule(cur: Any, doctor_id: str) -> list[dict]:
    cur.execute(
        "SELECT weekday, start_time, end_time FROM doctor_schedules "
        "WHERE doctor_id = %s ORDER BY weekday, start_time",
        (doctor_id,),
    )
    return cur.fetchall()


def _booked_between(
    cur: Any, doctor_id: str, lo: datetime, hi: datetime, exclude_appointment_id: str | None
) -> set[datetime]:
    """Start times of BOOKED appointments for the doctor in [lo, hi), optionally ignoring one."""
    sql = (
        "SELECT start_time FROM appointments "
        "WHERE doctor_id = %s AND status = %s AND start_time >= %s AND start_time < %s"
    )
    params: list[Any] = [doctor_id, STATUS_BOOKED, lo, hi]
    if exclude_appointment_id:
        sql += " AND id <> %s"
        params.append(exclude_appointment_id)
    cur.execute(sql, params)
    return {row["start_time"] for row in cur.fetchall()}


def _slot_dict(doctor: dict, start: datetime) -> dict:
    return {
        "doctor_id": doctor["id"],
        "doctor_name": doctor["name"],
        "speciality": doctor["speciality"],
        "start_time": start,
        "end_time": start + SLOT_DURATION,
        "date": start.date(),
        "time_display": format_time(start),
        "full_date_time": format_full_datetime(start),
    }


def _windows_for(schedule: list[dict], weekday: int) -> list[tuple[time, time]]:
    return [(row["start_time"], row["end_time"]) for row in schedule if row["weekday"] == weekday]


def _free_slots_for_day(doctor: dict, schedule: list[dict], booked: set[datetime], day: date) -> list[dict]:
    if day < clinic_today() or day.weekday() in CLOSED_WEEKDAYS:
        return []
    slots: list[dict] = []
    for start_t, end_t in _windows_for(schedule, day.weekday()):
        current = datetime.combine(day, start_t, tzinfo=config.CLINIC_TZ)
        closing = datetime.combine(day, end_t, tzinfo=config.CLINIC_TZ)
        while current + SLOT_DURATION <= closing:
            if current not in booked:
                slots.append(_slot_dict(doctor, current))
            current += SLOT_DURATION
    return slots


def _free_slots_by_date(
    cur: Any, doctor: dict, first: date, last: date, exclude_appointment_id: str | None
) -> list[tuple[date, list[dict]]]:
    """Free slots for each day in [first, last] using two queries in total."""
    schedule = _load_schedule(cur, doctor["id"])
    booked = _booked_between(
        cur, doctor["id"], clinic_midnight(first), clinic_midnight(last + timedelta(days=1)), exclude_appointment_id
    )
    result: list[tuple[date, list[dict]]] = []
    day = first
    while day <= last:
        result.append((day, _free_slots_for_day(doctor, schedule, booked, day)))
        day += timedelta(days=1)
    return result


def _join_names(names: list[str]) -> str:
    if len(names) <= 1:
        return "".join(names)
    return ", ".join(names[:-1]) + " and " + names[-1]


def _days_text(weekdays: list[int]) -> str:
    days = sorted(set(weekdays))
    if len(days) >= 3 and days[-1] - days[0] == len(days) - 1:
        return f"{WEEKDAY_NAMES[days[0]]} to {WEEKDAY_NAMES[days[-1]]}"
    return _join_names([WEEKDAY_NAMES[d] for d in days])


def _schedule_text(schedule: list[dict]) -> str:
    """'Monday to Friday, 10:00 AM to 1:00 PM' (one clause per distinct working window)."""
    by_window: dict[tuple[time, time], list[int]] = {}
    for row in schedule:
        by_window.setdefault((row["start_time"], row["end_time"]), []).append(row["weekday"])
    clauses = [
        f"{_days_text(days)}, {format_time(start)} to {format_time(end)}"
        for (start, end), days in sorted(by_window.items(), key=lambda item: min(item[1]))
    ]
    return "; ".join(clauses)


def _find_alternatives(
    cur: Any,
    doctor: dict,
    from_date: date,
    limit: int,
    near: datetime | None,
    exclude_appointment_id: str | None,
) -> list[dict]:
    first = max(from_date, clinic_today())
    last = first + timedelta(days=ALTERNATIVE_SEARCH_DAYS - 1)
    picked: list[dict] = []
    for day, slots in _free_slots_by_date(cur, doctor, first, last, exclude_appointment_id):
        if near is not None and day == to_clinic_time(near).date():
            slots = sorted(slots, key=lambda s: abs(s["start_time"] - near))  # closest to the request first
        picked.extend(slots)
        if len(picked) >= limit:
            break
    return sorted(picked[:limit], key=lambda s: s["start_time"])


def _alternatives_sentence(doctor: dict, slots: list[dict]) -> str:
    if not slots:
        return f" There are no free slots with {doctor['name']} in the next {ALTERNATIVE_SEARCH_DAYS} days."
    options = "; ".join(slot["full_date_time"] for slot in slots)
    return f" Available alternatives with {doctor['name']}: {options}."


def _as_exclude_id(value: Any) -> str | None:
    return normalize_uuid(value) if value else None


# --- Public API -------------------------------------------------------------
def list_doctors() -> list[dict]:
    """
    Active doctors, sorted by name.

    Each dict: id, name, speciality, active, schedule_text, and
    schedule = [{"weekday": 0, "weekday_name": "Monday", "start_time": time, "end_time": time}, ...].
    """
    with _use_cursor(None) as cur:
        cur.execute("SELECT id, name, speciality, active FROM doctors WHERE active ORDER BY name")
        doctors = cur.fetchall()
        cur.execute("SELECT doctor_id, weekday, start_time, end_time FROM doctor_schedules ORDER BY weekday, start_time")
        schedule_rows = cur.fetchall()

    result = []
    for doctor in doctors:
        rows = [r for r in schedule_rows if r["doctor_id"] == doctor["id"]]
        result.append(
            {
                "id": doctor["id"],
                "name": doctor["name"],
                "speciality": doctor["speciality"],
                "active": doctor["active"],
                "schedule": [
                    {
                        "weekday": r["weekday"],
                        "weekday_name": WEEKDAY_NAMES[r["weekday"]],
                        "start_time": r["start_time"],
                        "end_time": r["end_time"],
                    }
                    for r in rows
                ],
                "schedule_text": _schedule_text(rows),
            }
        )
    return result


def get_available_slots(
    doctor_id: str,
    requested_date: date,
    exclude_appointment_id: str | None = None,
) -> list[dict]:
    """
    Free 30-minute slots for a doctor on one date, in chronological order.

    ``exclude_appointment_id`` lets a patient rescheduling an appointment see its own
    current slot as free (it is not treated as occupied by "another" appointment).
    Returns [] when nothing can be booked that day (see module docstring).
    """
    doctor_key = normalize_uuid(doctor_id)
    day = as_clinic_date(requested_date)
    if doctor_key is None or day is None or day < clinic_today():
        return []
    exclude = _as_exclude_id(exclude_appointment_id)

    with _use_cursor(None) as cur:
        doctor = _load_doctor(cur, doctor_key)
        if doctor is None or not doctor["active"]:
            return []
        ((_, slots),) = _free_slots_by_date(cur, doctor, day, day, exclude)
    return slots


def find_alternative_slots(
    doctor_id: str,
    from_date: date,
    limit: int = DEFAULT_ALTERNATIVES,
    near: datetime | None = None,
    exclude_appointment_id: str | None = None,
) -> list[dict]:
    """
    The next ``limit`` free slots for a doctor from ``from_date`` (never before the clinic
    date), searching up to 14 days ahead. If ``near`` is given, slots on that day are
    ordered by closeness to it. The result is chronological. Real database data only.
    """
    doctor_key = normalize_uuid(doctor_id)
    day = as_clinic_date(from_date)
    if doctor_key is None or day is None or limit < 1:
        return []
    with _use_cursor(None) as cur:
        doctor = _load_doctor(cur, doctor_key)
        if doctor is None or not doctor["active"]:
            return []
        return _find_alternatives(cur, doctor, day, limit, near, _as_exclude_id(exclude_appointment_id))


def validate_slot(
    doctor_id: str,
    start: datetime,
    *,
    exclude_appointment_id: str | None = None,
    cur: Any = None,
) -> dict:
    """
    Check every scheduling rule (contract section 14) for one appointment start time.

    Order of checks: doctor exists and is active -> not in the past -> clinic open ->
    doctor works that weekday -> inside working hours and on the 30-minute grid ->
    not held by another BOOKED appointment.

    Pass ``cur`` to run the checks inside the caller's transaction (used by
    confirm_proposal); otherwise one short connection is opened.

    Success: data = {"doctor": <doctor row>, "start_time": <aware clinic-time datetime>}.
    Failure: data=None and one of VALIDATION_ERROR, DOCTOR_NOT_WORKING, DATE_IN_PAST,
    CLINIC_CLOSED, INVALID_TIME, SLOT_UNAVAILABLE; slot-related messages list real alternatives.
    """
    doctor_key = normalize_uuid(doctor_id)
    if doctor_key is None:
        return failure_result("Please choose a valid doctor.", ERR_VALIDATION_ERROR)
    if not isinstance(start, datetime):
        return failure_result("Please provide a valid appointment date and time.", ERR_VALIDATION_ERROR)
    local = to_clinic_time(start)
    exclude = _as_exclude_id(exclude_appointment_id)
    day = local.date()
    weekday = day.weekday()
    today = clinic_today()

    with _use_cursor(cur) as c:
        doctor = _load_doctor(c, doctor_key)
        if doctor is None:
            return failure_result("That doctor could not be found.", ERR_VALIDATION_ERROR)
        if not doctor["active"]:
            return failure_result(f"{doctor['name']} is not currently taking appointments.", ERR_DOCTOR_NOT_WORKING)

        def fail(message: str, code: str, from_date: date) -> dict:
            slots = _find_alternatives(c, doctor, from_date, DEFAULT_ALTERNATIVES, local, None)
            return failure_result(message + _alternatives_sentence(doctor, slots), code)

        if day < today:
            return fail(
                f"{format_date(day)} has already passed. The clinic date is {format_date(today)}.",
                ERR_DATE_IN_PAST,
                today,
            )
        if weekday in CLOSED_WEEKDAYS:
            closed = _join_names([f"{WEEKDAY_NAMES[d]}s" for d in CLOSED_WEEKDAYS])
            return fail(
                f"The clinic is closed on {closed}, so no appointments can be made for {format_date(day)}.",
                ERR_CLINIC_CLOSED,
                day,
            )

        schedule = _load_schedule(c, doctor_key)
        windows = _windows_for(schedule, weekday)
        if not windows:
            return fail(
                f"{doctor['name']} does not see patients on {WEEKDAY_NAMES[weekday]}s. "
                f"Working days: {_schedule_text(schedule)}.",
                ERR_DOCTOR_NOT_WORKING,
                day,
            )

        minutes = local.hour * 60 + local.minute
        on_grid_and_in_hours = local.second == 0 and local.microsecond == 0 and any(
            ws.hour * 60 + ws.minute <= minutes
            and minutes + APPOINTMENT_MINUTES <= we.hour * 60 + we.minute
            and (minutes - (ws.hour * 60 + ws.minute)) % APPOINTMENT_MINUTES == 0
            for ws, we in windows
        )
        if not on_grid_and_in_hours:
            hours = " and ".join(f"{format_time(ws)} to {format_time(we)}" for ws, we in windows)
            last_starts = " and ".join(
                format_time(datetime.combine(day, we) - SLOT_DURATION) for _, we in windows
            )
            return fail(
                f"{format_time(local)} is not a valid appointment time with {doctor['name']}. "
                f"On {WEEKDAY_NAMES[weekday]}s appointments run from {hours} in "
                f"{APPOINTMENT_MINUTES}-minute slots (the last one starts at {last_starts}).",
                ERR_INVALID_TIME,
                day,
            )

        sql = "SELECT 1 AS taken FROM appointments WHERE doctor_id = %s AND start_time = %s AND status = %s"
        params: list[Any] = [doctor_key, local, STATUS_BOOKED]
        if exclude:
            sql += " AND id <> %s"
            params.append(exclude)
        c.execute(sql + " LIMIT 1", params)
        if c.fetchone() is not None:
            return fail(
                f"{doctor['name']} is already booked on {format_full_datetime(local)}.",
                ERR_SLOT_UNAVAILABLE,
                day,
            )

    return success_result("The slot is valid.", {"doctor": doctor, "start_time": local})
