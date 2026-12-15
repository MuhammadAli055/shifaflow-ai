"""
ShifaFlow AI - shared constants (MASTER ENGINEERING CONTRACT v1.0).

Plain values only: roles, statuses, error codes, clinic configuration and the
exact demo data from contract sections 6, 8 and 9. No database access and no
imports from other application modules.
"""
from __future__ import annotations

from datetime import date, time

# --- Roles (users.role) -----------------------------------------------------
ROLE_PATIENT = "PATIENT"
ROLE_RECEPTION = "RECEPTION"
VALID_ROLES = (ROLE_PATIENT, ROLE_RECEPTION)

# --- Appointments (appointments.status) -------------------------------------
STATUS_BOOKED = "BOOKED"
STATUS_CANCELLED = "CANCELLED"

# --- Chat (chat_messages.role) ----------------------------------------------
CHAT_ROLE_USER = "USER"
CHAT_ROLE_ASSISTANT = "ASSISTANT"

# --- Pending proposals (pending_proposals.action / .status) -----------------
PROPOSAL_ACTION_BOOK = "BOOK"
PROPOSAL_ACTION_RESCHEDULE = "RESCHEDULE"
PROPOSAL_ACTION_CANCEL = "CANCEL"

PROPOSAL_PENDING = "PENDING"
PROPOSAL_CONFIRMED = "CONFIRMED"
PROPOSAL_REJECTED = "REJECTED"
PROPOSAL_EXPIRED = "EXPIRED"

# --- Change log (change_logs.action) ----------------------------------------
CHANGE_BOOKED = "BOOKED"
CHANGE_RESCHEDULED = "RESCHEDULED"
CHANGE_CANCELLED = "CANCELLED"

# --- Standard error codes (contract section 11) -----------------------------
ERR_INVALID_CREDENTIALS = "INVALID_CREDENTIALS"
ERR_UNAUTHORIZED = "UNAUTHORIZED"
ERR_APPOINTMENT_NOT_FOUND = "APPOINTMENT_NOT_FOUND"
ERR_SLOT_UNAVAILABLE = "SLOT_UNAVAILABLE"
ERR_DOCTOR_NOT_WORKING = "DOCTOR_NOT_WORKING"
ERR_CLINIC_CLOSED = "CLINIC_CLOSED"
ERR_INVALID_TIME = "INVALID_TIME"
ERR_DATE_IN_PAST = "DATE_IN_PAST"
ERR_PROPOSAL_NOT_FOUND = "PROPOSAL_NOT_FOUND"
ERR_PROPOSAL_EXPIRED = "PROPOSAL_EXPIRED"
ERR_AI_SERVICE_UNAVAILABLE = "AI_SERVICE_UNAVAILABLE"
ERR_DATABASE_ERROR = "DATABASE_ERROR"
ERR_VALIDATION_ERROR = "VALIDATION_ERROR"

ERROR_CODES = (
    ERR_INVALID_CREDENTIALS,
    ERR_UNAUTHORIZED,
    ERR_APPOINTMENT_NOT_FOUND,
    ERR_SLOT_UNAVAILABLE,
    ERR_DOCTOR_NOT_WORKING,
    ERR_CLINIC_CLOSED,
    ERR_INVALID_TIME,
    ERR_DATE_IN_PAST,
    ERR_PROPOSAL_NOT_FOUND,
    ERR_PROPOSAL_EXPIRED,
    ERR_AI_SERVICE_UNAVAILABLE,
    ERR_DATABASE_ERROR,
    ERR_VALIDATION_ERROR,
)

# --- Database ---------------------------------------------------------------
# Name of the partial unique index that prevents double booking (schema.sql).
SLOT_UNIQUE_INDEX = "unique_active_doctor_slot"

# Tables cleared by a demo reset, in foreign-key-safe deletion order.
RESET_TABLES = ("change_logs", "pending_proposals", "chat_messages", "appointments")

# bcrypt work factor used for all password hashes.
BCRYPT_ROUNDS = 12

