"""Chat interface and backend adapter for the ShifaFlow AI patient page.

Owner: Frontend (patient experience).

BACKEND DEPENDENCIES (all imported lazily, so the page still loads if one is missing)
  services.chat_service.process_patient_message(user_id, message, conversation_context) -> dict
  get_my_appointments(user_id) -> list[dict]
  confirm_proposal(user_id, proposal_id) -> dict
  reject_proposal(user_id, proposal_id) -> dict
The contract (section 10) fixes the last three names and signatures but not their module;
they are looked up in services.appointment_service first, then services.chat_service.

Rules enforced here
  * The patient id always comes from the authenticated session (passed in by the page).
  * Sending a message NEVER changes an appointment. Only the Confirm button calls
    confirm_proposal(), and a proposal id is submitted for confirmation at most once.
  * A missing backend function produces a clear "integration pending" message. It is never
    replaced by dummy data or a fake success.

Public API
----------
render_chat_panel(user_id)        -> None
fetch_my_appointments(user_id)    -> (list[dict] | None, error_message | None)
get_backend_function(name)        -> (callable | None, problem | None)
"""
from __future__ import annotations

import importlib
from typing import Any

import streamlit as st

from components.confirmation_card import render_confirmation_card
from components.ui_components import loading, status_message

# --------------------------------------------------------------------------- #
# Session-state keys
# --------------------------------------------------------------------------- #
KEY_OWNER = "sf_chat_owner"          # user id the chat state belongs to
KEY_HISTORY = "sf_chat_history"      # list of message dicts for this patient
KEY_PENDING = "sf_pending_proposal"  # the proposal awaiting Confirm / Reject
KEY_RESOLVED = "sf_resolved_proposals"  # proposal ids already sent to the backend
KEY_FLASH = "sf_chat_flash"          # one-shot (kind, message) notices

ROLE_USER = "USER"            # matches chat_messages.role in the contract
ROLE_ASSISTANT = "ASSISTANT"

VALID_ACTIONS = {"BOOK", "RESCHEDULE", "CANCEL"}
CONTEXT_LIMIT = 20
# Failures after which the same proposal may still be confirmed later (nothing was decided).
RETRYABLE_CODES = {"DATABASE_ERROR", "AI_SERVICE_UNAVAILABLE", "UI_BACKEND_UNAVAILABLE", "UI_UNEXPECTED_ERROR"}

# Where each function is looked up (first match wins).
BACKEND_FUNCTIONS: dict[str, list[str]] = {
    "process_patient_message": ["services.chat_service"],
    "get_my_appointments": ["services.appointment_service", "services.chat_service"],
    "confirm_proposal": ["services.appointment_service", "services.chat_service"],
    "reject_proposal": ["services.appointment_service", "services.chat_service"],
}


# --------------------------------------------------------------------------- #
# Backend adapter (the only place that talks to services/*)
# --------------------------------------------------------------------------- #
def get_backend_function(name: str):
    """Return (function, None) or (None, reason). Imports lazily; never raises."""
    problems: list[str] = []
    for module_name in BACKEND_FUNCTIONS.get(name, []):
        try:
            module = importlib.import_module(module_name)
        except Exception as exc:  # ImportError, or an import-time config failure
            problems.append(f"{module_name} could not be loaded ({type(exc).__name__})")
            continue
        fn = getattr(module, name, None)
        if callable(fn):
            return fn, None
        problems.append(f"{module_name} does not define {name}()")
    return None, "; ".join(problems) or f"{name}() is not registered"


def _failure(message: str, code: str) -> dict:
    return {"success": False, "message": message, "data": None, "error_code": code}


def _is_database_error(exc: BaseException) -> bool:
    return any(c.__name__ == "DatabaseError" for c in type(exc).__mro__)


def _call_backend(name: str, **kwargs: Any) -> dict:
    """Call a shared backend function and always return the standard result dict.

    Exceptions are turned into friendly messages: no stack traces, no internal details.
    """
    fn, problem = get_backend_function(name)
    if fn is None:
        return _failure(
            "This feature is not connected yet, so nothing was changed. "
            f"Integration pending: {problem}.",
            "UI_BACKEND_UNAVAILABLE",
        )
    try:
        result = fn(**kwargs)
    except Exception as exc:
        if _is_database_error(exc):
            return _failure(
                "We cannot reach the clinic database right now. Nothing was changed. "
                "Please try again in a moment.",
                "DATABASE_ERROR",
            )
        return _failure("Something went wrong. Nothing was changed. Please try again.", "UI_UNEXPECTED_ERROR")
    if not isinstance(result, dict):
        return _failure("The service returned an unexpected response. Nothing was changed.", "UI_UNEXPECTED_ERROR")
    return result


