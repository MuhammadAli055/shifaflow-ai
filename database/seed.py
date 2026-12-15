"""
ShifaFlow AI - schema setup, demo seeding and demo-data restoration.

Command line (run from the project root, with DATABASE_URL configured):

    python -m database.seed              # schema + reference data + 3 seed appointments
    python -m database.seed --schema     # only create tables/indexes
    python -m database.seed --reference  # only users, doctors, schedules
    python -m database.seed --reset      # only restore the 3 appointments (clears the rest)

Functions
---------
apply_schema() -> None
seed_reference_data() -> dict
restore_demo_data(conn=None) -> dict     # low-level helper for appointment_service.reset_demo_data
seed_all() -> dict

NOTE: the public, role-checked ``reset_demo_data(user_id)`` belongs to
``services/appointment_service.py``. It must verify the RECEPTION role first
(``auth_service.verify_role``) and then call ``restore_demo_data``.
This module does NOT check roles; the CLI uses database credentials directly.
"""
from __future__ import annotations

import argparse
import logging
import sys
from datetime import datetime
from pathlib import Path

# Allow ``python database/seed.py`` as well as ``python -m database.seed``.
_ROOT = str(Path(__file__).resolve().parent.parent)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import psycopg  # noqa: E402

import config  # noqa: E402
from database.connection import DatabaseError, get_connection  # noqa: E402
from services.auth_service import hash_password, verify_password  # noqa: E402
from utils.constants import (  # noqa: E402
    DEMO_DOCTORS,
    DEMO_PASSWORD,
    DEMO_USERS,
    RESET_TABLES,
    SEED_APPOINTMENTS,
    STATUS_BOOKED,
)

logger = logging.getLogger(__name__)

SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"


def apply_schema() -> None:
    """Create all tables, indexes and constraints (idempotent). Raises DatabaseError."""
    sql = SCHEMA_PATH.read_text(encoding="utf-8")
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(sql)  # multiple statements are allowed when no parameters are passed


def seed_reference_data() -> dict:
    """
    Upsert the 5 demo users, 3 doctors and their weekly schedules (idempotent, one transaction).

    Existing demo users keep their id; their name/role are re-asserted and the
    password hash is only replaced if it no longer matches the demo password.
    Returns counts: {"users": 5, "doctors": 3, "schedules": 10}.
    """
    schedules = 0
    with get_connection() as conn:
        with conn.cursor() as cur:
            for user in DEMO_USERS:
                cur.execute("SELECT id, password_hash FROM users WHERE email = %s", (user["email"],))
                existing = cur.fetchone()
                if existing is None:
                    cur.execute(
                        "INSERT INTO users (id, name, email, password_hash, role) VALUES (%s, %s, %s, %s, %s)",
                        (user["id"], user["name"], user["email"], hash_password(DEMO_PASSWORD), user["role"]),
                    )
                else:
                    pw_hash = existing["password_hash"]
                    if not verify_password(DEMO_PASSWORD, pw_hash):
                        pw_hash = hash_password(DEMO_PASSWORD)
                    cur.execute(
                        "UPDATE users SET name = %s, role = %s, password_hash = %s WHERE id = %s",
                        (user["name"], user["role"], pw_hash, existing["id"]),
                    )

            for doc in DEMO_DOCTORS:
                cur.execute(
                    """
                    INSERT INTO doctors (id, name, speciality, active)
                    VALUES (%s, %s, %s, TRUE)
                    ON CONFLICT (id) DO UPDATE
                        SET name = EXCLUDED.name, speciality = EXCLUDED.speciality, active = TRUE
                    """,
                    (doc["id"], doc["name"], doc["speciality"]),
                )
                cur.execute("DELETE FROM doctor_schedules WHERE doctor_id = %s", (doc["id"],))
                for weekday in doc["weekdays"]:
                    cur.execute(
                        "INSERT INTO doctor_schedules (doctor_id, weekday, start_time, end_time) "
                        "VALUES (%s, %s, %s, %s)",
                        (doc["id"], weekday, doc["start_time"], doc["end_time"]),
                    )
                    schedules += 1
    return {"users": len(DEMO_USERS), "doctors": len(DEMO_DOCTORS), "schedules": schedules}


