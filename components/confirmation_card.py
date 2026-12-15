"""Confirmation card for a pending appointment proposal.

Owner: Frontend (patient experience).

This component only DISPLAYS a proposal and reports which button was clicked. It never
calls the backend and never changes an appointment: components/chat_interface.py calls
confirm_proposal() / reject_proposal() when this function returns "confirm" / "reject".

Public API
----------
render_confirmation_card(proposal, disabled=False) -> "confirm" | "reject" | None
CONFIRMATION_CSS                                   -> str (injected by pages/patient.py)
"""
from __future__ import annotations

import streamlit as st

from components.appointment_card import format_date_full, format_time, parse_datetime
from components.ui_components import _esc

ACTION_TITLES = {
    "BOOK": "New appointment proposed",
    "RESCHEDULE": "Reschedule proposed",
    "CANCEL": "Cancellation proposed",
}
CONFIRM_LABELS = {
    "BOOK": "Confirm booking",
    "RESCHEDULE": "Confirm reschedule",
    "CANCEL": "Confirm cancellation",
}

CONFIRMATION_CSS = """
.sf-proposal{border:1.5px solid var(--sf-teal);border-radius:14px;background:#F2FBFC;padding:1rem 1.2rem .6rem;
margin:.4rem 0 .6rem;}
.sf-proposal-top{display:flex;justify-content:space-between;align-items:center;gap:.6rem;flex-wrap:wrap;}
.sf-proposal-title{font-weight:800;color:var(--sf-navy);font-size:1.05rem;}
.sf-proposal-tag{background:#fff;border:1px solid var(--sf-teal);color:var(--sf-teal-dark);border-radius:999px;
padding:.1rem .7rem;font-size:.72rem;font-weight:700;letter-spacing:.04em;text-transform:uppercase;}
.sf-proposal-doc{color:var(--sf-navy);font-weight:600;margin-top:.35rem;}
.sf-when{background:#fff;border:1px solid var(--sf-border);border-radius:10px;padding:.55rem .85rem;margin-top:.55rem;}
.sf-when-new{border-color:var(--sf-teal);}
.sf-when-label{font-size:.7rem;font-weight:700;letter-spacing:.08em;text-transform:uppercase;color:var(--sf-muted);}
.sf-when-new .sf-when-label{color:var(--sf-teal-dark);}
.sf-when-value{color:var(--sf-navy);font-weight:600;line-height:1.45;}
.sf-when-old .sf-when-value{color:#6B7B8F;}
.sf-proposal-note{color:var(--sf-muted);font-size:.84rem;margin:.65rem 0 .5rem;}
"""


def _when_block(label: str, value, css: str) -> str:
    """One labelled date/time block; unreadable values are shown honestly, never guessed."""
    dt = parse_datetime(value)
    text = (
        f"{_esc(format_date_full(dt))}<br>{_esc(format_time(dt))}"
        if dt is not None
        else "Date and time not available"
    )
    return (
        f'<div class="sf-when {css}"><div class="sf-when-label">{_esc(label)}</div>'
        f'<div class="sf-when-value">{text}</div></div>'
    )


def _wide_button(label: str, **kwargs) -> bool:
    """Full-width button on both newer (width=) and older (use_container_width=) Streamlit."""
    try:
        return st.button(label, width="stretch", **kwargs)
    except TypeError:
        return st.button(label, use_container_width=True, **kwargs)


def render_confirmation_card(proposal: dict, *, disabled: bool = False) -> str | None:
    """Show a pending proposal with explicit Confirm and Reject buttons.

    Returns "confirm" or "reject" on the run in which the patient clicked a button,
    otherwise None. Widget keys include the proposal id, so a new proposal always gets
    fresh buttons.
    """
    action = str(proposal.get("action", "")).upper()
    pid = str(proposal.get("proposal_id", ""))
    doctor = proposal.get("doctor_name")

    if action == "RESCHEDULE":
        blocks = _when_block("Current appointment", proposal.get("old_start"), "sf-when-old") + _when_block(
            "Proposed new time", proposal.get("new_start"), "sf-when-new"
        )
    elif action == "CANCEL":
        blocks = _when_block("Appointment to cancel", proposal.get("old_start"), "sf-when-new")
    else:  # BOOK
        blocks = _when_block("Proposed appointment", proposal.get("new_start"), "sf-when-new")

    doctor_html = f'<div class="sf-proposal-doc">{_esc(doctor)}</div>' if doctor else ""
    st.markdown(
        '<div class="sf-proposal">'
        '<div class="sf-proposal-top">'
        f'<div class="sf-proposal-title">{_esc(ACTION_TITLES.get(action, "Appointment change proposed"))}</div>'
        '<span class="sf-proposal-tag">Awaiting your confirmation</span></div>'
        f"{doctor_html}{blocks}"
        '<div class="sf-proposal-note">This is only a proposal. Nothing has been saved or changed '
        "until you press Confirm.</div></div>",
        unsafe_allow_html=True,
    )

    confirm_col, reject_col = st.columns(2)
    with confirm_col:
        confirmed = _wide_button(
            CONFIRM_LABELS.get(action, "Confirm"),
            key=f"sf_confirm_{pid}",
            type="primary",
            disabled=disabled,
        )
    with reject_col:
        rejected = _wide_button("Reject", key=f"sf_reject_{pid}", disabled=disabled)

    if confirmed:
        return "confirm"
    if rejected:
        return "reject"
    return None
