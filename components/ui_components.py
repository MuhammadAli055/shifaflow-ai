"""Shared UI components, global theme and session helpers for ShifaFlow AI.

Owner: Frontend Account 1 (application shell).
Other frontend modules may import from here, e.g.::

    from components.ui_components import page_header, status_message, require_role
"""
from __future__ import annotations

import html
from datetime import date

import streamlit as st

# --------------------------------------------------------------------------- #
# Constants
# --------------------------------------------------------------------------- #
APP_NAME = "ShifaFlow AI"
CLINIC_NAME = "ShifaCare Family Clinic"
CLINIC_DATE = date(2026, 12, 15)  # Fixed clinic date from the project contract.

ROLE_PATIENT = "PATIENT"
ROLE_RECEPTION = "RECEPTION"
ROLE_LABELS = {ROLE_PATIENT: "Patient", ROLE_RECEPTION: "Reception"}

# Stable session-state keys.
KEY_AUTH = "authenticated"
KEY_USER = "user"
KEY_USER_ID = "user_id"
KEY_ROLE = "user_role"
KEY_PAGE = "current_page"

_SESSION_DEFAULTS = {
    KEY_AUTH: False,
    KEY_USER: None,
    KEY_USER_ID: None,
    KEY_ROLE: None,
    KEY_PAGE: None,
}

# Never copied into session state, even if the backend returns them.
_SENSITIVE_USER_FIELDS = {"password", "password_hash", "hashed_password", "pwd", "secret"}


def format_clinic_date(d: date | None = None) -> str:
    """Return e.g. 'Tuesday, 15 December 2026'."""
    d = d or CLINIC_DATE
    return f"{d:%A}, {d.day} {d:%B %Y}"


# --------------------------------------------------------------------------- #
# Session helpers
# --------------------------------------------------------------------------- #
def init_session_state() -> None:
    """Create missing keys only. Never resets an existing login."""
    for key, default in _SESSION_DEFAULTS.items():
        st.session_state.setdefault(key, default)


def is_authenticated() -> bool:
    return bool(st.session_state.get(KEY_AUTH)) and bool(st.session_state.get(KEY_USER))


def get_current_user() -> dict | None:
    return st.session_state.get(KEY_USER) if is_authenticated() else None


def get_user_role() -> str | None:
    return st.session_state.get(KEY_ROLE) if is_authenticated() else None


def set_session_user(user: dict) -> None:
    """Store the authenticated identity (never a password)."""
    clean = {k: v for k, v in user.items() if k.lower() not in _SENSITIVE_USER_FIELDS}
    clean["role"] = str(clean["role"]).strip().upper()
    st.session_state[KEY_AUTH] = True
    st.session_state[KEY_USER] = clean
    st.session_state[KEY_USER_ID] = clean.get("id")
    st.session_state[KEY_ROLE] = clean["role"]
    st.session_state[KEY_PAGE] = None


def clear_session() -> None:
    """Remove everything, so no patient data leaks to the next user."""
    st.session_state.clear()


def require_role(*roles: str) -> dict:
    """Guard for page modules. Stops the script unless the user holds a role.

    Usage at the top of a page::

        user = require_role("RECEPTION")
    """
    if not is_authenticated():
        st.error("Please sign in to continue.")
        st.stop()
    allowed = {r.strip().upper() for r in roles}
    if get_user_role() not in allowed:
        st.error("Access denied. Your account does not have permission to view this page.")
        st.stop()
    return get_current_user()  # type: ignore[return-value]


