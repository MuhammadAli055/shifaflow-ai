"""
ShifaFlow AI - application configuration.

Settings are read, in order, from:
  1. Real environment variables (and a local ``.env`` file, if python-dotenv is installed)
  2. Streamlit secrets (``st.secrets``), for Streamlit Community Cloud
  3. The defaults defined below

Nothing here connects to a database or an external service, and importing this
module never raises because of a missing DATABASE_URL: call
``require_database_url()`` where the URL is actually needed.

Secrets are never logged.
"""
from __future__ import annotations

import logging
import os
from datetime import date, timedelta, timezone, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

try:  # python-dotenv is optional at import time
    from dotenv import load_dotenv

    load_dotenv()  # never overrides variables that are already set
except ImportError:  # pragma: no cover
    pass

logger = logging.getLogger(__name__)

DEFAULT_CLINIC_TODAY = "2026-12-15"
DEFAULT_TIMEZONE = "Asia/Karachi"


class ConfigurationError(Exception):
    """Raised when a required setting is missing or still a placeholder."""


def _from_streamlit_secrets(name: str) -> str | None:
    """Return a value from st.secrets, or None if Streamlit/secrets are unavailable."""
    try:
        import streamlit as st

        if name in st.secrets:
            return str(st.secrets[name])
    except Exception:  # streamlit missing, no secrets.toml, etc.
        return None
    return None


def get_setting(name: str, default: str | None = None) -> str | None:
    """
    Look up a setting by name (environment first, then Streamlit secrets).

    Returns ``default`` when the setting is missing or blank.
    """
    value = os.environ.get(name)
    if value is None or not value.strip():
        value = _from_streamlit_secrets(name)
    if value is None or not str(value).strip():
        return default
    return str(value).strip()


def _is_placeholder(value: str | None) -> bool:
    """True for empty values and the YOUR_... placeholders from .env.example."""
    return value is None or not value.strip() or value.strip().upper().startswith("YOUR_")


def _parse_clinic_today(raw: str) -> date:
    try:
        return date.fromisoformat(raw)
    except ValueError:
        logger.warning("CLINIC_TODAY is not a valid ISO date; using %s.", DEFAULT_CLINIC_TODAY)
        return date.fromisoformat(DEFAULT_CLINIC_TODAY)


def _load_timezone(name: str) -> tzinfo:
    """
    Load the clinic timezone. If the tz database is missing (e.g. Windows without
    the ``tzdata`` package) fall back to a fixed UTC+05:00 for Asia/Karachi,
    which is correct for the December 2026 demo date (Pakistan has no DST).
    """
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError:
        if name == DEFAULT_TIMEZONE:
            logger.warning("tz database not found; using fixed UTC+05:00 for %s.", name)
            return timezone(timedelta(hours=5), "PKT")
        raise ConfigurationError(f"Unknown timezone '{name}'. Install the 'tzdata' package.")


# --- Public settings --------------------------------------------------------
DATABASE_URL: str | None = get_setting("DATABASE_URL")
OPENROUTER_API_KEY: str | None = get_setting("OPENROUTER_API_KEY")
OPENROUTER_MODEL: str | None = get_setting("OPENROUTER_MODEL")

TIMEZONE: str = get_setting("TIMEZONE", DEFAULT_TIMEZONE) or DEFAULT_TIMEZONE
CLINIC_TZ: tzinfo = _load_timezone(TIMEZONE)

# Fixed demonstration date: the app must NOT use the computer's real date.
CLINIC_TODAY: date = _parse_clinic_today(get_setting("CLINIC_TODAY", DEFAULT_CLINIC_TODAY) or DEFAULT_CLINIC_TODAY)


def require_database_url() -> str:
    """
    Return the PostgreSQL connection string.

    Raises ConfigurationError if DATABASE_URL is missing or still a placeholder.
    The value is read fresh each call so tests and secrets changes take effect.
    """
    url = get_setting("DATABASE_URL")
    if _is_placeholder(url):
        raise ConfigurationError(
            "DATABASE_URL is not configured. Set it in your .env file or Streamlit secrets."
        )
    return url  # type: ignore[return-value]
