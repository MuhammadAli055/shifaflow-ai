"""
OPTIONAL verification script for the Account 1 foundation (NOT part of the six owned files).

Run from the project root against a DISPOSABLE PostgreSQL database (it wipes demo data!):
    DATABASE_URL=postgresql://... python test_foundation.py
"""
import os
import sys
import threading
import uuid
from datetime import datetime, time, timedelta

sys.path.insert(0, os.getcwd())

import psycopg  # noqa: E402

import config  # noqa: E402
from database import seed  # noqa: E402
from database.connection import (  # noqa: E402
    DatabaseError, check_connection, execute, fetch_all, fetch_one, get_connection, is_slot_conflict,
)
from services import auth_service as auth  # noqa: E402
from utils import constants as C  # noqa: E402

RESULTS = []


def check(name, condition, detail=""):
    RESULTS.append((name, bool(condition)))
    print(("PASS  " if condition else "FAIL  ") + name + (f"   [{detail}]" if detail and not condition else ""))


def expect_raises(exc_type, fn):
    try:
        fn()
    except exc_type as e:
        return e
    except Exception as e:  # wrong type
        return None
    return None


REAL_URL = os.environ["DATABASE_URL"]
PW = C.DEMO_PASSWORD

# ---------------------------------------------------------------- connection / schema
check("connection: check_connection() is True", check_connection())
seed.seed_all()
tables = {r["tablename"] for r in fetch_all("SELECT tablename FROM pg_tables WHERE schemaname='public'")}
expected = {"users", "doctors", "doctor_schedules", "appointments", "chat_messages", "pending_proposals", "change_logs"}
check("schema: all 7 tables exist", expected <= tables, tables)
cols = {r["column_name"] for r in fetch_all("SELECT column_name FROM information_schema.columns WHERE table_name='pending_proposals'")}
check("schema: pending_proposals has doctor_id and reason", {"doctor_id", "reason"} <= cols)
idx = fetch_one("SELECT indexdef FROM pg_indexes WHERE indexname='unique_active_doctor_slot'")
check("schema: unique_active_doctor_slot is a partial unique index on BOOKED",
      idx and "UNIQUE" in idx["indexdef"] and "BOOKED" in idx["indexdef"], idx)
rls = fetch_all("SELECT relname FROM pg_class WHERE relname = ANY(%s) AND relrowsecurity", (list(expected),))
check("schema: RLS enabled on all 7 tables", len(rls) == 7, rls)
seed.apply_schema()
check("schema: apply_schema() is idempotent (second run ok)", True)

# ---------------------------------------------------------------- seeding
seed.seed_all()
seed.seed_all()
check("seed: 5 users after running twice", fetch_one("SELECT count(*) n FROM users")["n"] == 5)
check("seed: 3 doctors", fetch_one("SELECT count(*) n FROM doctors")["n"] == 3)
check("seed: 10 schedule rows (5+3+2)", fetch_one("SELECT count(*) n FROM doctor_schedules")["n"] == 10)
appts = fetch_all("SELECT * FROM appointments")
check("seed: exactly 3 BOOKED appointments", len(appts) == 3 and all(a["status"] == "BOOKED" for a in appts))
check("seed: Hira has no appointments", fetch_one(
    "SELECT count(*) n FROM appointments a JOIN users u ON u.id=a.patient_id WHERE u.email='hira@shifacare.example'")["n"] == 0)
check("seed: change_logs/chat/proposals empty",
      all(fetch_one(f"SELECT count(*) n FROM {t}")["n"] == 0 for t in ("change_logs", "chat_messages", "pending_proposals")))
sched = {r["name"]: r for r in fetch_all(
    "SELECT d.name, array_agg(s.weekday ORDER BY s.weekday) days, min(s.start_time) st, min(s.end_time) en "
    "FROM doctors d JOIN doctor_schedules s ON s.doctor_id=d.id GROUP BY d.name")}
check("seed: Nadia Mon-Fri 10:00-13:00", sched["Dr. Nadia Rehman"]["days"] == [0, 1, 2, 3, 4]
      and sched["Dr. Nadia Rehman"]["st"] == time(10) and sched["Dr. Nadia Rehman"]["en"] == time(13))
check("seed: Kashif Mon/Wed/Fri 15:00-18:00", sched["Dr. Kashif Mir"]["days"] == [0, 2, 4]
      and sched["Dr. Kashif Mir"]["st"] == time(15) and sched["Dr. Kashif Mir"]["en"] == time(18))
