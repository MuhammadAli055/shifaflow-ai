
"""ShifaFlow AI - Reception dashboard (pages/reception.py).

Loaded by app.py through the page contract: render(user=user).
Reception authorization is enforced by the backend.
"""

from __future__ import annotations

import html
from datetime import datetime
from typing import Any, Callable, NamedTuple
import inspect as _inspect

import pandas as pd
import streamlit as st

import config
from components.ui_components import get_current_user
from utils.constants import (
    CLINIC_NAME,
    DEMO_DOCTORS,
    ROLE_RECEPTION,
    STATUS_BOOKED,
    STATUS_CANCELLED,
)

NAVY, TEAL = "#0B2545", "#0F9D9A"
ALL_DOCTORS = "__all__"

DOCTORS_BY_ID = {
    str(d["id"]): d for d in DEMO_DOCTORS
}

_STRETCH = (
    {"width": "stretch"}
    if "width" in _inspect.signature(st.dataframe).parameters
    else {"use_container_width": True}
)

_CSS = f"""
<style>
.rc-card {{
    background: #fff;
    border: 1px solid #D9E2EC;
    border-left: 5px solid {TEAL};
    border-radius: 10px;
    padding: .85rem 1.1rem;
    box-shadow: 0 1px 4px rgba(11,37,69,.06);
    height: 100%;
}}
.rc-card .l {{
    font-size: .75rem;
    font-weight: 600;
    letter-spacing: .05em;
    text-transform: uppercase;
    color: {TEAL};
}}
.rc-card .n {{
    font-size: 2rem;
    font-weight: 700;
    line-height: 1.15;
    color: {NAVY};
}}
.rc-card .s {{
    font-size: .75rem;
    color: #5B6B80;
}}
@media (max-width: 640px) {{
    .rc-card .n {{ font-size: 1.5rem; }}
}}
</style>
"""


# ---------------------------------------------------------------------
# Backend access
# ---------------------------------------------------------------------

class Res(NamedTuple):
    ok: bool
    data: Any
    message: str
    code: str | None


def _call(fn: Callable, *args, **kwargs) -> Res:
    """Execute a backend function and normalize its result."""
    try:
        out = fn(*args, **kwargs)

    except Exception as exc:
        message = (
            getattr(exc, "message", None)
            or str(exc)
            or type(exc).__name__
        )

        return Res(
            False,
            None,
            f"{type(exc).__name__}: {message}",
            getattr(exc, "error_code", None),
        )

    if isinstance(out, dict) and "success" in out:
        return Res(
            bool(out["success"]),
            out.get("data"),
            str(out.get("message") or ""),
            out.get("error_code"),
        )

    return Res(True, out, "", None)


def _backend():
    names = (
        "get_all_appointments",
        "get_change_history",
        "reset_demo_data",
    )

    try:
        from services import appointment_service as svc

    except Exception as exc:
        return (
            {name: None for name in names},
            f"Could not load appointment service: {type(exc).__name__}: {exc}",
        )

    functions = {
        name: getattr(svc, name, None)
        if callable(getattr(svc, name, None))
        else None
        for name in names
    }

    missing = [
        name for name, fn in functions.items()
        if fn is None
    ]

    problem = (
        f"Missing backend functions: {', '.join(missing)}"
        if missing else None
    )

    return functions, problem


def _rows(data: Any) -> list[dict]:
    if isinstance(data, dict):
        for key in (
            "appointments",
            "history",
            "change_history",
            "items",
            "rows",
        ):
            if isinstance(data.get(key), list):
                data = data[key]
                break

    if not isinstance(data, (list, tuple)):
        return []

    result = []

    for item in data:
        try:
            result.append(dict(item))
        except (TypeError, ValueError):
            continue

    return result


@st.cache_data(ttl=60, show_spinner=False)
def _user_name(user_id: str) -> str | None:
    try:
        from services.auth_service import get_user_by_id

        user = get_user_by_id(user_id)

        return user["name"] if user else None

    except Exception:
        return None


# ---------------------------------------------------------------------
# Data normalization
# ---------------------------------------------------------------------

def _first(row: dict, *keys: str) -> Any:
    for key in keys:
        value = row.get(key)

        if value not in (None, ""):
            return value

    return None


