"""Date and time parsing for ShifaFlow AI.

All relative-date calculations use ``config.CLINIC_TODAY`` (or an explicitly
provided reference date). The computer's current date is never consulted.

The parser intentionally handles a small, predictable vocabulary locally;
the OpenRouter interpreter remains responsible for broader natural-language
understanding. Local parsing takes precedence whenever an expression is
recognized, preventing an LLM from resolving "tomorrow" against wall-clock
 time or a different timezone.
"""
from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta
from typing import Final

import config

_WEEKDAYS: Final[dict[str, int]] = {
    "monday": 0,
    "tuesday": 1,
    "wednesday": 2,
    "thursday": 3,
    "friday": 4,
    "saturday": 5,
    "sunday": 6,
}

# Common Roman Urdu weekday spellings are included as convenience aliases.
_WEEKDAYS.update(
    {
        "peer": 0,
        "pir": 0,
        "mangal": 1,
        "budh": 2,
        "budhwar": 2,
        "jumeraat": 3,
        "jumerat": 3,
        "jumma": 4,
        "juma": 4,
        "hafta": 5,
        "itwaar": 6,
        "itwar": 6,
    }
)

_MONTHS: Final[dict[str, int]] = {
    "january": 1,
    "jan": 1,
    "february": 2,
    "feb": 2,
    "march": 3,
    "mar": 3,
    "april": 4,
    "apr": 4,
    "may": 5,
    "june": 6,
    "jun": 6,
    "july": 7,
    "jul": 7,
    "august": 8,
    "aug": 8,
    "september": 9,
    "sep": 9,
    "sept": 9,
    "october": 10,
    "oct": 10,
    "november": 11,
    "nov": 11,
    "december": 12,
    "dec": 12,
}


def get_clinic_today() -> date:
    """Return the configured fixed clinic date (never ``date.today()``)."""
    return config.CLINIC_TODAY


def _reference_date(reference_date: date | str | None) -> date:
    if reference_date is None:
        return get_clinic_today()
    if isinstance(reference_date, datetime):
        return reference_date.date()
    if isinstance(reference_date, date):
        return reference_date
    return date.fromisoformat(str(reference_date))


def _clean(text: str) -> str:
    value = text.casefold().strip()
    value = value.replace("’", "'")
    return re.sub(r"\s+", " ", value)


def parse_date_expression(
    text: str,
    reference_date: date | str | None = None,
) -> date | None:
    """Parse a date from English or common Roman Urdu expressions.

    Examples relative to the contract date (2026-12-15):
    ``today`` / ``aaj`` -> 2026-12-15; ``tomorrow`` / ``kal`` -> 2026-12-16;
    ``day after tomorrow`` / ``parson`` -> 2026-12-17; ``Friday`` -> 2026-12-18;
    ``next Monday`` -> 2026-12-21; ``next Tuesday`` -> 2026-12-22.

    Returns ``None`` when no reliable date expression is found.
    """
    if not isinstance(text, str) or not text.strip():
        return None

    base = _reference_date(reference_date)
    value = _clean(text)

    # Explicit ISO dates have the least ambiguity.
    iso_match = re.search(r"(?<!\d)(20\d{2}-\d{2}-\d{2})(?!\d)", value)
    if iso_match:
        try:
            return date.fromisoformat(iso_match.group(1))
        except ValueError:
            return None

    # Numeric dates follow the clinic's day/month/year convention.
    numeric_match = re.search(
        r"(?<!\d)(\d{1,2})[./-](\d{1,2})(?:[./-](20\d{2}))?(?!\d)", value
    )
    if numeric_match:
        day, month, year = numeric_match.groups()
        try:
            return date(int(year) if year else base.year, int(month), int(day))
        except ValueError:
            return None

    # Month-first: December 17, 2026 / Dec 17.
    month_first = re.search(
        r"\b(" + "|".join(sorted(_MONTHS, key=len, reverse=True))
        + r")\s+(\d{1,2})(?:st|nd|rd|th)?(?:,?\s+(20\d{2}))?\b",
        value,
    )
    if month_first:
        month_name, day_text, year_text = month_first.groups()
        try:
            return date(int(year_text) if year_text else base.year, _MONTHS[month_name], int(day_text))
        except ValueError:
            return None

    # Day-first: 17 December 2026.
    day_first = re.search(
        r"\b(\d{1,2})(?:st|nd|rd|th)?\s+(" + "|".join(
            sorted(_MONTHS, key=len, reverse=True)
        ) + r")(?:\s+(20\d{2}))?\b",
        value,
    )
    if day_first:
        day_text, month_name, year_text = day_first.groups()
        try:
            return date(int(year_text) if year_text else base.year, _MONTHS[month_name], int(day_text))
        except ValueError:
            return None

    # Relative day phrases must be checked before the shorter "tomorrow" and
    # "kal" terms.
    relative_days: tuple[tuple[tuple[str, ...], int], ...] = (
        (("day after tomorrow", "the day after tomorrow", "parson", "parso", "parsoon"), 2),
        (("tomorrow", "tmrw", "kal"), 1),
        (("today", "aaj", "aj"), 0),
    )
    for phrases, offset in relative_days:
        if any(re.search(r"(?<!\w)" + re.escape(phrase) + r"(?!\w)", value) for phrase in phrases):
            return base + timedelta(days=offset)

    # Handle weekday requests. "Next <day>" advances to the next occurrence;
    # if today is that weekday, it advances seven days. A plain weekday means
    # the nearest occurrence, including today when it is the same weekday.
    weekday_words = sorted(_WEEKDAYS, key=len, reverse=True)
    weekday_pattern = r"(?<!\w)(" + "|".join(map(re.escape, weekday_words)) + r")(?!\w)"
    weekday_match = re.search(r"\b(?:next|upcoming|agle|aglay)\s+" + weekday_pattern, value)
    is_next = weekday_match is not None
    if weekday_match is None:
        weekday_match = re.search(weekday_pattern, value)
    if weekday_match:
        weekday = _WEEKDAYS[weekday_match.group(1)]
        delta = (weekday - base.weekday()) % 7
        if is_next and delta == 0:
            delta = 7
        return base + timedelta(days=delta)

    return None


