"""Patient chat orchestration for ShifaFlow AI.

This module owns interpretation, safety gating, patient-facing replies, and
creation of *pending proposals*. It deliberately does not confirm proposals,
reject proposals, or write appointment records. Those operations remain owned
by the scheduling/appointment backend and its confirmation handler.

Claude 3 integration contract (required at runtime):
    services.auth_service.verify_role(user_id, "PATIENT") -> bool | dict

    services.scheduling.list_doctors() -> list[dict]
    services.scheduling.get_my_appointments(user_id) -> list[dict]
    services.scheduling.get_available_slots(
        doctor_id, requested_date, exclude_appointment_id=None
    ) -> list[dict]
    services.scheduling.propose_booking(user_id, doctor_id, requested_start, reason=None) -> dict
    services.scheduling.propose_reschedule(user_id, appointment_id, new_start) -> dict
    services.scheduling.propose_cancel(user_id, appointment_id) -> dict

The proposal functions must persist a PENDING row and must not alter
appointments. Missing integrations fail closed with a controlled response.
"""
from __future__ import annotations

import importlib
import logging
import re
from dataclasses import dataclass
from datetime import date, datetime, time
from typing import Any, Callable

import config
from services.ai_service import AIServiceError, interpret_message
from services.date_parser import (
    combine_clinic_datetime,
    format_clinic_datetime,
    to_clinic_datetime,
)
from services.safety_service import (
    assess_message,
    emergency_response,
    privacy_response,
)
from utils.constants import (
    PROPOSAL_PENDING,
    ROLE_PATIENT,
    STATUS_BOOKED,
)

logger = logging.getLogger(__name__)


@dataclass
class _Integration:
    """Resolved, server-side functions supplied by the other backend workspace."""

    verify_role: Callable[..., Any]
    list_doctors: Callable[..., Any]
    get_my_appointments: Callable[..., Any]
    get_available_slots: Callable[..., Any]
    propose_booking: Callable[..., Any]
    propose_reschedule: Callable[..., Any]
    propose_cancel: Callable[..., Any]


class IntegrationDependencyError(RuntimeError):
    """Raised when a required Claude 3 function is unavailable."""


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------
def process_patient_message(
    user_id: str,
    message: str,
    conversation_context: list[dict],
) -> dict:
    """Process one patient message and return a contract-shaped response.

    Safety and authorization checks happen before patient data is fetched.
    Appointment operations can only create a PENDING proposal through the
    agreed backend proposal functions. No confirmation or appointment mutation
    is performed in this function.
    """
    if not isinstance(user_id, str) or not user_id.strip():
        return _failure(
            "I couldn't verify your account. Please sign in again.",
            "UNAUTHORIZED",
        )
    if not isinstance(message, str) or not message.strip():
        return _failure("Please enter a message so I can help.", "VALIDATION_ERROR")
    if not isinstance(conversation_context, list):
        conversation_context = []

    # 1. Deterministic safety checks: no AI call or backend reads on a block.
    safety = assess_message(message)
    if safety.is_emergency:
        language = _quick_language(message)
        return _success(
            emergency_response(language),
            intent="GENERAL_QUESTION",
        )
    if safety.is_privacy_violation:
        language = _quick_language(message)
        return _success(
            privacy_response(language),
            intent="GENERAL_QUESTION",
        )

    # 2. A reply to an existing confirmation card is handled by the UI's
    # confirm/reject action, not by this natural-language processor.
    if _has_pending_proposal_context(conversation_context) and _is_simple_yes_no(message):
        language = _quick_language(message)
        reply = (
            "Pending proposal ko accept ya reject karne ke liye chat ke proposal controls "
            "istemal karein. Main chat message se appointment finalize nahi karta."
            if language == "roman_urdu"
            else "Please use the proposal's Confirm or Reject control. I cannot finalize an appointment from a chat message."
        )
        return _success(reply, intent="CLARIFICATION")

    # 3. Fail closed unless the authenticated user is verified as a patient.
    try:
        integration = _load_integration()
    except IntegrationDependencyError as exc:
        logger.error("Chat integration dependency is missing: %s", str(exc))
        return _failure(
            "The appointment service is not fully connected yet. Please contact reception.",
            "VALIDATION_ERROR",
        )

    try:
        authorization = integration.verify_role(user_id, ROLE_PATIENT)
    except Exception as exc:
        logger.warning("Patient role verification failed (%s).", type(exc).__name__)
        return _failure("I couldn't verify your patient access. Please sign in again.", "UNAUTHORIZED")

    if not _authorization_succeeded(authorization):
        return _failure("You are not authorized to use the patient chat.", "UNAUTHORIZED")

    # 4. AI interpretation has no authority to access or mutate appointments.
    try:
        interpretation = interpret_message(
            message=message,
            conversation_context=conversation_context,
            clinic_today=config.CLINIC_TODAY,
        )
    except AIServiceError as exc:
        return _failure(str(exc), "AI_SERVICE_UNAVAILABLE")
    except Exception as exc:  # defensive boundary; never surface internal details
        logger.warning("AI interpretation failed unexpectedly (%s).", type(exc).__name__)
        return _failure(
            "I couldn't process your message right now. Please try again.",
            "AI_SERVICE_UNAVAILABLE",
        )

    intent = interpretation.get("intent", "CLARIFICATION")
    language = interpretation.get("language", "en")

    if interpretation.get("needs_clarification"):
        question = interpretation.get("clarification_question") or _generic_clarification(language)
        return _success(question, intent=intent)

    try:
        if intent == "GENERAL_QUESTION":
            reply = _general_question_reply(message, language, integration)
            return _success(reply, intent=intent)

        if intent == "CLARIFICATION":
            question = interpretation.get("clarification_question") or _generic_clarification(language)
            return _success(question, intent=intent)

        if intent == "CHECK_AVAILABILITY":
            return _handle_availability(interpretation, language, integration)

        if intent == "BOOK":
            return _handle_booking(user_id, interpretation, language, integration)

        if intent == "RESCHEDULE":
            return _handle_reschedule(user_id, interpretation, language, integration)

        if intent == "CANCEL":
            return _handle_cancellation(user_id, interpretation, language, integration)

        return _success(_generic_clarification(language), intent="CLARIFICATION")

    except IntegrationDependencyError as exc:
        logger.error("Scheduling integration dependency is missing: %s", str(exc))
        return _failure(
            "The appointment service is not fully connected yet. Please contact reception.",
            "VALIDATION_ERROR",
            intent=intent,
        )
    except _SchedulingOperationError as exc:
        return _failure(str(exc), exc.error_code, intent=intent)
    except Exception as exc:
        # Do not expose the original exception; a backend may contain SQL or
        # patient metadata in its internal message.
        logger.warning("Chat orchestration failed (%s).", type(exc).__name__)
        return _failure(
            "I couldn't complete that request right now. Your existing appointment has not been changed.",
            "DATABASE_ERROR",
            intent=intent,
        )