# --------------------------------------------------------------------------- #
# Global CSS ("Clinical Luxury")
# --------------------------------------------------------------------------- #
_GLOBAL_CSS = """
:root{--sf-navy:#0B2545;--sf-navy-2:#13315C;--sf-teal:#0E9AA7;--sf-teal-dark:#0B7C87;
--sf-border:#E1E8F0;--sf-muted:#5B6B7F;--sf-soft:#F4F8FB;--sf-radius:14px;}
html,body,[data-testid="stApp"],[data-testid="stAppViewContainer"],[data-testid="stMain"]{background:#fff;color:var(--sf-navy);}
html,body,[class*="css"],.stMarkdown,button,input,textarea{font-family:-apple-system,"Segoe UI",Inter,Roboto,"Helvetica Neue",Arial,sans-serif;}
h1,h2,h3,h4,h5{color:var(--sf-navy);letter-spacing:-0.01em;}
.block-container{max-width:1180px;padding-top:2rem;padding-bottom:4rem;}
#MainMenu,footer{visibility:hidden;}
[data-testid="stSidebarNav"]{display:none;}
button[data-testid="stBaseButton-primary"],button[data-testid="stBaseButton-primaryFormSubmit"],
button[kind="primary"],button[kind="primaryFormSubmit"]{background:var(--sf-teal);border:1px solid var(--sf-teal);color:#fff;
border-radius:10px;font-weight:600;padding:.55rem 1.1rem;width:100%;transition:background .15s;}
button[data-testid="stBaseButton-primary"]:hover,button[data-testid="stBaseButton-primaryFormSubmit"]:hover,
button[kind="primary"]:hover,button[kind="primaryFormSubmit"]:hover{background:var(--sf-teal-dark);border-color:var(--sf-teal-dark);color:#fff;}
button[data-testid="stBaseButton-secondary"],button[kind="secondary"]{border-radius:10px;border:1px solid var(--sf-border);color:var(--sf-navy);font-weight:600;}
div[data-baseweb="input"],div[data-baseweb="textarea"]{border-radius:10px;}
div[data-baseweb="input"]:focus-within,div[data-baseweb="textarea"]:focus-within{border-color:var(--sf-teal)!important;}
[data-testid="stForm"]{border:1px solid var(--sf-border);border-radius:var(--sf-radius);padding:1.4rem;box-shadow:0 2px 12px rgba(11,37,69,.05);}
[data-testid="stSidebar"]{background:var(--sf-navy);}
[data-testid="stSidebar"] *{color:#E8F1F8;}
[data-testid="stSidebar"] .sf-brand-name{color:#fff;}
[data-testid="stSidebar"] .sf-brand-name span{color:#5CD6E0;}
[data-testid="stSidebar"] .sf-brand-sub,[data-testid="stSidebar"] .sf-side-label{color:#9FB6CC;}
[data-testid="stSidebar"] .stButton>button{width:100%;background:transparent;border:1px solid rgba(255,255,255,.35);color:#fff;}
[data-testid="stSidebar"] .stButton>button:hover{background:rgba(255,255,255,.1);border-color:#fff;}
.sf-brand{display:flex;align-items:center;gap:.75rem;}
.sf-logo{width:2.4rem;height:2.4rem;border-radius:12px;background:var(--sf-teal);color:#fff;display:flex;
align-items:center;justify-content:center;font-weight:800;font-size:1.25rem;flex:0 0 auto;}
.sf-brand-name{font-weight:800;font-size:1.25rem;line-height:1.1;color:var(--sf-navy);}
.sf-brand-name span{color:var(--sf-teal);}
.sf-brand-sub{font-size:.78rem;color:var(--sf-muted);}
.sf-side-label{font-size:.7rem;font-weight:700;letter-spacing:.08em;text-transform:uppercase;margin:1.1rem 0 .35rem;}
.sf-user{background:rgba(255,255,255,.08);border:1px solid rgba(255,255,255,.16);border-radius:12px;padding:.8rem .95rem;margin-top:1rem;}
.sf-user-name{font-weight:700;font-size:.98rem;margin-bottom:.35rem;word-break:break-word;}
.sf-badge{display:inline-block;background:var(--sf-teal);color:#fff;border-radius:999px;padding:.1rem .65rem;
font-size:.7rem;font-weight:700;letter-spacing:.05em;text-transform:uppercase;}
.sf-topbar{display:flex;justify-content:space-between;align-items:center;gap:1rem;flex-wrap:wrap;
border-bottom:1px solid var(--sf-border);padding:.1rem 0 .9rem;margin-bottom:1.4rem;}
.sf-topbar-title{font-weight:700;color:var(--sf-navy);}
.sf-topbar-title span{color:var(--sf-teal);}
.sf-date{background:var(--sf-soft);border:1px solid var(--sf-border);color:var(--sf-navy);border-radius:999px;
padding:.3rem .9rem;font-size:.85rem;font-weight:600;}
.sf-eyebrow{color:var(--sf-teal);font-size:.75rem;font-weight:700;letter-spacing:.09em;text-transform:uppercase;margin-bottom:.2rem;}
.sf-page-title{font-size:1.9rem;font-weight:800;color:var(--sf-navy);line-height:1.2;}
.sf-page-sub{color:var(--sf-muted);margin-top:.3rem;font-size:1rem;}
.sf-section{margin:1.6rem 0 .8rem;}
.sf-section-title{font-size:1.15rem;font-weight:700;color:var(--sf-navy);padding-bottom:.35rem;border-bottom:2px solid var(--sf-teal);display:inline-block;}
.sf-section-cap{color:var(--sf-muted);font-size:.88rem;margin-top:.35rem;}
.sf-card{border:1px solid var(--sf-border);border-radius:var(--sf-radius);padding:1.1rem 1.25rem;background:#fff;
box-shadow:0 1px 3px rgba(11,37,69,.05);margin-bottom:1rem;}
.sf-card-accent{border-left:4px solid var(--sf-teal);}
.sf-card-title{font-weight:700;color:var(--sf-navy);margin-bottom:.3rem;}
.sf-card-body{color:#25364D;line-height:1.55;}
.sf-card-foot{color:var(--sf-muted);font-size:.82rem;margin-top:.6rem;}
.sf-empty{text-align:center;border:1px dashed #C7D3E0;background:var(--sf-soft);border-radius:var(--sf-radius);padding:2.2rem 1.2rem;margin:1rem 0;}
.sf-empty-title{font-weight:700;color:var(--sf-navy);font-size:1.05rem;}
.sf-empty-msg{color:var(--sf-muted);margin-top:.3rem;}
.sf-login-hero{text-align:center;margin:1rem 0 1.4rem;}
.sf-login-hero .sf-brand{justify-content:center;}
.sf-login-clinic{color:var(--sf-navy);font-weight:600;margin-top:.9rem;}
.sf-login-date{color:var(--sf-muted);font-size:.9rem;margin-top:.15rem;}
@media (max-width:640px){
.block-container{padding:1rem 1rem 3rem;}
.sf-page-title{font-size:1.5rem;}
.sf-topbar{flex-direction:column;align-items:flex-start;}
}
"""