# --- Clinic configuration (contract section 6) ------------------------------
CLINIC_NAME = "ShifaCare Family Clinic"
CLINIC_LOCATION = "Islamabad, Pakistan"
APPOINTMENT_MINUTES = 30
CLOSED_WEEKDAYS = (5, 6)  # Saturday, Sunday (Monday = 0)
WEEKDAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")

# --- Demo credentials (contract section 8) ----------------------------------
# Public demo password for the judges' accounts. Only its bcrypt hash is stored
# in the database.
DEMO_PASSWORD = "Demo123!"

# Fixed UUIDs make seeding idempotent and the demo data reproducible.
DEMO_USERS = (
    {
        "id": "a0000000-0000-4000-8000-000000000001",
        "name": "ShifaCare Reception",  # display name not specified by the contract
        "email": "reception@shifacare.example",
        "role": ROLE_RECEPTION,
    },
    {
        "id": "a0000000-0000-4000-8000-000000000002",
        "name": "Bilal Hassan",
        "email": "bilal@shifacare.example",
        "role": ROLE_PATIENT,
    },
    {
        "id": "a0000000-0000-4000-8000-000000000003",
        "name": "Usama Tariq",
        "email": "usama@shifacare.example",
        "role": ROLE_PATIENT,
    },
    {
        "id": "a0000000-0000-4000-8000-000000000004",
        "name": "Rabia Anwar",
        "email": "rabia@shifacare.example",
        "role": ROLE_PATIENT,
    },
    {
        "id": "a0000000-0000-4000-8000-000000000005",
        "name": "Hira Siddiqui",
        "email": "hira@shifacare.example",
        "role": ROLE_PATIENT,
    },
)

# --- Doctors and weekly schedules (contract section 6; Monday = 0) ----------
DOCTOR_NADIA_ID = "d0000000-0000-4000-8000-000000000001"
DOCTOR_KASHIF_ID = "d0000000-0000-4000-8000-000000000002"
DOCTOR_AMNA_ID = "d0000000-0000-4000-8000-000000000003"

DEMO_DOCTORS = (
    {
        "id": DOCTOR_NADIA_ID,
        "name": "Dr. Nadia Rehman",
        "speciality": "General Physician",
        "weekdays": (0, 1, 2, 3, 4),  # Monday-Friday
        "start_time": time(10, 0),
        "end_time": time(13, 0),
    },
    {
        "id": DOCTOR_KASHIF_ID,
        "name": "Dr. Kashif Mir",
        "speciality": "Dentist",
        "weekdays": (0, 2, 4),  # Monday, Wednesday, Friday
        "start_time": time(15, 0),
        "end_time": time(18, 0),
    },
    {
        "id": DOCTOR_AMNA_ID,
        "name": "Dr. Amna Farooq",
        "speciality": "Paediatrician",
        "weekdays": (1, 3),  # Tuesday, Thursday
        "start_time": time(11, 0),
        "end_time": time(14, 0),
    },
)

# --- Seed appointments (contract section 9) ---------------------------------
# Local clinic date/time (Asia/Karachi); converted to timestamptz by database/seed.py.
# Exactly three BOOKED appointments. Hira has none.
SEED_APPOINTMENTS = (
    {
        "id": "e0000000-0000-4000-8000-000000000001",
        "patient_email": "bilal@shifacare.example",
        "doctor_id": DOCTOR_NADIA_ID,
        "local_date": date(2026, 12, 17),
        "local_time": time(11, 0),
        "reason": None,
    },
    {
        "id": "e0000000-0000-4000-8000-000000000002",
        "patient_email": "usama@shifacare.example",
        "doctor_id": DOCTOR_KASHIF_ID,
        "local_date": date(2026, 12, 16),
        "local_time": time(16, 0),
        "reason": None,
    },
    {
        "id": "e0000000-0000-4000-8000-000000000003",
        "patient_email": "rabia@shifacare.example",
        "doctor_id": DOCTOR_AMNA_ID,
        "local_date": date(2026, 12, 17),
        "local_time": time(11, 0),
        "reason": "For her child",
    },
)