# ---------------------------------------------------------------------------
# Booking, reschedule, and cancellation proposal flows
# ---------------------------------------------------------------------------
def _handle_booking(user_id: str, interpretation: dict, language: str, api: _Integration) -> dict:
    requested_date = _as_date(interpretation.get("requested_date"))
    if requested_date is None:
        return _success(_date_question(language), intent="BOOK")

    doctors = _require_list(api.list_doctors(), "list_doctors")
    doctor = _match_doctor(doctors, interpretation.get("doctor_name"))
    if doctor is None:
        if not interpretation.get("doctor_name"):
            return _success(_doctor_question(language, doctors), intent="BOOK")
        return _success(_unknown_doctor(language, doctors), intent="BOOK")

    doctor_id = _field(doctor, "id", "doctor_id")
    doctor_name = _field(doctor, "name", "doctor_name")
    if not doctor_id or not doctor_name:
        raise IntegrationDependencyError("list_doctors rows must include id and name")

    slots = _get_slots(api, str(doctor_id), requested_date)
    if not slots:
        return _success(_no_slots_reply(language, requested_date, doctor_name), intent="BOOK")

    requested_time = _as_time(interpretation.get("requested_time"))
    preference = interpretation.get("time_preference", "UNSPECIFIED")

    if requested_time is not None or preference == "EXACT_TIME":
        if requested_time is None:
            return _success(_time_question(language), intent="BOOK")
        proposed_start = combine_clinic_datetime(requested_date, requested_time)
        if not _contains_slot(slots, proposed_start):
            return _success(
                _slot_unavailable_reply(language, doctor_name, requested_date, slots),
                intent="BOOK",
            )
    elif preference == "ANY_AVAILABLE":
        proposed_start = _first_slot(slots)
    else:
        return _success(
            _choose_slot_reply(language, doctor_name, requested_date, slots),
            intent="BOOK",
        )

    backend_result = api.propose_booking(user_id, str(doctor_id), proposed_start, reason=None)
    proposal_data = _unwrap_proposal_result(backend_result)
    proposal = _build_proposal(
        proposal_data,
        action="BOOK",
        appointment_id=None,
        doctor_id=str(doctor_id),
        doctor_name=str(doctor_name),
        old_start=None,
        new_start=proposed_start,
    )
    return _success(_proposal_reply(language, proposal), intent="BOOK", proposal=proposal)