def fetch_my_appointments(user_id: str) -> tuple[list[dict] | None, str | None]:
    """Return (appointments, None) or (None, error message). Never returns fake data.

    get_my_appointments() is specified as returning list[dict]; the standard
    {"success", "data"} envelope is also accepted, in case the backend wraps it.
    """
    fn, problem = get_backend_function("get_my_appointments")
    if fn is None:
        return None, f"Your appointments cannot be shown yet. Integration pending: {problem}."
    try:
        result = fn(user_id=user_id)
    except Exception as exc:
        if _is_database_error(exc):
            return None, "We cannot reach the clinic database right now. Please try Refresh in a moment."
        return None, "Your appointments could not be loaded. Please try Refresh."

    if isinstance(result, dict):  # standard envelope
        if not result.get("success"):
            return None, result.get("message") or "Your appointments could not be loaded."
        result = result.get("data")
        if isinstance(result, dict):
            result = result.get("appointments")
    if not isinstance(result, list):
        return None, "Your appointments could not be loaded. Please try Refresh."

    # Defence in depth: the backend filters by patient, the UI also refuses foreign rows.
    own = [a for a in result if isinstance(a, dict) and str(a.get("patient_id", user_id)) == str(user_id)]
    return own, None


# --------------------------------------------------------------------------- #
# Session state
# --------------------------------------------------------------------------- #
def init_chat_state(user_id: str) -> None:
    """Create chat state, discarding it if it belongs to a different patient."""
    if st.session_state.get(KEY_OWNER) != user_id:
        st.session_state[KEY_OWNER] = user_id
        st.session_state[KEY_HISTORY] = []
        st.session_state[KEY_PENDING] = None
        st.session_state[KEY_RESOLVED] = set()
        st.session_state[KEY_FLASH] = []


def _flash(kind: str, message: str) -> None:
    st.session_state[KEY_FLASH].append((kind, message))


def _show_flash() -> None:
    notices = st.session_state.get(KEY_FLASH) or []
    st.session_state[KEY_FLASH] = []
    for kind, message in notices:
        status_message(kind, message)


def _add_message(role: str, text: str, kind: str = "reply") -> None:
    st.session_state[KEY_HISTORY].append({"role": role, "message": text, "kind": kind})


def build_context(history: list[dict]) -> list[dict]:
    """Prior turns for the AI. Error notices are UI-only and are not sent."""
    context = [
        {"role": m["role"], "message": m["message"], "content": m["message"]}
        for m in history
        if m.get("kind") != "error"
    ]
    return context[-CONTEXT_LIMIT:]


def _valid_proposal(proposal: Any) -> bool:
    """Only a well-formed, still-PENDING proposal that was not already decided is actionable."""
    return (
        isinstance(proposal, dict)
        and bool(proposal.get("proposal_id"))
        and str(proposal.get("action", "")).upper() in VALID_ACTIONS
        and str(proposal.get("status", "")).upper() == "PENDING"
        and str(proposal["proposal_id"]) not in st.session_state[KEY_RESOLVED]
    )


# --------------------------------------------------------------------------- #
# Actions
# --------------------------------------------------------------------------- #
def submit_message(user_id: str, text: str) -> None:
    """Send a patient message to the backend. This never changes an appointment."""
    text = (text or "").strip()
    if not text:
        return
    context = build_context(st.session_state[KEY_HISTORY])  # earlier turns only
    _add_message(ROLE_USER, text, "message")

    with loading("ShifaFlow is checking your request..."):
        result = _call_backend(
            "process_patient_message",
            user_id=user_id,
            message=text,
            conversation_context=context,
        )

    data = result.get("data") if isinstance(result.get("data"), dict) else {}
    reply = str(data.get("reply") or "").strip()

    if result.get("success") and reply:
        intent = str(data.get("intent") or "").upper()
        _add_message(ROLE_ASSISTANT, reply, "clarification" if intent == "CLARIFICATION" else "reply")
        proposal = data.get("proposal")
        if proposal is not None:
            if _valid_proposal(proposal):
                st.session_state[KEY_PENDING] = dict(proposal)
            else:
                _flash("warning", "The assistant returned a proposal that could not be shown, so nothing was changed.")
        return

    if result.get("success"):  # success without a reply violates the interface
        message = "The assistant did not return a reply. Nothing was changed. Please try again."
    else:
        message = result.get("message") or "The assistant could not process your message. Please try again."
    _add_message(ROLE_ASSISTANT, message, "error")


