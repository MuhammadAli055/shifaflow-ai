"""ShifaFlow AI - Streamlit application shell (login, session, navigation).

Run with:  streamlit run app.py

INTEGRATION DEPENDENCIES (owned by other engineers):
  * services/auth_service.py  ->  authenticate_user(email, password) -> dict | None
                                  (may raise DatabaseError)           [Backend]
  * pages/patient.py          ->  patient UI                          [Patient chat engineer]
  * pages/reception.py        ->  reception UI                        [Reception engineer]

Page module contract (first match wins): a top-level function named render / show /
main / run / app (or render_<page>, render_<page>_page, show_<page>, <page>_page).
It may take no arguments, a single `user` argument, or `user=`. A page that is a plain
script with no such function is executed top-to-bottom on every run instead.
Pages must NOT call st.set_page_config (the shell already did).
"""
from __future__ import annotations

import ast
import importlib
import importlib.util
import inspect
import runpy
import sys
from pathlib import Path

import streamlit as st

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

st.set_page_config(
    page_title="ShifaFlow AI | ShifaCare Family Clinic",
    page_icon="🩺",
    layout="wide",
    initial_sidebar_state="auto",
)

from components.sidebar import allowed_pages, render_sidebar  # noqa: E402
from components.ui_components import (  # noqa: E402
    CLINIC_NAME,
    ROLE_PATIENT,
    ROLE_RECEPTION,
    brand_html,
    format_clinic_date,
    get_current_user,
    init_session_state,
    inject_global_css,
    is_authenticated,
    loading,
    render_topbar,
    set_session_user,
    status_message,
    _esc,
)

PAGE_MODULES = {"patient": "pages.patient", "reception": "pages.reception"}
VALID_ROLES = {ROLE_PATIENT, ROLE_RECEPTION}


# --------------------------------------------------------------------------- #
# Authentication (integration with services/auth_service.py)
# --------------------------------------------------------------------------- #
def _is_database_error(exc: BaseException) -> bool:
    """True for the backend's DatabaseError wherever it is defined."""
    return any(c.__name__ == "DatabaseError" for c in type(exc).__mro__)


def _attempt_login(email: str, password: str) -> str | None:
    """Try to sign in. Returns an error message, or None after a successful login."""
    email = (email or "").strip()
    if not email or not password:
        return "Please enter both your email and password."

    # Lazy import: the app still starts, and recovers, if the backend is not ready yet.
    try:
        from services.auth_service import authenticate_user  # type: ignore
    except Exception as exc:  # ImportError, or an import-time config failure
        return (
            "Sign-in is temporarily unavailable: the authentication service could not "
            f"be loaded ({type(exc).__name__}). Please contact the clinic administrator."
        )

    try:
        with loading("Signing you in..."):
            user = authenticate_user(email, password)
    except Exception as exc:
        if _is_database_error(exc):
            return "We cannot reach the clinic database right now. Please try again in a moment."
        return "Something went wrong while signing you in. Please try again."

    if not user:
        return "Incorrect email or password. Please check your details and try again."

    if (
        not isinstance(user, dict)
        or not user.get("id")
        or str(user.get("role", "")).strip().upper() not in VALID_ROLES
    ):
        return "Your account is not set up for ShifaFlow AI. Please contact the clinic."

    user = dict(user)
    user.setdefault("name", email)
    set_session_user(user)
    return None


# --------------------------------------------------------------------------- #
# Login screen
# --------------------------------------------------------------------------- #
def render_login() -> None:
    _, centre, _ = st.columns([1, 1.4, 1])
    with centre:
        st.markdown(
            '<div class="sf-login-hero">'
            f"{brand_html(None)}"
            f'<div class="sf-login-clinic">{_esc(CLINIC_NAME)}</div>'
            f'<div class="sf-login-date">{_esc(format_clinic_date())}.</div>'
            "</div>",
            unsafe_allow_html=True,
        )
        error = None
        # No widget keys: the password never gets a name in st.session_state, and the
        # widgets (with their state) are discarded as soon as the login screen is left.
        with st.form("sf_login_form"):
            email = st.text_input("Email address", placeholder="name@example.com")
            password = st.text_input("Password", type="password")
            submitted = st.form_submit_button("Sign in", type="primary")
        if submitted:
            error = _attempt_login(email, password)
            if error is None:
                st.rerun()
        if error:
            status_message("error", error)
        st.caption("Secure sign-in for ShifaCare patients and reception staff.")


# --------------------------------------------------------------------------- #
# Page loading (safe imports for pages owned by other engineers)
# --------------------------------------------------------------------------- #
def _entry_candidates(page_key: str) -> list[str]:
    return [
        "render", "show", "main", "run", "app",
        f"render_{page_key}", f"render_{page_key}_page",
        f"show_{page_key}", f"{page_key}_page",
    ]


def _call_entry(fn, user: dict) -> None:
    params = inspect.signature(fn).parameters
    if "user" in params:
        fn(user=user)
    elif any(
        p.default is p.empty and p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)
        for p in params.values()
    ):
        fn(user)
    else:
        fn()


def _load_page(page_key: str, user: dict) -> None:
    module_name = PAGE_MODULES.get(page_key)
    if module_name is None:
        status_message("error", "That page does not exist.")
        return

    try:
        spec = importlib.util.find_spec(module_name)
    except ModuleNotFoundError:
        spec = None
    if spec is None or not spec.origin or not Path(spec.origin).exists():
        status_message(
            "warning",
            f"This section is not available yet. Integration pending: `pages/{page_key}.py` "
            "has not been added by its owner.",
        )
        return

    try:
        tree = ast.parse(Path(spec.origin).read_text(encoding="utf-8"))
        defined = {n.name for n in tree.body if isinstance(n, ast.FunctionDef)}
        entry = next((n for n in _entry_candidates(page_key) if n in defined), None)
        if entry:
            module = importlib.import_module(module_name)
            _call_entry(getattr(module, entry), user)
        else:
            runpy.run_path(spec.origin, run_name="__main__")
    except Exception as exc:  # page bugs must not take the whole shell down
        status_message("error", f"This section could not be displayed ({type(exc).__name__}).")
        with st.expander("Technical details"):
            st.exception(exc)


# --------------------------------------------------------------------------- #
# Authenticated shell + router
# --------------------------------------------------------------------------- #
def render_shell(user: dict) -> None:
    page_key = render_sidebar(user)
    render_topbar()
    role = str(user.get("role", "")).upper()
    if page_key is None or page_key not in {k for k, _ in allowed_pages(role)}:
        status_message("error", "Your account does not have access to any section.")
        return
    _load_page(page_key, user)


def router() -> None:
    init_session_state()
    if is_authenticated():
        render_shell(get_current_user())  # type: ignore[arg-type]
    else:
        render_login()


def main() -> None:
    inject_global_css()
    # Using st.navigation disables Streamlit's automatic pages/ discovery, so nobody can
    # open /reception directly and bypass the login or the role check.
    page = st.Page(router, title="ShifaFlow AI", default=True)
    try:
        nav = st.navigation([page], position="hidden")
    except TypeError:  # older Streamlit without position=; the CSS hides the nav anyway
        nav = st.navigation([page])
    nav.run()


main()