def _handle_reschedule(user_id: str, interpretation: dict, language: str, api: _Integration) -> dict:
    requested_date = _as_date(interpretation.get("requested_date"))
    if requested_date is None:
        return _success(_date_question(language), intent="RESCHEDULE")

    appointments = _active_appointments(api.get_my_appointments(user_id))
    appointment = _select_appointment(appointments, interpretation.get("appointment_reference"),
                                     interpretation.get("doctor_name"))
    if appointment is None:
        if not appointments:
            return _success(_no_appointments_reply(language), intent="RESCHEDULE")
        return _success(_choose_appointment_reply(language, appointments, api), intent="RESCHEDULE")

    appointment_id = _field(appointment, "id", "appointment_id")
    doctor_id = _field(appointment, "doctor_id")
    if not appointment_id or not doctor_id:
        raise IntegrationDependencyError("get_my_appointments rows must include id and doctor_id")

    old_start = _appointment_start(appointment)
    if old_start is None:
        raise IntegrationDependencyError("appointment rows must include a parseable start_time")

    slots = _get_slots(api, str(doctor_id), requested_date, exclude_appointment_id=str(appointment_id))
    if not slots:
        doctor_name = _doctor_name_for_appointment(appointment, api)
        return _success(_no_slots_reply(language, requested_date, doctor_name), intent="RESCHEDULE")

    requested_time = _as_time(interpretation.get("requested_time"))
    preference = interpretation.get("time_preference", "UNSPECIFIED")
    if requested_time is not None or preference == "EXACT_TIME":
        if requested_time is None:
            return _success(_time_question(language), intent="RESCHEDULE")
        proposed_start = combine_clinic_datetime(requested_date, requested_time)
        if not _contains_slot(slots, proposed_start):
            return _success(
                _slot_unavailable_reply(language, _doctor_name_for_appointment(appointment, api), requested_date, slots),
                intent="RESCHEDULE",
            )
    elif preference == "SAME_TIME":
        proposed_start = combine_clinic_datetime(requested_date, old_start.timetz().replace(tzinfo=None))
        if not _contains_slot(slots, proposed_start):
            return _success(
                _slot_unavailable_reply(language, _doctor_name_for_appointment(appointment, api), requested_date, slots),
                intent="RESCHEDULE",
            )
    elif preference == "ANY_AVAILABLE":
        proposed_start = _first_slot(slots)
    else:
        return _success(
            _choose_slot_reply(language, _doctor_name_for_appointment(appointment, api), requested_date, slots),
            intent="RESCHEDULE",
        )

    doctor_name = _doctor_name_for_appointment(appointment, api)
    backend_result = api.propose_reschedule(user_id, str(appointment_id), proposed_start)
    proposal_data = _unwrap_proposal_result(backend_result)
    proposal = _build_proposal(
        proposal_data,
        action="RESCHEDULE",
        appointment_id=str(appointment_id),
        doctor_id=str(doctor_id),
        doctor_name=doctor_name,
        old_start=old_start,
        new_start=proposed_start,
    )
    return _success(_proposal_reply(language, proposal), intent="RESCHEDULE", proposal=proposal)


def _handle_cancellation(user_id: str, interpretation: dict, language: str, api: _Integration) -> dict:
    appointments = _active_appointments(api.get_my_appointments(user_id))
    appointment = _select_appointment(appointments, interpretation.get("appointment_reference"),
                                     interpretation.get("doctor_name"))
    if appointment is None:
        if not appointments:
            return _success(_no_appointments_reply(language), intent="CANCEL")
        return _success(_choose_appointment_reply(language, appointments, api), intent="CANCEL")

    appointment_id = _field(appointment, "id", "appointment_id")
    doctor_id = _field(appointment, "doctor_id")
    if not appointment_id or not doctor_id:
        raise IntegrationDependencyError("get_my_appointments rows must include id and doctor_id")

    old_start = _appointment_start(appointment)
    doctor_name = _doctor_name_for_appointment(appointment, api)
    backend_result = api.propose_cancel(user_id, str(appointment_id))
    proposal_data = _unwrap_proposal_result(backend_result)
    proposal = _build_proposal(
        proposal_data,
        action="CANCEL",
        appointment_id=str(appointment_id),
        doctor_id=str(doctor_id),
        doctor_name=doctor_name,
        old_start=old_start,
        new_start=None,
    )
    return _success(_proposal_reply(language, proposal), intent="CANCEL", proposal=proposal)