def _local_dt(value: Any) -> datetime | None:
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return None

    if not isinstance(value, datetime):
        return None

    if value.tzinfo is None:
        value = value.replace(tzinfo=config.CLINIC_TZ)

    return value.astimezone(config.CLINIC_TZ)


def _fmt_dt(value: datetime | None) -> str:
    if value is None:
        return "-"

    return value.strftime("%a %d %b %Y, %H:%M")


def _appointments_df(rows: list[dict]) -> pd.DataFrame:
    columns = [
        "id",
        "patient",
        "doctor_id",
        "doctor",
        "specialty",
        "start",
        "status",
        "reason",
    ]

    records = []

    for row in rows:
        doctor_id = _first(row, "doctor_id")

        known_doctor = DOCTORS_BY_ID.get(
            str(doctor_id),
            {},
        )

        records.append({
            "id": _first(row, "appointment_id", "id"),
            "patient": _first(row, "patient_name", "patient"),
            "doctor_id": str(doctor_id) if doctor_id else None,
            "doctor": (
                _first(row, "doctor_name", "doctor")
                or known_doctor.get("name")
            ),
            "specialty": (
                _first(
                    row,
                    "speciality",
                    "specialty",
                    "doctor_speciality",
                )
                or known_doctor.get("speciality")
            ),
            "start": _local_dt(
                _first(row, "start_time", "appointment_start")
            ),
            "status": (
                str(_first(row, "status") or "").upper() or None
            ),
            "reason": _first(row, "reason"),
        })

    df = pd.DataFrame(records, columns=columns)

    if not df.empty:
        df = df.sort_values(
            "start",
            na_position="last",
        ).reset_index(drop=True)

    return df


# ---------------------------------------------------------------------
# UI helpers
# ---------------------------------------------------------------------

def _card(col, label: str, value: Any, sub: str = "") -> None:
    col.markdown(
        f'<div class="rc-card">'
        f'<div class="l">{html.escape(label)}</div>'
        f'<div class="n">{html.escape(str(value))}</div>'
        f'<div class="s">{html.escape(sub)}</div>'
        f'</div>',
        unsafe_allow_html=True,
    )


def _is_reception(user: dict | None) -> bool:
    return (
        bool(user)
        and str(user.get("role", "")).strip().upper()
        == ROLE_RECEPTION
    )


def _backend_error(prefix: str, result: Res) -> None:
    code = f" [{result.code}]" if result.code else ""

    st.error(
        f"{prefix}{code}: "
        f"{result.message or 'No message returned by the backend.'}"
    )


def _do_reset(reset_fn: Callable, user_id: str) -> None:
    """Reset only after explicit user confirmation."""

    current_user = get_current_user()

    if not _is_reception(current_user):
        st.session_state["rc_reset_result"] = Res(
            False,
            None,
            "Reception role required.",
            "UNAUTHORIZED",
        )
        return

    st.session_state["rc_reset_result"] = _call(
        reset_fn,
        user_id,
    )

    st.session_state["rc_reset_ack"] = False
    st.session_state["rc_reset_text"] = ""


def _render_reset(functions: dict, user: dict) -> None:
    st.subheader("Reset Demo Data")

    st.warning(
        "**This cannot be undone.** Resetting deletes ALL appointments, "
        "change history, chat messages and pending proposals, then "
        "restores the 3 original demo appointments. Users, doctors "
        "and schedules are kept."
    )

    reset_fn = functions["reset_demo_data"]

    if reset_fn is None:
        st.error(
            "Backend dependency missing: "
            "reset_demo_data(user_id) is unavailable."
        )

    else:
        acknowledged = st.checkbox(
            "I understand that all current appointment data will be replaced.",
            key="rc_reset_ack",
        )

        typed = st.text_input(
            "Type RESET to confirm",
            key="rc_reset_text",
        )

        st.button(
            "Reset Demo Data",
            type="primary",
            disabled=not (
                acknowledged and typed.strip() == "RESET"
            ),
            key="rc_reset_btn",
            on_click=_do_reset,
            args=(
                reset_fn,
                str(user.get("id")),
            ),
        )

    result = st.session_state.get("rc_reset_result")

    if result is not None:
        if result.ok:
            st.success(
                result.message or "Demo data reset successfully."
            )

            if result.data is not None:
                st.json(
                    result.data
                    if isinstance(result.data, (dict, list))
                    else {"result": str(result.data)}
                )

        else:
            _backend_error("Reset failed", result)


