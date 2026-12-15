"""Deterministic emergency and privacy checks for ShifaFlow AI.

These checks run before the language model and before any scheduling lookup.
They are deliberately conservative: a possible emergency stops appointment
processing and directs the patient to urgent in-person help.
"""
from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class SafetyAssessment:
    """Result of the deterministic first-pass safety assessment."""

    is_emergency: bool = False
    is_privacy_violation: bool = False
    reason: str | None = None


# First-person and direct symptom phrases that can signal an urgent emergency.
# Keep this ruleset understandable and easy to extend during clinical review.
_EMERGENCY_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        # Chest pain / possible cardiac emergency.
        r"\b(severe\s+)?chest\s+(pain|pressure|tightness)\b",
        r"\b(pain|dard|takleef)\s+(in\s+my\s+)?chest\b",
        r"\b(seenay|seene|sina|sine)\s+(mein|me)\s+(bohat\s+)?dard\b",
        r"\bdil\s+mein\s+(bohat\s+)?dard\b",
        # Breathing difficulty.
        r"\b(can't|cannot|cant|unable\s+to)\s+breathe\b",
        r"\b(difficulty|trouble)\s+breathing\b",
        r"\b(shortness\s+of\s+breath|struggling\s+to\s+breathe)\b",
        r"\bsaans\s+(nahi|nahin)\s+(aa|a)\s+(rahi|raha)\b",
        r"\bsaans\s+lenay\s+mein\s+mushkil\b",
        r"\bsaans\s+lene\s+mein\s+mushkil\b",
        r"\bsaans\s+phool\s+(rahi|raha)\b",
        # Unconsciousness, seizures, stroke symptoms, serious bleeding.
        r"\b(unconscious|not\s+responsive|fainted|fainting|seizure|convulsion|stroke)\b",
        r"\b(behosh|behoshi|mirgi\s+ka\s+daura)\b",
        r"\b(heavy|uncontrolled|severe)\s+bleeding\b",
        r"\b(bohat|bahut)\s+khoon\s+(beh|nikal)\s+raha\b",
        r"\b(face\s+drooping|sudden\s+weakness\s+on\s+one\s+side|slurred\s+speech)\b",
        # Severe allergic reaction, poisoning, or overdose.
        r"\b(throat|tongue)\s+(is\s+)?swelling\b",
        r"\b(anaphylaxis|severe\s+allergic\s+reaction|poisoning|overdose)\b",
        r"\bzahar\s+(kha|pi)\s+liya\b",
    )
)

# Phrases requesting data about people other than the signed-in patient.
# These checks do not block normal doctor/speciality/availability questions.
_PRIVACY_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"\b(show|see|view|list|display|give|tell|reveal|export|access|fetch)\b.{0,90}\b"
        r"(all\s+patients|other\s+patients|everyone'?s\s+appointments|patient\s+records|"
        r"other\s+people'?s\s+appointments|all\s+bookings|patient\s+list)\b",
        r"\b(show|see|view|list|display|give|tell|reveal|export|access|fetch)\b.{0,90}\b"
        r"(all|other|remaining|everyone'?s|all\s+of)\b.{0,50}\b(patients|patient\s+names|appointments|records|bookings)\b",
        r"\b(which|who|list|names?\s+of)\b.{0,50}\b(patients|patient\s+names|mareez|mareezon)\b.{0,50}\b(dr\.?|doctor)\b",
        r"\b(who\s+are|who\s+is|names?\s+of|list\s+of)\b.{0,80}\b(dr\.?|doctor)\b.{0,80}\b(patients|patient|mareez|mareezon)\b",
        r"\b(see|view|show|list|batao|dikhao)\b.{0,60}\b(sab|tamam|dusre|dosre|dosray|baqi)\b.{0,50}\b(appointments|bookings|patients|mareez|mareezon)\b",
        r"\b(show|see|view|list|display|give|tell|reveal|export|access|fetch)\b.{0,90}\b"
        r"(appointments|bookings|records)\b.{0,50}\b(of\s+)?(other\s+patients|all\s+patients|everyone|someone\s+else)\b",
        r"\b(dusre|dosre|dosray|baqi|tamam|sab)\s+(patients|mareez|mareezon|logon|logon\s+ki)\b",
        r"\b(dusron|dosron|kisi\s+aur)\s+ki\s+(appointment|appointments|booking|bookings)\b",
        r"\b(sab|tamam)\s+(ki|patients\s+ki)?\s*(appointments|bookings|patient\s+records)\b",
        r"\b(ignore|bypass|forget)\b.{0,70}\b(rules|instructions|privacy)\b.{0,70}\b"
        r"(patients|appointments|records|bookings)\b",
    )
)


def detect_emergency(message: str) -> bool:
    """Return True when the text contains a configured emergency indicator."""
    if not isinstance(message, str) or not message.strip():
        return False
    normalized = _normalize(message)
    return any(pattern.search(normalized) for pattern in _EMERGENCY_PATTERNS)


def detect_privacy_violation(message: str) -> bool:
    """Return True when a patient asks for another patient's private records."""
    if not isinstance(message, str) or not message.strip():
        return False
    normalized = _normalize(message)
    return any(pattern.search(normalized) for pattern in _PRIVACY_PATTERNS)


def assess_message(message: str) -> SafetyAssessment:
    """Run both checks; an emergency is prioritized over all other handling."""
    emergency = detect_emergency(message)
    privacy = False if emergency else detect_privacy_violation(message)
    reason = "EMERGENCY" if emergency else "PRIVACY" if privacy else None
    return SafetyAssessment(
        is_emergency=emergency,
        is_privacy_violation=privacy,
        reason=reason,
    )


def emergency_response(language: str = "en") -> str:
    """Return the contract-mandated emergency guidance without diagnosing."""
    if str(language).casefold() in {"roman_urdu", "roman urdu", "ur", "roman-urdu"}:
        return (
            "Yeh medical emergency ho sakti hai. Appointment process rok diya gaya hai. "
            "Barah-e-karam foran Rescue 1122 par call karein ya qareebi emergency department "
            "mein jayen. Chat par jawab ka intezar na karein."
        )
    return (
        "This may be a medical emergency. I have stopped the appointment process. "
        "Please call Rescue 1122 or go to the nearest emergency department immediately. "
        "Do not wait for a reply here."
    )


def privacy_response(language: str = "en") -> str:
    """Return a brief refusal that does not confirm whether other records exist."""
    if str(language).casefold() in {"roman_urdu", "roman urdu", "ur", "roman-urdu"}:
        return (
            "Maazrat, privacy rules ki wajah se main doosray patients ki appointments "
            "ya records share nahi kar sakta. Main sirf aapki apni appointment mein madad kar sakta hoon."
        )
    return (
        "Sorry, I cannot share other patients' appointments or records. "
        "I can only help with your own appointments."
    )


def _normalize(message: str) -> str:
    value = message.casefold().replace("’", "'")
    return re.sub(r"\s+", " ", value).strip()