def _handle_availability(interpretation: dict, language: str, api: _Integration) -> dict:
    requested_date = _as_date(interpretation.get("requested_date"))
    if requested_date is None:
        return _success(_date_question(language), intent="CHECK_AVAILABILITY")

    doctors = _require_list(api.list_doctors(), "list_doctors")
    doctor_name_query = interpretation.get("doctor_name")
    doctor = _match_doctor(doctors, doctor_name_query)
    if doctor is None:
        return _success(_doctor_question(language, doctors), intent="CHECK_AVAILABILITY")

    doctor_id = _field(doctor, "id", "doctor_id")
    name = _field(doctor, "name", "doctor_name")
    if not doctor_id or not name:
        raise IntegrationDependencyError("list_doctors rows must include id and name")
    slots = _get_slots(api, str(doctor_id), requested_date)
    if not slots:
        return _success(_no_slots_reply(language, requested_date, str(name)), intent="CHECK_AVAILABILITY")
    return _success(_availability_reply(language, str(name), requested_date, slots), intent="CHECK_AVAILABILITY")


# ---------------------------------------------------------------------------
# Integration and result validation
# ---------------------------------------------------------------------------
def _load_integration() -> _Integration:
    try:
        auth_module = importlib.import_module("services.auth_service")
    except ImportError as exc:
        raise IntegrationDependencyError("services.auth_service is not importable") from exc
    try:
        scheduling_module = importlib.import_module("services.scheduling")
    except ImportError as exc:
        raise IntegrationDependencyError("services.scheduling is not importable") from exc

    auth_names = {"verify_role": getattr(auth_module, "verify_role", None)}
    scheduling_names = {
        name: getattr(scheduling_module, name, None)
        for name in (
            "list_doctors",
            "get_my_appointments",
            "get_available_slots",
            "propose_booking",
            "propose_reschedule",
            "propose_cancel",
        )
    }
    missing = [name for name, fn in {**auth_names, **scheduling_names}.items() if not callable(fn)]
    if missing:
        raise IntegrationDependencyError("missing functions: " + ", ".join(missing))
    return _Integration(**auth_names, **scheduling_names)


def _authorization_succeeded(result: Any) -> bool:
    if isinstance(result, bool):
        return result
    if isinstance(result, dict):
        if "success" in result:
            return bool(result.get("success"))
        data = result.get("data")
        if isinstance(data, dict) and data.get("role"):
            return str(data["role"]).upper() == ROLE_PATIENT
    return False


def _require_list(value: Any, function_name: str) -> list:
    if isinstance(value, list):
        return value
    if isinstance(value, dict) and value.get("success") and isinstance(value.get("data"), list):
        return value["data"]
    raise IntegrationDependencyError(f"{function_name} must return list[dict]")


def _get_slots(
    api: _Integration,
    doctor_id: str,
    requested_date: date,
    exclude_appointment_id: str | None = None,
) -> list:
    result = api.get_available_slots(
        doctor_id,
        requested_date,
        exclude_appointment_id=exclude_appointment_id,
    )
    raw_slots = _require_list(result, "get_available_slots")
    normalized: list[dict] = []
    for item in raw_slots:
        start = _available_start(item, fallback_date=requested_date)
        if start is None:
            raise IntegrationDependencyError(
                "get_available_slots rows must contain a parseable start_time or date/time pair"
            )
        normalized.append({"start_time": start})
    return normalized


def _unwrap_proposal_result(result: Any) -> dict:
    if not isinstance(result, dict):
        raise IntegrationDependencyError("proposal functions must return the standard result dict")
    if not result.get("success"):
        error_code = result.get("error_code")
        message = result.get("message") or "The requested proposal could not be created."
        raise _SchedulingOperationError(str(message), str(error_code or "VALIDATION_ERROR"))
    payload = result.get("data")
    if isinstance(payload, dict) and isinstance(payload.get("proposal"), dict):
        payload = payload["proposal"]
    if not isinstance(payload, dict):
        raise IntegrationDependencyError("successful proposal result must include data with proposal details")
    if not (payload.get("proposal_id") or payload.get("id")):
        raise IntegrationDependencyError("proposal result must include the persisted proposal id")
    return payload