# ---------------------------------------------------------------------
# Main reception dashboard
# ---------------------------------------------------------------------

def render(user: dict | None = None) -> None:

    user = user or get_current_user()

    st.markdown(_CSS, unsafe_allow_html=True)

    st.title("Reception Dashboard")

    st.caption(
        f"{CLINIC_NAME} - appointment administration"
    )

    if not user:
        st.warning("Please sign in to continue.")
        return

    if not _is_reception(user):
        st.error(
            "Access denied. This section is only available "
            "to reception staff."
        )
        return

    user_id = user.get("id")

    if not user_id:
        st.error(
            "Your login session does not contain a user ID. "
            "Please sign out and sign in again."
        )
        return

    user_id = str(user_id)

    functions, dependency_problem = _backend()

    if dependency_problem:
        st.error(
            f"Backend dependency: {dependency_problem}"
        )

    # -------------------------------------------------------------
    # Load appointments using the authenticated reception user ID.
    # -------------------------------------------------------------

    all_df = pd.DataFrame()

    if functions["get_all_appointments"]:

        with st.spinner("Loading appointments..."):

            appointment_result = _call(
                functions["get_all_appointments"],
                user_id=user_id,
            )

        if appointment_result.ok:
            all_df = _appointments_df(
                _rows(appointment_result.data)
            )

        else:
            _backend_error(
                "Could not load appointments",
                appointment_result,
            )

    # -------------------------------------------------------------
    # Load change history using the authenticated reception user ID.
    # -------------------------------------------------------------

    history_rows = []
    history_result = None

    if functions["get_change_history"]:

        history_result = _call(
            functions["get_change_history"],
            user_id=user_id,
        )

        if history_result.ok:
            history_rows = _rows(history_result.data)

    # -------------------------------------------------------------
    # A. Overview cards
    # -------------------------------------------------------------

    today = config.CLINIC_TODAY

    booked = (
        int((all_df["status"] == STATUS_BOOKED).sum())
        if not all_df.empty else 0
    )

    cancelled = (
        int((all_df["status"] == STATUS_CANCELLED).sum())
        if not all_df.empty else 0
    )

    today_count = 0

    if not all_df.empty:
        today_count = int(
            (
                (
                    all_df["start"].map(
                        lambda value: (
                            value.date() if value else None
                        )
                    ) == today
                )
                & (all_df["status"] == STATUS_BOOKED)
            ).sum()
        )

    c1, c2, c3, c4 = st.columns(4)

    _card(c1, "Total appointments", len(all_df))
    _card(c2, "Booked", booked)
    _card(c3, "Cancelled", cancelled)

    _card(
        c4,
        "Today's appointments",
        today_count,
        f"Booked on {today.strftime('%a %d %b %Y')}",
    )

    st.write("")

    tab_appointments, tab_history, tab_reset = st.tabs([
        "Appointments",
        "Change history",
        "Reset demo data",
    ])

    # -------------------------------------------------------------
    # B. Appointments and filters
    # -------------------------------------------------------------

    with tab_appointments:

        f1, f2, f3 = st.columns(3)

        doctor_choice = f1.selectbox(
            "Doctor",
            [ALL_DOCTORS] + [
                d["id"] for d in DEMO_DOCTORS
            ],
            format_func=lambda key: (
                "All doctors"
                if key == ALL_DOCTORS
                else (
                    f'{DOCTORS_BY_ID[key]["name"]} - '
                    f'{DOCTORS_BY_ID[key]["speciality"]}'
                )
            ),
            key="rc_doctor",
        )

        use_date = f2.checkbox(
            "Filter by date",
            key="rc_use_date",
        )

        picked_date = f2.date_input(
            "Appointment date",
            value=today,
            disabled=not use_date,
            key="rc_date",
        )

        status_choice = f3.multiselect(
            "Status",
            [STATUS_BOOKED, STATUS_CANCELLED],
            default=[
                STATUS_BOOKED,
                STATUS_CANCELLED,
            ],
            format_func=str.title,
            key="rc_status",
        )

        doctor_id = (
            None
            if doctor_choice == ALL_DOCTORS
            else doctor_choice
        )

        requested_date = (
            picked_date if use_date else None
        )

        view = all_df

        # Filtered query also receives the authenticated user ID.
        if (
            functions["get_all_appointments"]
            and (doctor_id or requested_date)
        ):

            filtered_result = _call(
                functions["get_all_appointments"],
                doctor_id=doctor_id,
                requested_date=requested_date,
                user_id=user_id,
            )

            if filtered_result.ok:
                view = _appointments_df(
                    _rows(filtered_result.data)
                )

            else:
                _backend_error(
                    "Filtered query failed",
                    filtered_result,
                )

                view = pd.DataFrame()

        if not view.empty:
            if status_choice:
                view = view[
                    view["status"].isin(status_choice)
                ]
            else:
                view = view.iloc[0:0]

        if view.empty:

            if all_df.empty:
                st.info(
                    "There are no appointments yet."
                )
            else:
                st.info(
                    "No appointments match the current filters."
                )

        else:

            changes = pd.Series(
                [
                    str(row.get("appointment_id"))
                    for row in history_rows
                ]
            ).value_counts()

            shown = pd.DataFrame({
                "Patient": view["patient"].fillna("-"),
                "Doctor": view["doctor"].fillna("-"),
                "Specialty": view["specialty"].fillna("-"),
                "Date": view["start"].map(
                    lambda value: (
                        value.strftime("%a %d %b %Y")
                        if value else "-"
                    )
                ),
                "Time": view["start"].map(
                    lambda value: (
                        value.strftime("%H:%M")
                        if value else "-"
                    )
                ),
                "Status": (
                    view["status"]
                    .fillna("-")
                    .str.title()
                ),
                "Reason": view["reason"].fillna("-"),
                "Changes": view["id"].map(
                    lambda appointment_id: int(
                        changes.get(str(appointment_id), 0)
                    )
                ),
            })

            st.caption(
                f"{len(shown)} appointment(s) - "
                f"times shown in clinic time ({config.TIMEZONE})"
            )

            st.dataframe(
                shown,
                hide_index=True,
                **_STRETCH,
            )

    # -------------------------------------------------------------
    # C. Change history
    # -------------------------------------------------------------

    with tab_history:

        if functions["get_change_history"] is None:

            st.warning(
                "get_change_history() is unavailable "
                "from the backend."
            )

        elif history_result is not None and not history_result.ok:

            _backend_error(
                "Could not load change history",
                history_result,
            )

        elif not history_rows:

            st.info(
                "No appointment changes have been recorded yet."
            )

        else:

            patient_by_appointment = (
                {
                    str(row["id"]): row["patient"]
                    for _, row in all_df.iterrows()
                }
                if not all_df.empty else {}
            )

            records = []

            for history in history_rows:

                appointment_id = str(
                    _first(history, "appointment_id") or ""
                )

                actor = _first(
                    history,
                    "changed_by_name",
                    "performed_by_name",
                )

                if not actor:
                    raw_actor = _first(
                        history,
                        "changed_by",
                        "performed_by",
                    )

                    actor = (
                        _user_name(str(raw_actor)) or str(raw_actor)
                        if raw_actor else "-"
                    )

                changed_at = _local_dt(
                    _first(
                        history,
                        "changed_at",
                        "timestamp",
                        "created_at",
                    )
                )

                records.append({
                    "_when": changed_at,
                    "Patient": (
                        _first(history, "patient_name")
                        or patient_by_appointment.get(
                            appointment_id,
                            "-",
                        )
                    ),
                    "Appointment": appointment_id[:8] or "-",
                    "Action": str(
                        _first(history, "action") or "-"
                    ).title(),
                    "Previous time": _fmt_dt(
                        _local_dt(
                            _first(
                                history,
                                "old_start",
                                "old_time",
                            )
                        )
                    ),
                    "New time": _fmt_dt(
                        _local_dt(
                            _first(
                                history,
                                "new_start",
                                "new_time",
                            )
                        )
                    ),
                    "Performed by": actor,
                    "Timestamp": _fmt_dt(changed_at),
                })

            history_df = pd.DataFrame(records)

            history_df = (
                history_df
                .sort_values(
                    "_when",
                    ascending=False,
                    na_position="last",
                )
                .drop(columns="_when")
            )

            st.caption(
                f"{len(history_df)} change(s), newest first"
            )

            st.dataframe(
                history_df,
                hide_index=True,
                **_STRETCH,
            )

    # -------------------------------------------------------------
    # D. Reset demo data
    # -------------------------------------------------------------

    with tab_reset:
        _render_reset(functions, user)
