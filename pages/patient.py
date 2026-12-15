"""Patient page: AI chat on the left, the patient's own appointments on the right.

Owner: Frontend (patient experience).

Entry point (discovered by app.py): render(user). Do NOT call st.set_page_config here.
Navigation, the brand header, the clinic date and Sign out come from the existing shell
(components/sidebar.py, components/ui_components.py).

BACKEND DEPENDENCIES (see components/chat_interface.py for how they are loaded):
  process_patient_message, get_my_appointments, confirm_proposal, reject_proposal
"""
from __future__ import annotations

import streamlit as st

from components.appointment_card import APPOINTMENT_CSS, render_appointment_list
from components.chat_interface import fetch_my_appointments, render_chat_panel
from components.confirmation_card import CONFIRMATION_CSS
from components.ui_components import (
    ROLE_PATIENT,
    loading,
    page_header,
    require_role,
    section_heading,
    status_message,
)

PAGE_CSS = """
.sf-help{background:var(--sf-soft);border:1px solid var(--sf-border);border-left:4px solid var(--sf-teal);
border-radius:14px;padding:.9rem 1.1rem;margin-top:1rem;color:#25364D;font-size:.9rem;line-height:1.5;}
.sf-help b{color:var(--sf-navy);}
[data-testid="stChatInput"]{border-radius:12px;}
"""


def _render_appointments_panel(user_id: str) -> None:
    title_col, refresh_col = st.columns([3, 2], vertical_alignment="bottom")
    with title_col:
        section_heading("Your appointments")
    with refresh_col:
        st.button("Refresh", key="sf_refresh_appointments")  # any click reruns and reloads from the database

    with loading("Loading your appointments..."):
        appointments, error = fetch_my_appointments(user_id)

    if error:
        status_message("error", error)
    else:
        render_appointment_list(appointments or [])

    st.markdown(
        '<div class="sf-help"><b>Need help?</b><br>Tell the assistant what you need. Any booking, '
        "change or cancellation is shown to you first and is saved only after you confirm.</div>",
        unsafe_allow_html=True,
    )


def render(user: dict | None = None) -> None:
    # The identity always comes from the authenticated session, never from this argument
    # or from anything typed in the chat.
    current = require_role(ROLE_PATIENT)
    user_id = str(current["id"])
    name = str(current.get("name") or "Patient")

    st.markdown(f"<style>{APPOINTMENT_CSS}{CONFIRMATION_CSS}{PAGE_CSS}</style>", unsafe_allow_html=True)

    page_header(
        f"Welcome, {name}",
        "Ask about your appointments in English or Roman Urdu. Nothing changes until you confirm.",
        eyebrow="Patient portal",
    )

    chat_col, appointments_col = st.columns([3, 2], gap="large")
    with chat_col:
        section_heading("Your AI health assistant")
        render_chat_panel(user_id)
    with appointments_col:
        _render_appointments_panel(user_id)