check("seed: Amna Tue/Thu 11:00-14:00", sched["Dr. Amna Farooq"]["days"] == [1, 3]
      and sched["Dr. Amna Farooq"]["st"] == time(11) and sched["Dr. Amna Farooq"]["en"] == time(14))
by_email = {r["email"]: r for r in fetch_all(
    "SELECT u.email, a.start_time, a.reason, d.name dn FROM appointments a JOIN users u ON u.id=a.patient_id JOIN doctors d ON d.id=a.doctor_id")}
def local(e): return by_email[e]["start_time"].astimezone(config.CLINIC_TZ)
check("seed: Bilal -> Nadia 2026-12-17 11:00", by_email["bilal@shifacare.example"]["dn"] == "Dr. Nadia Rehman"
      and local("bilal@shifacare.example").replace(tzinfo=None) == datetime(2026, 12, 17, 11, 0))
check("seed: Usama -> Kashif 2026-12-16 16:00", by_email["usama@shifacare.example"]["dn"] == "Dr. Kashif Mir"
      and local("usama@shifacare.example").replace(tzinfo=None) == datetime(2026, 12, 16, 16, 0))
check("seed: Rabia -> Amna 2026-12-17 11:00, reason 'For her child'", by_email["rabia@shifacare.example"]["dn"] == "Dr. Amna Farooq"
      and local("rabia@shifacare.example").replace(tzinfo=None) == datetime(2026, 12, 17, 11, 0)
      and by_email["rabia@shifacare.example"]["reason"] == "For her child")
check("seed: Bilal/Usama reasons are NULL", by_email["bilal@shifacare.example"]["reason"] is None and by_email["usama@shifacare.example"]["reason"] is None)
hashes = [r["password_hash"] for r in fetch_all("SELECT password_hash FROM users")]
check("seed: no plaintext passwords stored (all bcrypt)", all(h.startswith("$2") and PW not in h for h in hashes))
before = fetch_one("SELECT password_hash FROM users WHERE email='bilal@shifacare.example'")["password_hash"]
seed.seed_reference_data()
after = fetch_one("SELECT password_hash FROM users WHERE email='bilal@shifacare.example'")["password_hash"]
check("seed: reseeding keeps a valid existing hash (no needless rehash)", before == after)
execute("UPDATE users SET password_hash=%s WHERE email='hira@shifacare.example'", (auth.hash_password("Other1!"),))
seed.seed_reference_data()
check("seed: reseeding repairs a changed demo password", auth.authenticate_user("hira@shifacare.example", PW) is not None)

# ---------------------------------------------------------------- authentication
for u in C.DEMO_USERS:
    res = auth.authenticate_user(u["email"], PW)
    check(f"auth: login ok {u['email']} -> {u['role']}", res == {"id": u["id"], "name": u["name"], "email": u["email"], "role": u["role"]}, res)
check("auth: wrong password -> None", auth.authenticate_user("bilal@shifacare.example", "wrong") is None)
check("auth: unknown email -> None", auth.authenticate_user("nobody@shifacare.example", PW) is None)
check("auth: empty inputs -> None", auth.authenticate_user("", "") is None and auth.authenticate_user("bilal@shifacare.example", "") is None)
check("auth: non-string inputs -> None", auth.authenticate_user(None, PW) is None and auth.authenticate_user("bilal@shifacare.example", None) is None)
check("auth: email case/whitespace normalised", auth.authenticate_user("  BILAL@ShifaCare.Example ", PW) is not None)
check("auth: password is case sensitive", auth.authenticate_user("bilal@shifacare.example", "demo123!") is None)
check("auth: >72-byte password -> None (no crash)", auth.authenticate_user("bilal@shifacare.example", "x" * 100) is None)
check("auth: SQL-injection style email -> None", auth.authenticate_user("' OR '1'='1' --", PW) is None)
check("auth: result has no password_hash and id is str",
      "password_hash" not in auth.authenticate_user("bilal@shifacare.example", PW) and isinstance(auth.authenticate_user("bilal@shifacare.example", PW)["id"], str))