def _build_proposal(
    backend_data: dict,
    *,
    action: str,
    appointment_id: str | None,
    doctor_id: str,
    doctor_name: str,
    old_start: datetime | None,
    new_start: datetime | None,
) -> dict:
    """Expose the contract fields using real backend IDs and resolved entities."""
    proposal_id = backend_data.get("proposal_id") or backend_data.get("id")
    backend_action = backend_data.get("action")
    if backend_action and str(backend_action).upper() != action:
        raise IntegrationDependencyError("proposal function returned an unexpected action")

    # The backend may echo timestamps. Prefer those persisted values if present.
    persisted_old = backend_data.get("old_start")
    persisted_new = backend_data.get("new_start")
    actual_old = to_clinic_datetime(persisted_old) if persisted_old is not None else old_start
    actual_new = to_clinic_datetime(persisted_new) if persisted_new is not None else new_start
    actual_appointment_id = backend_data.get("appointment_id", appointment_id)
    actual_doctor_id = backend_data.get("doctor_id", doctor_id)
    if actual_doctor_id is not None and str(actual_doctor_id) != str(doctor_id):
        raise IntegrationDependencyError("proposal function returned a mismatched doctor_id")
    if appointment_id is not None and actual_appointment_id is not None:
        if str(actual_appointment_id) != str(appointment_id):
            raise IntegrationDependencyError("proposal function returned a mismatched appointment_id")
    status = str(backend_data.get("status") or PROPOSAL_PENDING).upper()
    if status != PROPOSAL_PENDING:
        raise IntegrationDependencyError("proposal function did not return a PENDING proposal")

    return {
        "proposal_id": str(proposal_id),
        "action": action,
        "appointment_id": str(actual_appointment_id) if actual_appointment_id else None,
        "doctor_id": str(actual_doctor_id) if actual_doctor_id else None,
        "doctor_name": str(doctor_name),
        "old_start": actual_old.isoformat() if actual_old else None,
        "new_start": actual_new.isoformat() if actual_new else None,
        "status": PROPOSAL_PENDING,
    }


class _SchedulingOperationError(RuntimeError):
    def __init__(self, message: str, error_code: str) -> None:
        super().__init__(message)
        self.error_code = error_code


# ---------------------------------------------------------------------------
# Patient appointment/doctor/slot helpers
# ---------------------------------------------------------------------------
def _active_appointments(raw: Any) -> list[dict]:
    values = _require_list(raw, "get_my_appointments")
    active: list[dict] = []
    for item in values:
        if not isinstance(item, dict):
            continue
        # A missing status is not assumed to mean active/booked. The backend
        # contract requires status, so fail closed for incomplete appointment rows.
        status = str(item.get("status", "")).upper()
        if status == STATUS_BOOKED:
            active.append(item)
    return active


def _select_appointment(
    appointments: list[dict],
    reference: Any,
    doctor_name: Any,
) -> dict | None:
    if not appointments:
        return None
    reference_text = str(reference or "").casefold().strip()
    doctor_text = str(doctor_name or "").casefold().strip()

    # IDs are accepted only as lookup keys against the signed-in patient's own
    # appointment list. A model-generated ID is never sent directly to backend.
    for appt in appointments:
        appt_id = str(_field(appt, "id", "appointment_id") or "")
        if reference_text and appt_id and reference_text == appt_id.casefold():
            return appt

    if doctor_text:
        matched = [
            appt for appt in appointments
            if doctor_text in str(_field(appt, "doctor_name", "name") or "").casefold()
        ]
        if len(matched) == 1:
            return matched[0]

    if reference_text and reference_text not in {"current_appointment", "my appointment", "the appointment"}:
        matched = []
        for appt in appointments:
            name = str(_field(appt, "doctor_name", "name") or "").casefold()
            start = _appointment_start(appt)
            date_text = start.strftime("%d %B %Y").casefold() if start else ""
            if reference_text in name or reference_text in date_text:
                matched.append(appt)
        if len(matched) == 1:
            return matched[0]

    return appointments[0] if len(appointments) == 1 else None


def _appointment_start(appointment: dict) -> datetime | None:
    raw = _field(appointment, "start_time", "old_start", "appointment_time", "start")
    return to_clinic_datetime(raw) if raw is not None else None


def _doctor_name_for_appointment(appointment: dict, api: _Integration) -> str:
    direct = _field(appointment, "doctor_name")
    if direct:
        return str(direct)
    doctor_id = _field(appointment, "doctor_id")
    if doctor_id:
        doctors = _require_list(api.list_doctors(), "list_doctors")
        for doctor in doctors:
            if str(_field(doctor, "id", "doctor_id")) == str(doctor_id):
                return str(_field(doctor, "name", "doctor_name") or "the selected doctor")
    return "the selected doctor"