def parse_time_expression(text: str) -> time | None:
    """Parse explicit English/Roman Urdu clock times; return ``None`` if unclear."""
    if not isinstance(text, str) or not text.strip():
        return None

    value = _clean(text)

    # Do not confuse a phrase requesting the current appointment's time with
    # an explicit clock time.
    if re.search(r"\b(same time|usi waqt|waqt wohi|pehle wala time)\b", value):
        return None

    # 11:00, optionally followed by am/pm.
    match = re.search(r"(?<!\d)(\d{1,2}):(\d{2})\s*(am|pm)?\b", value)
    if match:
        hour, minute, meridiem = match.groups()
        return _to_time(int(hour), int(minute), meridiem)

    # 11 am / 4pm / at 11.
    match = re.search(r"(?<!\d)(\d{1,2})\s*(am|pm)\b", value)
    if match:
        hour, meridiem = match.groups()
        return _to_time(int(hour), 0, meridiem)

    # Roman Urdu: "11 baje", "shaam 4 baje", "4 bajay".
    match = re.search(r"(?<!\d)(\d{1,2})(?::(\d{2}))?\s*(?:baje|bajay|wajay)\b", value)
    if match:
        hour_text, minute_text = match.groups()
        hour = int(hour_text)
        minute = int(minute_text or 0)
        if re.search(r"\b(shaam|sham|raat|evening|night)\b", value) and 1 <= hour <= 11:
            hour = (hour % 12) + 12
        elif re.search(r"\b(subah|sawairay|morning)\b", value) and hour == 12:
            hour = 0
        return _to_time(hour, minute, None)

    return None


def _to_time(hour: int, minute: int, meridiem: str | None) -> time | None:
    if meridiem == "am":
        hour = 0 if hour == 12 else hour
    elif meridiem == "pm":
        hour = 12 if hour == 12 else hour + 12
    try:
        return time(hour, minute)
    except ValueError:
        return None


def has_same_time_preference(text: str) -> bool:
    """Return True for explicit "same time" wording in either supported style."""
    value = _clean(text)
    phrases = (
        "same time",
        "at the same time",
        "usi waqt",
        "waqt wohi",
        "pehle wala time",
        "same wala time",
        "pichla time",
    )
    return any(re.search(r"(?<!\w)" + re.escape(p) + r"(?!\w)", value) for p in phrases)


def combine_clinic_datetime(requested_date: date, requested_time: time) -> datetime:
    """Combine a date and clock time using the configured clinic timezone."""
    return datetime.combine(requested_date, requested_time, tzinfo=config.CLINIC_TZ)


def format_clinic_datetime(value: datetime | str | None) -> str | None:
    """Format a datetime in clinic time for patient-facing messages."""
    if value is None:
        return None
    parsed = value
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return value
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=config.CLINIC_TZ)
    local = parsed.astimezone(config.CLINIC_TZ)
    return local.strftime("%A, %d %B %Y at %I:%M %p").replace(" 0", " ")


def to_clinic_datetime(value: datetime | str | date | time) -> datetime | None:
    """Normalize common backend datetime values to an aware clinic datetime."""
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, date) and not isinstance(value, datetime):
        parsed = datetime.combine(value, time.min)
    elif isinstance(value, time):
        parsed = datetime.combine(get_clinic_today(), value)
    elif isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None

    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=config.CLINIC_TZ)
    return parsed.astimezone(config.CLINIC_TZ)