# password helpers
h1, h2 = auth.hash_password(PW), auth.hash_password(PW)
check("password: salted (two hashes differ)", h1 != h2)
check("password: verify true/false", auth.verify_password(PW, h1) and not auth.verify_password("nope", h1))
check("password: verify with garbage hash -> False (no crash)", auth.verify_password(PW, "not-a-hash") is False)
check("password: hash_password('') raises ValueError", expect_raises(ValueError, lambda: auth.hash_password("")) is not None)
check("password: hash_password(>72 bytes) raises ValueError", expect_raises(ValueError, lambda: auth.hash_password("y" * 80)) is not None)

# ---------------------------------------------------------------- roles
rec, bil = C.DEMO_USERS[0]["id"], C.DEMO_USERS[1]["id"]
r = auth.verify_role(rec, C.ROLE_RECEPTION)
check("role: reception verified as RECEPTION", r["success"] and r["data"]["role"] == "RECEPTION" and r["error_code"] is None)
r = auth.verify_role(bil, C.ROLE_RECEPTION)
check("role: patient rejected as RECEPTION (UNAUTHORIZED)", not r["success"] and r["error_code"] == "UNAUTHORIZED" and r["data"] is None)
check("role: patient verified as PATIENT", auth.verify_role(bil, C.ROLE_PATIENT)["success"])
check("role: unknown uuid rejected", auth.verify_role(str(uuid.uuid4()), C.ROLE_RECEPTION)["error_code"] == "UNAUTHORIZED")
check("role: malformed id rejected without DB error", auth.verify_role("not-a-uuid", C.ROLE_RECEPTION)["error_code"] == "UNAUTHORIZED")
check("role: SQL-injection style id rejected", auth.verify_role("' OR 1=1 --", C.ROLE_RECEPTION)["error_code"] == "UNAUTHORIZED")
check("role: invalid role name raises ValueError", expect_raises(ValueError, lambda: auth.verify_role(rec, "ADMIN")) is not None)
check("role: is_reception true/false", auth.is_reception(rec) and not auth.is_reception(bil))
check("role: get_user_by_id returns contract dict", auth.get_user_by_id(bil) == {"id": bil, "name": "Bilal Hassan", "email": "bilal@shifacare.example", "role": "PATIENT"})

# ---------------------------------------------------------------- timezone / types
row = fetch_one("SELECT id, start_time FROM appointments WHERE id=%s", (C.SEED_APPOINTMENTS[0]["id"],))
check("types: UUID column returned as str", isinstance(row["id"], str))
check("types: timestamptz is timezone-aware", row["start_time"].tzinfo is not None and row["start_time"].utcoffset() is not None)
check("types: stored instant is 06:00 UTC (11:00 PKT)", row["start_time"].astimezone(config.CLINIC_TZ).hour == 11
      and row["start_time"].utcoffset() == timedelta(0))
check("config: CLINIC_TODAY defaults to 2026-12-15 and TIMEZONE to Asia/Karachi",
      str(config.CLINIC_TODAY) == "2026-12-15" and config.TIMEZONE == "Asia/Karachi")

# ---------------------------------------------------------------- double-booking protection
bilal_slot = fetch_one("SELECT doctor_id, start_time FROM appointments WHERE id=%s", (C.SEED_APPOINTMENTS[0]["id"],))
hira = C.DEMO_USERS[4]["id"]
INS = "INSERT INTO appointments (patient_id, doctor_id, start_time, status) VALUES (%s, %s, %s, %s)"
e = expect_raises(DatabaseError, lambda: execute(INS, (hira, bilal_slot["doctor_id"], bilal_slot["start_time"], "BOOKED")))
check("double-booking: duplicate BOOKED slot rejected by the database", e is not None)
check("double-booking: is_slot_conflict(DatabaseError) is True", e is not None and is_slot_conflict(e), getattr(e, "constraint", None))
check("double-booking: error message is safe (no SQL/index name)", e is not None and "unique_active" not in e.message and "INSERT" not in e.message)
try:
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(INS, (hira, bilal_slot["doctor_id"], bilal_slot["start_time"], "BOOKED"))
except DatabaseError as exc:
    check("double-booking: conflict detected inside get_connection() transaction", is_slot_conflict(exc))
check("double-booking: a CANCELLED row for the same slot is allowed", execute(INS, (hira, bilal_slot["doctor_id"], bilal_slot["start_time"], "CANCELLED")) == 1)
check("double-booking: is_slot_conflict(other error) is False", not is_slot_conflict(ValueError("x")) and not is_slot_conflict(DatabaseError("x")))
execute("UPDATE appointments SET status='CANCELLED' WHERE id=%s", (C.SEED_APPOINTMENTS[0]["id"],))
check("double-booking: slot reusable after the original is cancelled",
      execute(INS, (hira, bilal_slot["doctor_id"], bilal_slot["start_time"], "BOOKED")) == 1)
