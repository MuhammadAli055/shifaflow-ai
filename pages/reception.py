"""ShifaFlow AI - Reception dashboard (pages/reception.py).

Loaded by app.py through the page contract: the shell calls ``render(user=user)``.
This page never calls st.set_page_config and never runs SQL.

Backend interfaces (services/appointment_service.py):
    get_all_appointments(doctor_id=None, requested_date=None)
    get_change_history()
    reset_demo_data(user_id)
All three are expected to return the contract result dict
{"success", "message", "data", "error_code"}; a bare list is also tolerated.

Reception authorization is enforced by the backend (reset_demo_data verifies the
RECEPTION role from the database). The checks in this file only hide the UI.
"""
from __future__ import annotations

import html
from datetime import date, datetime
from typing import Any, Callable, NamedTuple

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
DOCTORS_BY_ID = {d["id"]: d for d in DEMO_DOCTORS}  # official clinic data (contract section 6)

# Streamlit renamed use_container_width -> width="stretch"; support both.
import inspect as _inspect  # noqa: E402

_STRETCH = (
    {"width": "stretch"}
    if "width" in _inspect.signature(st.dataframe).parameters
    else {"use_container_width": True}
)

_CSS = f"""
<style>
  .rc-card {{ background:#fff; border:1px solid #D9E2EC; border-left:5px solid {TEAL};
             border-radius:10px; padding:.85rem 1.1rem; box-shadow:0 1px 4px rgba(11,37,69,.06);
             height:100%; }}
  .rc-card .l {{ font-size:.75rem; font-weight:600; letter-spacing:.05em;
                 text-transform:uppercase; color:{TEAL}; }}
  .rc-card .n {{ font-size:2rem; font-weight:700; line-height:1.15; color:{NAVY}; }}
  .rc-card .s {{ font-size:.75rem; color:#5B6B80; }}
  @media (max-width: 640px) {{ .rc-card .n {{ font-size:1.5rem; }} }}
</style>
"""


# --------------------------------------------------------------------------- #
# Backend access
# --------------------------------------------------------------------------- #
class Res(NamedTuple):
    ok: bool
    data: Any
    message: str
    code: str | None


def _call(fn: Callable, *args, **kwargs) -> Res:
    """Run a backend function and normalise its outcome. Errors are never hidden."""
    try:
        out = fn(*args, **kwargs)
    except Exception as exc:  # noqa: BLE001 - the real error must be shown
        text = getattr(exc, "message", None) or str(exc) or type(exc).__name__
        return Res(False, None, f"{type(exc).__name__}: {text}", getattr(exc, "error_code", None))
    if isinstance(out, dict) and "success" in out:
        return Res(bool(out["success"]), out.get("data"), str(out.get("message") or ""), out.get("error_code"))
    return Res(True, out, "", None)


def _backend() -> tuple[dict[str, Callable | None], str | None]:
    """Import the service lazily so a missing/broken backend shows a message, not a crash."""
    names = ("get_all_appointments", "get_change_history", "reset_demo_data")
    try:
        from services import appointment_service as svc  # type: ignore
    except Exception as exc:  # noqa: BLE001
        return {n: None for n in names}, f"services/appointment_service.py could not be loaded ({type(exc).__name__}: {exc})"
    fns = {n: (getattr(svc, n, None) if callable(getattr(svc, n, None)) else None) for n in names}
    missing = [n for n, f in fns.items() if f is None]
    return fns, (f"Missing in appointment_service: {', '.join(missing)}" if missing else None)


def _rows(data: Any) -> list[dict]:
    if isinstance(data, dict):
        for key in ("appointments", "history", "change_history", "items", "rows"):
            if isinstance(data.get(key), list):
                data = data[key]
                break
    if not isinstance(data, (list, tuple)):
        return []
    out = []
    for r in data:
        try:
            out.append(dict(r))
        except (TypeError, ValueError):
            continue
    return out


@st.cache_data(ttl=60, show_spinner=False)
def _user_name(user_id: str) -> str | None:
    """Resolve a users.id to a display name through auth_service.get_user_by_id."""
    try:
        from services.auth_service import get_user_by_id

        u = get_user_by_id(user_id)
        return u["name"] if u else None
    except Exception:  # noqa: BLE001 - a name lookup must never break the page
        return None


# --------------------------------------------------------------------------- #
# Normalisation (timestamptz arrives as aware UTC; display in clinic time)
# --------------------------------------------------------------------------- #
def _first(row: dict, *keys: str) -> Any:
    for k in keys:
        v = row.get(k)
        if v not in (None, ""):
            return v
    return None


def _local_dt(value: Any) -> datetime | None:
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return None
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None:  # naive values are assumed to be clinic-local already
        value = value.replace(tzinfo=config.CLINIC_TZ)
    return value.astimezone(config.CLINIC_TZ)


def _fmt_dt(dt: datetime | None) -> str:
    return dt.strftime("%a %d %b %Y, %H:%M") if dt else "-"


