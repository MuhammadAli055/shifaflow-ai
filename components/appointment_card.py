"""Appointment card, date formatting helpers and appointment list for the patient UI.

Owner: Frontend (patient experience).

Public API
----------
parse_datetime(value)              -> datetime | None   (clinic time zone)
format_date_full(dt)               -> "Thursday, 17 December 2026"
format_time(dt)                    -> "11:00 AM"
format_datetime_full(value)        -> "Thursday, 17 December 2026 at 11:00 AM"
normalize_appointment(raw)         -> dict   (tolerant of key-name variations)
render_appointment_card(appt)      -> None
render_appointment_list(appts)     -> None   (includes the empty state)
APPOINTMENT_CSS                    -> str    (injected once by pages/patient.py)
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import streamlit as st

from components.ui_components import _esc, empty_state

try:  # Asia/Karachi is the fixed clinic time zone (contract section 6).
    from zoneinfo import ZoneInfo

    CLINIC_TZ = ZoneInfo("Asia/Karachi")
except Exception:  # pragma: no cover - tzdata missing; Pakistan has no DST (UTC+5).
    CLINIC_TZ = timezone(timedelta(hours=5), "PKT")

STATUS_LABELS = {"BOOKED": "Booked", "CANCELLED": "Cancelled"}

APPOINTMENT_CSS = """
.sf-appt{border:1px solid var(--sf-border);border-left:4px solid var(--sf-teal);border-radius:14px;
padding:.9rem 1.1rem;margin-bottom:.8rem;background:#fff;box-shadow:0 1px 3px rgba(11,37,69,.05);}
.sf-appt-cancelled{border-left-color:#B9C4D0;background:#FAFBFC;}
.sf-appt-cancelled .sf-appt-doc,.sf-appt-cancelled .sf-appt-when{color:#6B7B8F;}
.sf-appt-top{display:flex;justify-content:space-between;align-items:flex-start;gap:.6rem;}
.sf-appt-doc{font-weight:700;color:var(--sf-navy);font-size:1.02rem;}
.sf-appt-spec{color:var(--sf-muted);font-size:.88rem;}
.sf-appt-when{margin-top:.55rem;color:#25364D;font-size:.93rem;line-height:1.55;}
.sf-appt-reason{margin-top:.35rem;color:var(--sf-muted);font-size:.84rem;}
.sf-status{display:inline-block;border-radius:999px;padding:.12rem .7rem;font-size:.74rem;font-weight:700;
letter-spacing:.03em;white-space:nowrap;}
.sf-status-booked{background:#E3F6F1;color:#0B6B5C;}
.sf-status-cancelled{background:#EEF1F5;color:#5B6B7F;}
.sf-status-other{background:#FFF4DB;color:#8A5A00;}
"""


# --------------------------------------------------------------------------- #
# Date and time helpers
# --------------------------------------------------------------------------- #
def parse_datetime(value: Any) -> datetime | None:
    """Accept a datetime or an ISO-8601 string; return a clinic-time-zone datetime.

    Returns None when the value is missing or unreadable (never guesses a date).
    """
    if value is None or value == "":
        return None
    try:
        if isinstance(value, datetime):
            dt = value
        else:
            text = str(value).strip()
            if text.endswith(("Z", "z")):
                text = text[:-1] + "+00:00"
            dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:  # stored values should be timezone aware; assume clinic time
            dt = dt.replace(tzinfo=CLINIC_TZ)
        return dt.astimezone(CLINIC_TZ)
    except (ValueError, TypeError, OverflowError):
        return None


def format_date_full(dt: datetime) -> str:
    """e.g. 'Thursday, 17 December 2026'."""
    return f"{dt:%A}, {dt.day} {dt:%B %Y}"


def format_time(dt: datetime) -> str:
    """e.g. '11:00 AM'."""
    return f"{dt.hour % 12 or 12}:{dt:%M} {'AM' if dt.hour < 12 else 'PM'}"


def format_datetime_full(value: Any) -> str:
    """Full patient-facing date and time, or a clear placeholder if unreadable."""
    dt = parse_datetime(value)
    if dt is None:
        return "Date and time not available"
    return f"{format_date_full(dt)} at {format_time(dt)}"


# --------------------------------------------------------------------------- #
# Appointment records
# --------------------------------------------------------------------------- #
def _first(raw: dict, keys: tuple[str, ...]) -> Any:
    for key in keys:
        if raw.get(key) not in (None, ""):
            return raw[key]
    return None


def normalize_appointment(raw: dict) -> dict:
    """Read one appointment dict from the backend.

    The contract fixes get_my_appointments() -> list[dict] but not the keys, so the
    common spellings are accepted. Nothing is invented: missing values stay None.
    """
    doctor = _first(raw, ("doctor_name", "doctor"))
    if isinstance(doctor, dict):
        doctor = doctor.get("name")
    speciality = _first(raw, ("speciality", "specialty", "doctor_speciality", "doctor_specialty"))
    if speciality is None and isinstance(raw.get("doctor"), dict):
        speciality = _first(raw["doctor"], ("speciality", "specialty"))
    status = str(_first(raw, ("status",)) or "").strip().upper()
    return {
        "id": _first(raw, ("id", "appointment_id")),
        "patient_id": raw.get("patient_id"),
        "doctor_name": str(doctor) if doctor else None,
        "speciality": str(speciality) if speciality else None,
        "start": parse_datetime(_first(raw, ("start_time", "start", "appointment_time", "new_start"))),
        "status": status,
        "reason": _first(raw, ("reason",)),
    }


# --------------------------------------------------------------------------- #
# Rendering
# --------------------------------------------------------------------------- #
def render_appointment_card(appt: dict) -> None:
    """One appointment card: doctor, speciality, full date, time and status."""
    status = appt.get("status") or ""
    label = STATUS_LABELS.get(status, status.title() or "Status unknown")
    css_status = {"BOOKED": "booked", "CANCELLED": "cancelled"}.get(status, "other")
    start = appt.get("start")
    if start is not None:
        when = (
            f"{_esc(format_date_full(start))}<br>"
            f"{_esc(format_time(start))}"
        )
    else:
        when = "Date and time not available"
    spec = f'<div class="sf-appt-spec">{_esc(appt["speciality"])}</div>' if appt.get("speciality") else ""
    reason = f'<div class="sf-appt-reason">Reason: {_esc(appt["reason"])}</div>' if appt.get("reason") else ""
    card_class = "sf-appt sf-appt-cancelled" if status == "CANCELLED" else "sf-appt"
    st.markdown(
        f'<div class="{card_class}">'
        '<div class="sf-appt-top"><div>'
        f'<div class="sf-appt-doc">{_esc(appt.get("doctor_name") or "Doctor not available")}</div>{spec}'
        f'</div><span class="sf-status sf-status-{css_status}">{_esc(label)}</span></div>'
        f'<div class="sf-appt-when">{when}</div>{reason}</div>',
        unsafe_allow_html=True,
    )


def render_appointment_list(appointments: list[dict]) -> None:
    """Render cards for the patient's own appointments, or a helpful empty state."""
    items = [normalize_appointment(a) for a in appointments if isinstance(a, dict)]
    if not items:
        empty_state(
            "No appointments yet",
            "Ask the assistant to book one, for example: "
            '"Book me a general physician appointment on Friday."',
        )
        return

    far_future = datetime.max.replace(tzinfo=timezone.utc)
    # Active appointments first (soonest at the top), cancelled ones last.
    items.sort(key=lambda a: (a["status"] == "CANCELLED", a["start"] or far_future))
    for appt in items:
        render_appointment_card(appt)