def _decide(user_id: str, decision: str) -> None:
    """Send the patient's explicit Confirm / Reject click to the backend, once."""
    proposal = st.session_state.get(KEY_PENDING)
    if not proposal:
        return
    pid = str(proposal["proposal_id"])
    if pid in st.session_state[KEY_RESOLVED]:  # double click or replayed run: do nothing
        st.session_state[KEY_PENDING] = None
        _flash("info", "This proposal has already been handled.")
        return

    confirming = decision == "confirm"
    spinner = "Confirming your appointment..." if confirming else "Rejecting the proposal..."
    with loading(spinner):
        result = _call_backend(
            "confirm_proposal" if confirming else "reject_proposal",
            user_id=user_id,
            proposal_id=pid,
        )

    message = result.get("message") or (
        "Your change was saved." if confirming else "The proposal was rejected."
    )
    if result.get("success"):
        st.session_state[KEY_RESOLVED].add(pid)
        st.session_state[KEY_PENDING] = None
        # Shown once, as the latest chat message (no duplicate banner).
        _add_message(ROLE_ASSISTANT, message, "success" if confirming else "reply")
        return

    _add_message(ROLE_ASSISTANT, message, "error")
    _flash("error", message)
    if result.get("error_code") not in RETRYABLE_CODES:
        # The backend decided this proposal cannot be used (slot taken, expired, ...).
        st.session_state[KEY_RESOLVED].add(pid)
        st.session_state[KEY_PENDING] = None


# --------------------------------------------------------------------------- #
# Rendering
# --------------------------------------------------------------------------- #
def _render_message(msg: dict) -> None:
    role = "user" if msg["role"] == ROLE_USER else "assistant"
    avatar = "🧑" if role == "user" else "🩺"
    kind = msg.get("kind", "reply")
    text = msg["message"]
    with st.chat_message(role, avatar=avatar):
        if kind == "error":
            st.error(text)
        elif kind == "success":
            st.success(text)
        elif role == "assistant" and "1122" in text:  # emergency guidance from the safety service
            st.error(text, icon="🚨")
        else:
            st.markdown(text)
            if kind == "clarification":
                st.caption("The assistant needs one more detail to continue.")


def render_chat_panel(user_id: str) -> None:
    """The conversation, the pending-proposal card and the message box."""
    init_chat_state(user_id)
    _show_flash()

    history = st.session_state[KEY_HISTORY]
    pending = st.session_state.get(KEY_PENDING)
    # While a proposal awaits a decision the chat shrinks, so the Confirm / Reject card
    # stays on screen without scrolling.
    box = st.container(height=250 if pending else 460, border=True)
    with box:
        if not history:
            with st.chat_message("assistant", avatar="🩺"):
                st.markdown(
                    "Assalam o Alaikum! I can help you book, reschedule or cancel an appointment "
                    "at ShifaCare Family Clinic. Write in English or Roman Urdu."
                )
                st.caption('For example: "Move my appointment to Friday" or "Parson busy hoon, Friday kar do."')
        for msg in history:
            _render_message(msg)

    if pending:
        choice = render_confirmation_card(pending)
        if choice:
            _decide(user_id, choice)
            st.rerun()

    prompt = st.chat_input("Type your message here... (English or Roman Urdu)", max_chars=1000)
    if prompt and prompt.strip():
        with box:
            with st.chat_message("user", avatar="🧑"):
                st.markdown(prompt.strip())
            submit_message(user_id, prompt)
        st.rerun()

    st.caption(
        "Your information is secure and private. This assistant cannot give medical advice. "
        "In an emergency, call 1122."
    )