def _appointments_df(rows: list[dict]) -> pd.DataFrame:
    cols = ["id", "patient", "doctor_id", "doctor", "specialty", "start", "status", "reason"]
    recs = []
    for r in rows:
        did = _first(r, "doctor_id")
        known = DOCTORS_BY_ID.get(str(did), {})
        recs.append({
            "id": _first(r, "appointment_id", "id"),
            "patient": _first(r, "patient_name", "patient"),
            "doctor_id": str(did) if did else None,
            "doctor": _first(r, "doctor_name", "doctor") or known.get("name"),
            "specialty": _first(r, "speciality", "specialty", "doctor_speciality") or known.get("speciality"),
            "start": _local_dt(_first(r, "start_time", "appointment_start")),
            "status": str(_first(r, "status") or "").upper() or None,
            "reason": _first(r, "reason"),
        })
    df = pd.DataFrame(recs, columns=cols)
    return df.sort_values("start", na_position="last").reset_index(drop=True) if len(df) else df


# --------------------------------------------------------------------------- #
# UI helpers
# --------------------------------------------------------------------------- #
def _card(col, label: str, value: Any, sub: str = "") -> None:
    col.markdown(
        f'<div class="rc-card"><div class="l">{html.escape(label)}</div>'
        f'<div class="n">{html.escape(str(value))}</div>'
        f'<div class="s">{html.escape(sub)}</div></div>',
        unsafe_allow_html=True,
    )


def _is_reception(user: dict | None) -> bool:
    return bool(user) and str(user.get("role", "")).strip().upper() == ROLE_RECEPTION


def _backend_error(prefix: str, res: Res) -> None:
    code = f" [{res.code}]" if res.code else ""
    st.error(f"{prefix}{code}: {res.message or 'No message returned by the backend.'}")


def _do_reset(reset_fn: Callable, user_id: str) -> None:
    """Button callback: runs before widgets are re-created, then the page reruns."""
    if not _is_reception(get_current_user()):
        st.session_state["rc_reset_result"] = Res(False, None, "Reception role required.", "UNAUTHORIZED")
        return
    st.session_state["rc_reset_result"] = _call(reset_fn, user_id)
    st.session_state["rc_reset_ack"] = False
    st.session_state["rc_reset_text"] = ""


def _render_reset(fns: dict, user: dict) -> None:
    st.subheader("Reset Demo Data")
    st.warning(
        "**This cannot be undone.** Resetting deletes ALL appointments, change history, chat "
        "messages and pending proposals, then restores the 3 original demo appointments. "
        "Users, doctors and schedules are kept."
    )
    reset_fn = fns["reset_demo_data"]
    if reset_fn is None:
        st.error("Dependency missing: `reset_demo_data(user_id)` is not available from the backend.")
    else:
        ack = st.checkbox("I understand that all current appointment data will be replaced.", key="rc_reset_ack")
        typed = st.text_input("Type RESET to confirm", key="rc_reset_text")
        st.button(
            "Reset Demo Data",
            type="primary",
            disabled=not (ack and typed.strip() == "RESET"),
            key="rc_reset_btn",
            on_click=_do_reset,
            args=(reset_fn, str(user.get("id"))),
        )

    res: Res | None = st.session_state.get("rc_reset_result")
    if res is not None:
        if res.ok:
            st.success(res.message or "Demo data reset.")
            if res.data is not None:
                st.json(res.data if isinstance(res.data, (dict, list)) else {"result": str(res.data)})
        else:
            _backend_error("Reset failed", res)


