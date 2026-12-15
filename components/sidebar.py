"""Role-aware sidebar navigation and logout for ShifaFlow AI.

Owner: Frontend Account 1 (application shell).
"""
from __future__ import annotations

import streamlit as st

from components.ui_components import (
    KEY_PAGE,
    ROLE_LABELS,
    ROLE_PATIENT,
    ROLE_RECEPTION,
    _esc,
    brand_html,
    clear_session,
    format_clinic_date,
)

# role -> ordered list of (page_key, label). page_key maps to pages/<page_key>.py
NAV_ITEMS: dict[str, list[tuple[str, str]]] = {
    ROLE_PATIENT: [("patient", "Patient Portal")],
    ROLE_RECEPTION: [("reception", "Reception Dashboard")],
}


def allowed_pages(role: str | None) -> list[tuple[str, str]]:
    """Pages a role may see. Unknown roles get nothing."""
    return NAV_ITEMS.get((role or "").upper(), [])


def logout() -> None:
    """Clear all session state and return to the login screen."""
    clear_session()
    st.rerun()


def render_sidebar(user: dict) -> str | None:
    """Draw the sidebar and return the selected page key (None if no access)."""
    role = str(user.get("role", "")).upper()
    pages = allowed_pages(role)
    keys = [k for k, _ in pages]
    labels = dict(pages)

    # Sanitise before the radio is created: a stale/foreign page can never be selected.
    if st.session_state.get(KEY_PAGE) not in keys:
        st.session_state[KEY_PAGE] = keys[0] if keys else None

    with st.sidebar:
        st.markdown(brand_html(), unsafe_allow_html=True)
        st.markdown(
            '<div class="sf-user">'
            f'<div class="sf-user-name">{_esc(user.get("name", "User"))}</div>'
            f'<span class="sf-badge">{_esc(ROLE_LABELS.get(role, role.title()))}</span>'
            "</div>",
            unsafe_allow_html=True,
        )
        st.markdown('<div class="sf-side-label">Navigation</div>', unsafe_allow_html=True)
        selected = None
        if keys:
            selected = st.radio(
                "Navigation",
                options=keys,
                format_func=lambda k: labels[k],
                key=KEY_PAGE,
                label_visibility="collapsed",
            )
        st.markdown(
            f'<div class="sf-side-label">Clinic date</div><div>{_esc(format_clinic_date())}</div>',
            unsafe_allow_html=True,
        )
        st.markdown("<br>", unsafe_allow_html=True)
        if st.button("Sign out", key="sf_logout"):
            logout()
    return selected