def _match_doctor(doctors: list, requested_name: Any) -> dict | None:
    if not isinstance(requested_name, str) or not requested_name.strip():
        return None
    query = _normalize_name(requested_name)
    matches: list[dict] = []
    for doctor in doctors:
        if not isinstance(doctor, dict):
            continue
        name = _normalize_name(str(_field(doctor, "name", "doctor_name") or ""))
        speciality = _normalize_name(str(_field(doctor, "speciality", "specialty") or ""))
        if query == name or (query and query in name) or (query and query in speciality):
            matches.append(doctor)
    if len(matches) == 1:
        return matches[0]
    # Token overlap is used only where it uniquely identifies one real row.
    q_tokens = {token for token in query.split() if len(token) > 2 and token != "doctor"}
    if q_tokens:
        scored: list[tuple[int, dict]] = []
        for doctor in doctors:
            if not isinstance(doctor, dict):
                continue
            haystack = _normalize_name(
                f"{_field(doctor, 'name', 'doctor_name') or ''} {_field(doctor, 'speciality', 'specialty') or ''}"
            )
            score = len(q_tokens.intersection(haystack.split()))
            if score:
                scored.append((score, doctor))
        if scored:
            highest = max(score for score, _ in scored)
            best = [doctor for score, doctor in scored if score == highest]
            if len(best) == 1 and highest >= 1:
                return best[0]
    return None


def _normalize_name(value: str) -> str:
    value = value.casefold()
    value = re.sub(r"\bdr\.?\b", " ", value)
    return re.sub(r"[^a-z0-9]+", " ", value).strip()


def _available_start(slot: Any, fallback_date: date | None = None) -> datetime | None:
    if isinstance(slot, (datetime, str)):
        parsed_value = to_clinic_datetime(slot)
        if parsed_value is not None:
            return parsed_value
        if isinstance(slot, str) and fallback_date is not None:
            try:
                return combine_clinic_datetime(fallback_date, time.fromisoformat(slot.strip()))
            except ValueError:
                return None
        return None
    if not isinstance(slot, dict):
        return None
    raw = _field(slot, "start_time", "start", "slot_start", "datetime", "available_at")
    if raw is not None:
        parsed = to_clinic_datetime(raw)
        if parsed is not None:
            return parsed
        if isinstance(raw, str) and fallback_date is not None:
            try:
                return combine_clinic_datetime(fallback_date, time.fromisoformat(raw.strip()))
            except ValueError:
                pass
    raw_date = slot.get("date") or slot.get("requested_date") or fallback_date
    raw_time = slot.get("time") or slot.get("start_clock") or raw
    if raw_date is not None and raw_time is not None:
        try:
            d = _as_date(raw_date)
            t = _as_time(raw_time)
            return combine_clinic_datetime(d, t) if d and t else None
        except (ValueError, TypeError):
            return None
    return None


def _contains_slot(slots: list, requested: datetime) -> bool:
    requested_local = to_clinic_datetime(requested)
    if requested_local is None:
        return False
    return any(
        (slot_start := _available_start(slot)) is not None
        and slot_start == requested_local
        for slot in slots
    )


def _first_slot(slots: list) -> datetime:
    parsed = [dt for item in slots if (dt := _available_start(item)) is not None]
    if not parsed:
        raise IntegrationDependencyError("get_available_slots returned rows without a start time")
    return min(parsed)


def _format_slot_list(slots: list, limit: int = 8) -> list[str]:
    parsed = sorted({dt for item in slots if (dt := _available_start(item)) is not None})
    return [dt.strftime("%I:%M %p").lstrip("0") for dt in parsed[:limit]]


def _as_date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str) and value.strip():
        try:
            return date.fromisoformat(value.strip()[:10])
        except ValueError:
            return None
    return None


def _as_time(value: Any) -> time | None:
    if isinstance(value, time):
        return value.replace(tzinfo=None)
    if isinstance(value, datetime):
        return value.timetz().replace(tzinfo=None)
    if isinstance(value, str) and value.strip():
        try:
            return time.fromisoformat(value.strip())
        except ValueError:
            return None
    return None


def _field(data: dict, *names: str) -> Any:
    for name in names:
        if data.get(name) is not None:
            return data.get(name)
    return None