seed.restore_demo_data()

# concurrency: 8 threads race for one free slot -> exactly one winner
free_slot = datetime(2026, 12, 18, 15, 30, tzinfo=config.CLINIC_TZ)
outcomes = []
def race():
    try:
        execute(INS, (hira, C.DOCTOR_KASHIF_ID, free_slot, "BOOKED"))
        outcomes.append("ok")
    except DatabaseError as ex:
        outcomes.append("conflict" if is_slot_conflict(ex) else "other")
threads = [threading.Thread(target=race) for _ in range(8)]
[t.start() for t in threads]; [t.join() for t in threads]
check("double-booking: 8 concurrent attempts -> exactly 1 succeeds, 7 clean conflicts",
      outcomes.count("ok") == 1 and outcomes.count("conflict") == 7, outcomes)
seed.restore_demo_data()

# ---------------------------------------------------------------- rollback
n0 = fetch_one("SELECT count(*) n FROM chat_messages")["n"]
class Boom(Exception): pass
try:
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("INSERT INTO chat_messages (patient_id, role, message) VALUES (%s,'USER','hello')", (bil,))
        raise Boom()
except Boom:
    pass
check("rollback: Python exception inside the block rolls the insert back",
      fetch_one("SELECT count(*) n FROM chat_messages")["n"] == n0)
try:
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("INSERT INTO chat_messages (patient_id, role, message) VALUES (%s,'USER','first')", (bil,))
            cur.execute(INS, (hira, bilal_slot["doctor_id"], bilal_slot["start_time"], "BOOKED"))  # conflicts
except DatabaseError:
    pass
check("rollback: failing 2nd statement undoes the 1st statement", fetch_one("SELECT count(*) n FROM chat_messages")["n"] == n0)
raised = False
try:
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("INSERT INTO chat_messages (patient_id, role, message) VALUES (%s,'BOT','bad role')", (bil,))
except DatabaseError as exc:
    raised = exc.sqlstate == "23514" and not is_slot_conflict(exc)
check("constraints: invalid chat role rejected (CHECK) as DatabaseError, not a slot conflict", raised)
with get_connection() as conn:
    with conn.cursor() as cur:
        cur.execute("INSERT INTO chat_messages (patient_id, role, message) VALUES (%s,'USER','kept')", (bil,))
check("rollback: normal exit commits", fetch_one("SELECT count(*) n FROM chat_messages")["n"] == n0 + 1)

# ---------------------------------------------------------------- reset helper
rabia = C.DEMO_USERS[3]["id"]
execute("INSERT INTO pending_proposals (patient_id, action, new_start, doctor_id, reason) VALUES (%s,'BOOK',%s,%s,'checkup')",
        (bil, free_slot, C.DOCTOR_NADIA_ID))
extra = fetch_one(INS + " RETURNING id", (hira, C.DOCTOR_NADIA_ID, free_slot + timedelta(hours=-5), "BOOKED"))
execute("INSERT INTO change_logs (appointment_id, action, new_start, changed_by) VALUES (%s,'BOOKED',%s,%s)", (extra["id"], free_slot, hira))
before_users = fetch_one("SELECT count(*) n FROM users")["n"]
summary = seed.restore_demo_data()
check("reset: returns 3 restored", summary["appointments_restored"] == 3)
check("reset: exactly 3 BOOKED appointments remain", fetch_one("SELECT count(*) n FROM appointments WHERE status='BOOKED'")["n"] == 3
      and fetch_one("SELECT count(*) n FROM appointments")["n"] == 3)
check("reset: chat, proposals, change history cleared",
      all(fetch_one(f"SELECT count(*) n FROM {t}")["n"] == 0 for t in ("chat_messages", "pending_proposals", "change_logs")))
check("reset: users, doctors, schedules preserved",
      fetch_one("SELECT count(*) n FROM users")["n"] == before_users and fetch_one("SELECT count(*) n FROM doctor_schedules")["n"] == 10)