# --------------------------------------------------------------------------- #
# Page entry point (called by app.py)
# --------------------------------------------------------------------------- #
def render(user: dict | None = None) -> None:
    user = user or get_current_user()
    st.markdown(_CSS, unsafe_allow_html=True)
    st.title("Reception Dashboard")
    st.caption(f"{CLINIC_NAME} - appointment administration")

    if not user:
        st.warning("Please sign in to continue.")
        return
    if not _is_reception(user):
        st.error("Access denied. This section is only available to reception staff.")
        return

    fns, dependency_problem = _backend()
    if dependency_problem:
        st.error(f"Backend dependency: {dependency_problem}")

    # One unfiltered load drives the overview cards and the filter-independent lookups.
    all_df = pd.DataFrame()
    if fns["get_all_appointments"]:
        with st.spinner("Loading appointments..."):
            res = _call(fns["get_all_appointments"])
        if res.ok:
            all_df = _appointments_df(_rows(res.data))
        else:
            _backend_error("Could not load appointments", res)

    history_rows: list[dict] = []
    history_res: Res | None = None
    if fns["get_change_history"]:
        history_res = _call(fns["get_change_history"])
        if history_res.ok:
            history_rows = _rows(history_res.data)

    # ---- A. overview -------------------------------------------------------
    today = config.CLINIC_TODAY
    booked = int((all_df["status"] == STATUS_BOOKED).sum()) if len(all_df) else 0
    cancelled = int((all_df["status"] == STATUS_CANCELLED).sum()) if len(all_df) else 0
    today_n = (
        int(((all_df["start"].map(lambda d: d.date() if d else None) == today) & (all_df["status"] == STATUS_BOOKED)).sum())
        if len(all_df) else 0
    )
    c1, c2, c3, c4 = st.columns(4)
    _card(c1, "Total appointments", len(all_df))
    _card(c2, "Booked", booked)
    _card(c3, "Cancelled", cancelled)
    _card(c4, "Today's appointments", today_n, f"Booked on {today.strftime('%a %d %b %Y')}")
    st.write("")

    tab_appts, tab_hist, tab_reset = st.tabs(["Appointments", "Change history", "Reset demo data"])

    # ---- B + C. appointments with filters ---------------------------------
    with tab_appts:
        f1, f2, f3 = st.columns(3)
        doc_choice = f1.selectbox(
            "Doctor",
            [ALL_DOCTORS] + [d["id"] for d in DEMO_DOCTORS],
            format_func=lambda k: "All doctors" if k == ALL_DOCTORS else f'{DOCTORS_BY_ID[k]["name"]} - {DOCTORS_BY_ID[k]["speciality"]}',
            key="rc_doctor",
        )
        use_date = f2.checkbox("Filter by date", key="rc_use_date")
        picked = f2.date_input("Appointment date", value=today, disabled=not use_date, key="rc_date")
        status_choice = f3.multiselect(
            "Status", [STATUS_BOOKED, STATUS_CANCELLED], default=[STATUS_BOOKED, STATUS_CANCELLED],
            format_func=str.title, key="rc_status",
        )

        doctor_id = None if doc_choice == ALL_DOCTORS else doc_choice
        requested = picked if use_date else None
        view = all_df
        if fns["get_all_appointments"] and (doctor_id or requested):
            fres = _call(fns["get_all_appointments"], doctor_id=doctor_id, requested_date=requested)
            if fres.ok:
                view = _appointments_df(_rows(fres.data))
            else:
                _backend_error("Filtered query failed", fres)
                view = pd.DataFrame()
        if len(view):
            view = view[view["status"].isin(status_choice)] if status_choice else view.iloc[0:0]

        if view.empty:
            st.info("No appointments match the current filters." if len(all_df) else "There are no appointments yet.")
        else:
            changes = pd.Series([str(r.get("appointment_id")) for r in history_rows]).value_counts()
            shown = pd.DataFrame({
                "Patient": view["patient"].fillna("-"),
                "Doctor": view["doctor"].fillna("-"),
                "Specialty": view["specialty"].fillna("-"),
                "Date": view["start"].map(lambda d: d.strftime("%a %d %b %Y") if d else "-"),
                "Time": view["start"].map(lambda d: d.strftime("%H:%M") if d else "-"),
                "Status": view["status"].fillna("-").str.title(),
                "Reason": view["reason"].fillna("-"),
                "Changes": view["id"].map(lambda i: int(changes.get(str(i), 0))),
            })
            st.caption(f"{len(shown)} appointment(s) - times shown in clinic time ({config.TIMEZONE})")
            st.dataframe(shown, hide_index=True, **_STRETCH)

    # ---- D. change history -------------------------------------------------
    with tab_hist:
        if fns["get_change_history"] is None:
            st.warning(
                "Dependency missing: `get_change_history()` is not available from the backend yet. "
                "No history is shown and nothing has been made up."
            )
        elif history_res is not None and not history_res.ok:
            _backend_error("Could not load change history", history_res)
        elif not history_rows:
            st.info("No appointment changes have been recorded yet.")
        else:
            patient_by_appt = {str(r["id"]): r["patient"] for _, r in all_df.iterrows()} if len(all_df) else {}
            recs = []
            for h in history_rows:
                appt_id = str(_first(h, "appointment_id") or "")
                actor = _first(h, "changed_by_name", "performed_by_name")
                if not actor:
                    raw = _first(h, "changed_by", "performed_by")
                    actor = (_user_name(str(raw)) or str(raw)) if raw else "-"
                when = _local_dt(_first(h, "changed_at", "timestamp", "created_at"))
                recs.append({
                    "_when": when,
                    "Patient": _first(h, "patient_name") or patient_by_appt.get(appt_id, "-"),
                    "Appointment": appt_id[:8] or "-",
                    "Action": str(_first(h, "action") or "-").title(),
                    "Previous time": _fmt_dt(_local_dt(_first(h, "old_start", "old_time"))),
                    "New time": _fmt_dt(_local_dt(_first(h, "new_start", "new_time"))),
                    "Performed by": actor,
                    "Timestamp": _fmt_dt(when),
                })
            hist = pd.DataFrame(recs)
            hist = hist.sort_values("_when", ascending=False, na_position="last").drop(columns="_when")
            st.caption(f"{len(hist)} change(s), newest first")
            st.dataframe(hist, hide_index=True, **_STRETCH)

    # ---- E. reset ------------------------------------------------------------
    with tab_reset:
        _render_reset(fns, user)