# ---------------------------------------------------------------------------
# Patient-facing response copy
# ---------------------------------------------------------------------------
def _proposal_reply(language: str, proposal: dict) -> str:
    new_text = format_clinic_datetime(proposal.get("new_start"))
    old_text = format_clinic_datetime(proposal.get("old_start"))
    doctor = proposal.get("doctor_name") or "the selected doctor"
    action = proposal["action"]

    if language == "roman_urdu":
        if action == "BOOK":
            return (
                f"{doctor} ke saath {new_text} ki appointment ke liye pending proposal bana diya gaya hai. "
                "Appointment abhi book nahi hui. Confirm karne ke liye proposal control istemal karein."
            )
        if action == "RESCHEDULE":
            return (
                f"Aapki {doctor} wali appointment {old_text} se {new_text} par shift karne ka pending proposal bana hai. "
                "Purani appointment abhi change nahi hui. Confirm karne ke liye proposal control istemal karein."
            )
        return (
            f"{doctor} ke saath {old_text} wali appointment cancel karne ka pending proposal bana hai. "
            "Appointment abhi cancel nahi hui. Confirm karne ke liye proposal control istemal karein."
        )

    if action == "BOOK":
        return (
            f"A pending appointment proposal has been created with {doctor} for {new_text}. "
            "The appointment is not booked yet. Use the proposal's Confirm control to proceed."
        )
    if action == "RESCHEDULE":
        return (
            f"A pending proposal has been created to move your appointment with {doctor} "
            f"from {old_text} to {new_text}. Your existing appointment has not changed. "
            "Use the proposal's Confirm control to proceed."
        )
    return (
        f"A pending proposal has been created to cancel your appointment with {doctor} on {old_text}. "
        "The appointment has not been cancelled. Use the proposal's Confirm control to proceed."
    )


def _availability_reply(language: str, doctor: str, requested_date: date, slots: list) -> str:
    formatted = _format_slot_list(slots)
    date_label = requested_date.strftime("%A, %d %B %Y")
    if not formatted:
        return _no_slots_reply(language, requested_date, doctor)
    if language == "roman_urdu":
        return f"{doctor} ke liye {date_label} par backend ke mutabiq available times: {', '.join(formatted)}."
    return f"The scheduling system returned these available times with {doctor} on {date_label}: {', '.join(formatted)}."


def _choose_slot_reply(language: str, doctor: str, requested_date: date, slots: list) -> str:
    formatted = _format_slot_list(slots)
    date_label = requested_date.strftime("%A, %d %B %Y")
    if language == "roman_urdu":
        return (
            f"{doctor} ke liye {date_label} par yeh times backend se available mile hain: "
            f"{', '.join(formatted)}. Aap kaunsa time choose karna chahte hain?"
        )
    return (
        f"These times were returned as available by the scheduling system for {doctor} on {date_label}: "
        f"{', '.join(formatted)}. Which time would you like?"
    )


def _slot_unavailable_reply(language: str, doctor: str, requested_date: date, slots: list) -> str:
    formatted = _format_slot_list(slots)
    date_label = requested_date.strftime("%A, %d %B %Y")
    if formatted:
        options = ", ".join(formatted)
        if language == "roman_urdu":
            return f"Requested time available nahi hai. {date_label} ko {doctor} ke yeh times available hain: {options}."
        return f"That requested time was not returned as available. Actual available times with {doctor} on {date_label}: {options}."
    return _no_slots_reply(language, requested_date, doctor)


def _no_slots_reply(language: str, requested_date: date, doctor: str) -> str:
    date_label = requested_date.strftime("%A, %d %B %Y")
    if language == "roman_urdu":
        return f"Scheduling system ne {date_label} ko {doctor} ke liye koi available slot return nahi kiya. Kya aap doosri date dekhna chahenge?"
    return f"The scheduling system returned no available slots with {doctor} on {date_label}. Would you like to check another date?"


def _choose_appointment_reply(language: str, appointments: list[dict], api: _Integration) -> str:
    lines: list[str] = []
    for index, appointment in enumerate(appointments, start=1):
        doctor = _doctor_name_for_appointment(appointment, api)
        start = _appointment_start(appointment)
        when = format_clinic_datetime(start) or "time not available"
        lines.append(f"{index}. {doctor} — {when}")
    details = "; ".join(lines)
    if language == "roman_urdu":
        return f"Aapki multiple active appointments hain: {details}. Batayein kis appointment ko change/cancel karna hai?"
    return f"You have multiple active appointments: {details}. Which one would you like to change or cancel?"


def _no_appointments_reply(language: str) -> str:
    return (
        "Aapki koi active appointment nahi mili."
        if language == "roman_urdu"
        else "I couldn't find an active appointment under your account."
    )