def restore_demo_data(conn: psycopg.Connection | None = None) -> dict:
    """
    Restore the demo transactional data: delete all change logs, pending proposals,
    chat messages and appointments, then insert exactly the 3 seed appointments.
    Users, doctors and doctor schedules are NOT touched.

    Transactional: either everything is restored or nothing changes.

    ``conn`` (optional): a connection obtained from ``get_connection()``. Pass it to run
    inside the caller's transaction (the caller's ``with`` block commits/rolls back and
    converts errors to DatabaseError). If omitted, this function opens its own.

    Returns {"deleted": {table: n, ...}, "appointments_restored": 3}.
    Raises DatabaseError if the reference data is missing or the database fails.
    The caller MUST verify the RECEPTION role before calling this.
    """
    if conn is not None:
        return _restore(conn)
    with get_connection() as own_conn:
        return _restore(own_conn)


def _restore(conn: psycopg.Connection) -> dict:
    emails = [a["patient_email"] for a in SEED_APPOINTMENTS]
    doctor_ids = [a["doctor_id"] for a in SEED_APPOINTMENTS]

    with conn.cursor() as cur:
        # Reference data must exist, otherwise the inserts below cannot succeed.
        cur.execute("SELECT count(*) AS n FROM users WHERE email = ANY(%s)", (emails,))
        users_found = cur.fetchone()["n"]
        cur.execute("SELECT count(*) AS n FROM doctors WHERE id = ANY(%s::uuid[])", (doctor_ids,))
        doctors_found = cur.fetchone()["n"]
        if users_found != len(set(emails)) or doctors_found != len(set(doctor_ids)):
            raise DatabaseError("Demo users or doctors are missing. Run: python -m database.seed")

        # Block concurrent bookings while the table is rewritten.
        cur.execute("LOCK TABLE appointments IN EXCLUSIVE MODE")

        deleted: dict[str, int] = {}
        for table in RESET_TABLES:  # fixed internal tuple, never user input
            cur.execute(f"DELETE FROM {table}")
            deleted[table] = cur.rowcount

        for appt in SEED_APPOINTMENTS:
            start = datetime.combine(appt["local_date"], appt["local_time"], tzinfo=config.CLINIC_TZ)
            cur.execute(
                """
                INSERT INTO appointments (id, patient_id, doctor_id, start_time, status, reason)
                VALUES (%s, (SELECT id FROM users WHERE email = %s), %s, %s, %s, %s)
                """,
                (appt["id"], appt["patient_email"], appt["doctor_id"], start, STATUS_BOOKED, appt["reason"]),
            )
    return {"deleted": deleted, "appointments_restored": len(SEED_APPOINTMENTS)}


def seed_all() -> dict:
    """Apply the schema, seed reference data and restore the 3 appointments."""
    apply_schema()
    reference = seed_reference_data()
    restored = restore_demo_data()
    return {"reference": reference, "restored": restored}


def _main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="ShifaFlow AI database setup and demo seeding.")
    parser.add_argument("--schema", action="store_true", help="create tables and indexes only")
    parser.add_argument("--reference", action="store_true", help="seed users, doctors and schedules only")
    parser.add_argument("--reset", action="store_true", help="restore the 3 demo appointments only")
    args = parser.parse_args(argv)

    run_all = not (args.schema or args.reference or args.reset)
    try:
        if run_all or args.schema:
            apply_schema()
            print("Schema applied.")
        if run_all or args.reference:
            print("Reference data:", seed_reference_data())
        if run_all or args.reset:
            print("Demo appointments:", restore_demo_data())
    except DatabaseError as exc:
        print(f"Database error: {exc.message}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(_main())