check("reset: Hira has no appointments", fetch_one("SELECT count(*) n FROM appointments WHERE patient_id=%s", (hira,))["n"] == 0)
seed.restore_demo_data(); seed.restore_demo_data()
check("reset: repeated resets leave no duplicate seed appointments", fetch_one("SELECT count(*) n FROM appointments")["n"] == 3)
# restore inside caller's transaction rolls back with the caller
execute("INSERT INTO chat_messages (patient_id, role, message) VALUES (%s,'USER','survivor')", (bil,))
try:
    with get_connection() as conn:
        seed.restore_demo_data(conn)
        raise Boom()
except Boom:
    pass
check("reset: restore_demo_data(conn) rolls back with the caller's transaction",
      fetch_one("SELECT count(*) n FROM chat_messages")["n"] == 1)
seed.restore_demo_data()
# missing reference data -> DatabaseError and nothing deleted
execute("INSERT INTO chat_messages (patient_id, role, message) VALUES (%s,'USER','survivor2')", (bil,))
execute("DELETE FROM appointments WHERE patient_id=%s", (rabia,))
execute("DELETE FROM users WHERE id=%s", (rabia,))
e = expect_raises(DatabaseError, seed.restore_demo_data)
check("reset: missing demo user -> DatabaseError", e is not None)
check("reset: failed reset deletes nothing", fetch_one("SELECT count(*) n FROM chat_messages")["n"] == 1)
seed.seed_all()
check("reset: seed_all() repairs missing reference data", fetch_one("SELECT count(*) n FROM users")["n"] == 5
      and fetch_one("SELECT count(*) n FROM appointments")["n"] == 3)

# ---------------------------------------------------------------- updated_at trigger
a0 = fetch_one("SELECT updated_at FROM appointments WHERE id=%s", (C.SEED_APPOINTMENTS[0]["id"],))["updated_at"]
execute("UPDATE appointments SET reason='x' WHERE id=%s", (C.SEED_APPOINTMENTS[0]["id"],))
a1 = fetch_one("SELECT updated_at FROM appointments WHERE id=%s", (C.SEED_APPOINTMENTS[0]["id"],))["updated_at"]
check("trigger: updated_at changes on UPDATE", a1 > a0)
seed.restore_demo_data()

# ---------------------------------------------------------------- error handling
def with_url(url, fn):
    old = os.environ.get("DATABASE_URL")
    if url is None:
        os.environ.pop("DATABASE_URL", None)
    else:
        os.environ["DATABASE_URL"] = url
    try:
        return fn()
    finally:
        os.environ["DATABASE_URL"] = old

e = with_url("postgresql://postgres:SuperSecretPw@localhost:5999/nope", lambda: expect_raises(DatabaseError, lambda: fetch_one("SELECT 1")))
check("errors: unreachable DB -> DatabaseError", e is not None)
check("errors: message leaks no password/host/port", e is not None and not any(s in e.message for s in ("SuperSecretPw", "localhost", "5999")), e and e.message)
e = with_url("postgresql://postgres:wrongpw@localhost:5432/shifaflow_test", lambda: expect_raises(DatabaseError, lambda: fetch_one("SELECT 1")))
check("errors: bad credentials -> DatabaseError without secrets", e is not None and "wrongpw" not in e.message)
e = with_url("YOUR_SUPABASE_POSTGRES_CONNECTION_STRING", lambda: expect_raises(DatabaseError, lambda: fetch_one("SELECT 1")))
check("errors: placeholder DATABASE_URL -> DatabaseError('not configured')", e is not None and "not configured" in e.message)
e = expect_raises(DatabaseError, lambda: fetch_one("SELECT * FROM table_that_does_not_exist"))
check("errors: bad SQL -> DatabaseError with generic message", e is not None and "table_that_does_not_exist" not in e.message)
check("errors: DatabaseError carries DATABASE_ERROR code", e is not None and e.error_code == "DATABASE_ERROR")
check("errors: authenticate_user raises DatabaseError when DB is down",
      with_url("postgresql://postgres:x@localhost:5999/nope", lambda: expect_raises(DatabaseError, lambda: auth.authenticate_user("bilal@shifacare.example", PW))) is not None)
check("errors: check_connection() False (no raise) when DB is down",
      with_url("postgresql://postgres:x@localhost:5999/nope", check_connection) is False)
check("errors: DB still healthy afterwards", check_connection())

# ---------------------------------------------------------------- summary
failed = [n for n, ok in RESULTS if not ok]
print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed")
if failed:
    print("FAILED:", *failed, sep="\n  - ")
    sys.exit(1)