def _doctor_question(language: str, doctors: list | None = None) -> str:
    if language == "roman_urdu":
        return "Aap kis doctor se appointment chahte hain? Doctor ka naam batayein."
    return "Which doctor would you like to see? Please provide the doctor's name."


def _unknown_doctor(language: str, doctors: list) -> str:
    names = [str(_field(row, "name", "doctor_name")) for row in doctors if isinstance(row, dict) and _field(row, "name", "doctor_name")]
    available = ", ".join(names)
    if language == "roman_urdu":
        return f"Yeh doctor list mein nahi mila. Clinic ke doctors: {available}. Barah-e-karam ek naam choose karein."
    return f"I couldn't match that doctor to the clinic's doctor list. Clinic doctors: {available}. Please choose one."


def _date_question(language: str) -> str:
    return "Kis date ke liye chahiye?" if language == "roman_urdu" else "Which date would you like?"


def _time_question(language: str) -> str:
    return "Aap kaunsa time chahte hain?" if language == "roman_urdu" else "What time would you prefer?"


def _generic_clarification(language: str) -> str:
    return (
        "Barah-e-karam thori wazahat kar dein. Aap booking, reschedule, cancel ya availability check karna chahte hain?"
        if language == "roman_urdu"
        else "Could you clarify what you need: booking, rescheduling, cancellation, or checking availability?"
    )


def _general_question_reply(message: str, language: str, api: _Integration) -> str:
    lower = message.casefold()
    if any(word in lower for word in ("doctor", "doctors", "specialist", "doctoron", "doctors ke naam")):
        doctors = _require_list(api.list_doctors(), "list_doctors")
        details = [
            f"{_field(row, 'name', 'doctor_name')} ({_field(row, 'speciality', 'specialty') or 'Speciality not listed'})"
            for row in doctors if isinstance(row, dict) and _field(row, "name", "doctor_name")
        ]
        if language == "roman_urdu":
            return "Clinic mein listed doctors: " + (", ".join(details) if details else "Doctor list abhi available nahi.")
        return "Doctors currently listed by the clinic: " + (", ".join(details) if details else "The doctor list is not available right now.")

    if language == "roman_urdu":
        return (
            "Yeh ShifaCare Family Clinic ka appointment assistant hai. Main aapki appointment book karne, "
            "reschedule karne, cancel karne ya actual availability check karne mein madad kar sakta hoon. "
            "Clinic Islamabad, Pakistan mein hai."
        )
    return (
        "I'm the appointment assistant for ShifaCare Family Clinic in Islamabad, Pakistan. "
        "I can help you request an appointment, reschedule or cancel an existing appointment, "
        "or check availability returned by the clinic's scheduling system."
    )


def _quick_language(message: str) -> str:
    value = message.casefold()
    markers = ("kal", "parson", "parso", "aaj", "mujhe", "meri", "mera", "nahi", "nahin", "saans", "seenay", "baje", "dosray", "dusre", "kar do")
    return "roman_urdu" if any(re.search(r"(?<!\w)" + re.escape(word) + r"(?!\w)", value) for word in markers) else "en"


def _has_pending_proposal_context(context: list[dict]) -> bool:
    for item in context[-6:]:
        if not isinstance(item, dict):
            continue
        proposal = item.get("proposal")
        if isinstance(proposal, dict) and str(proposal.get("status", "")).upper() == PROPOSAL_PENDING:
            return True
        content = str(item.get("content", item.get("message", ""))).casefold()
        if "pending proposal" in content or ("proposal" in content and "confirm" in content):
            return True
    return False


def _is_simple_yes_no(message: str) -> bool:
    value = re.sub(r"[^a-z0-9 ]+", " ", message.casefold()).strip()
    yes = {"yes", "yeah", "yep", "confirm", "confirmed", "okay", "ok", "haan", "han", "jee", "theek hai", "bilkul"}
    no = {"no", "nope", "nah", "reject", "rejected", "nahi", "nahin", "mat karo"}
    return value in yes or value in no


def _success(reply: str, *, intent: str, proposal: dict | None = None) -> dict:
    return {
        "success": True,
        "message": "Message processed",
        "data": {"reply": reply, "intent": intent, "proposal": proposal},
        "error_code": None,
    }


def _failure(reply: str, error_code: str, *, intent: str = "CLARIFICATION") -> dict:
    return {
        "success": False,
        "message": reply,
        "data": {"reply": reply, "intent": intent, "proposal": None},
        "error_code": error_code,
    }