def inject_global_css() -> None:
    """Inject the Clinical Luxury theme. Call once per run, near the top of app.py."""
    st.markdown(f"<style>{_GLOBAL_CSS}</style>", unsafe_allow_html=True)


# --------------------------------------------------------------------------- #
# Components
# --------------------------------------------------------------------------- #
def _esc(text: object) -> str:
    return html.escape(str(text), quote=True)


def brand_html(subtitle: str | None = CLINIC_NAME) -> str:
    sub = f'<div class="sf-brand-sub">{_esc(subtitle)}</div>' if subtitle else ""
    return (
        '<div class="sf-brand"><div class="sf-logo">+</div><div>'
        '<div class="sf-brand-name">ShifaFlow <span>AI</span></div>'
        f"{sub}</div></div>"
    )


def render_brand(subtitle: str | None = CLINIC_NAME) -> None:
    st.markdown(brand_html(subtitle), unsafe_allow_html=True)


def render_topbar() -> None:
    """Slim clinic banner with the clinic date, shown on every authenticated page."""
    st.markdown(
        '<div class="sf-topbar">'
        f'<div class="sf-topbar-title">ShifaFlow <span>AI</span> &middot; {_esc(CLINIC_NAME)}</div>'
        f'<div class="sf-date">{_esc(format_clinic_date())}</div>'
        "</div>",
        unsafe_allow_html=True,
    )


def page_header(title: str, subtitle: str | None = None, eyebrow: str | None = None) -> None:
    parts = []
    if eyebrow:
        parts.append(f'<div class="sf-eyebrow">{_esc(eyebrow)}</div>')
    parts.append(f'<div class="sf-page-title">{_esc(title)}</div>')
    if subtitle:
        parts.append(f'<div class="sf-page-sub">{_esc(subtitle)}</div>')
    st.markdown("<div>" + "".join(parts) + "</div>", unsafe_allow_html=True)


def section_heading(title: str, caption: str | None = None) -> None:
    cap = f'<div class="sf-section-cap">{_esc(caption)}</div>' if caption else ""
    st.markdown(
        f'<div class="sf-section"><div class="sf-section-title">{_esc(title)}</div>{cap}</div>',
        unsafe_allow_html=True,
    )


def status_message(kind: str, message: str) -> None:
    """kind: 'success' | 'warning' | 'error' | 'info'."""
    {"success": st.success, "warning": st.warning, "error": st.error}.get(kind, st.info)(message)


def loading(text: str = "Loading..."):
    """Context manager: ``with loading('Checking availability...'): ...``"""
    return st.spinner(text)


def info_card(
    title: str,
    body: str,
    footer: str | None = None,
    accent: bool = False,
    allow_html: bool = False,
) -> None:
    """Rounded, subtly bordered card. Text is HTML-escaped unless allow_html=True."""
    body_html = body if allow_html else _esc(body).replace("\n", "<br>")
    foot = f'<div class="sf-card-foot">{_esc(footer)}</div>' if footer else ""
    cls = "sf-card sf-card-accent" if accent else "sf-card"
    st.markdown(
        f'<div class="{cls}"><div class="sf-card-title">{_esc(title)}</div>'
        f'<div class="sf-card-body">{body_html}</div>{foot}</div>',
        unsafe_allow_html=True,
    )


def empty_state(title: str, message: str = "") -> None:
    msg = f'<div class="sf-empty-msg">{_esc(message)}</div>' if message else ""
    st.markdown(
        f'<div class="sf-empty"><div class="sf-empty-title">{_esc(title)}</div>{msg}</div>',
        unsafe_allow_html=True,
    )
