"""
Integration tests for services/scheduling.py and services/appointment_service.py.

They run against a REAL PostgreSQL database (double booking is enforced by a partial unique
index, so mocks would prove nothing) and they DELETE data (reset tests), so they only run when
SHIFAFLOW_TEST_DATABASE_URL points at a throw-away database. A Supabase URL is refused.

    export SHIFAFLOW_TEST_DATABASE_URL=postgresql://postgres:pw@127.0.0.1:5432/shifaflow_test
    python -m unittest tests.test_scheduling_appointments -v

Only the standard library's unittest is used (no extra dependency).
"""
from __future__ import annotations

import os
import sys
import threading
import unittest
from unittest import mock
from datetime import date, datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

TEST_URL = os.environ.get("SHIFAFLOW_TEST_DATABASE_URL")
if not TEST_URL:
    raise unittest.SkipTest("Set SHIFAFLOW_TEST_DATABASE_URL to a throw-away PostgreSQL database to run these tests.")
if "supabase" in TEST_URL.lower():
    raise RuntimeError("Refusing to run destructive tests against a Supabase database.")

# Must be set before config is imported (config never overrides variables that already exist).
os.environ["DATABASE_URL"] = TEST_URL
os.environ["CLINIC_TODAY"] = "2026-12-15"
os.environ["TIMEZONE"] = "Asia/Karachi"

import config  # noqa: E402
from database.connection import DatabaseError, execute, fetch_all, fetch_one, is_slot_conflict  # noqa: E402
from database.seed import apply_schema, restore_demo_data, seed_reference_data  # noqa: E402
from services import appointment_service as svc  # noqa: E402
from services import scheduling  # noqa: E402
from utils.constants import (  # noqa: E402
    DEMO_USERS,
    DOCTOR_AMNA_ID,
    DOCTOR_KASHIF_ID,
    DOCTOR_NADIA_ID,
    SEED_APPOINTMENTS,
)

RECEPTION, BILAL, USAMA, RABIA, HIRA = (u["id"] for u in DEMO_USERS)
BILAL_APPT, USAMA_APPT, RABIA_APPT = (a["id"] for a in SEED_APPOINTMENTS)


def at(day: int, hour: int, minute: int = 0, month: int = 12, year: int = 2026) -> datetime:
    """A clinic-local (Asia/Karachi) datetime."""
    return datetime(year, month, day, hour, minute, tzinfo=config.CLINIC_TZ)


def times(slots: list[dict]) -> list[str]:
    return [s["start_time"].strftime("%H:%M") for s in slots]


def count(table: str, where: str = "TRUE", params: tuple = ()) -> int:
    return fetch_one(f"SELECT count(*) AS n FROM {table} WHERE {where}", params)["n"]  # test-only, fixed names


def setUpModule() -> None:
    apply_schema()
    seed_reference_data()


class DBTestCase(unittest.TestCase):
    def setUp(self) -> None:
        restore_demo_data()  # known baseline: the 3 seed appointments

    def assertOk(self, result: dict) -> dict:
        self.assertTrue(result["success"], result)
        self.assertIsNone(result["error_code"])
        self.assertIsInstance(result["data"], (dict, list))
        return result["data"]

    def assertFails(self, result: dict, code: str) -> dict:
        self.assertEqual(set(result), {"success", "message", "data", "error_code"})
        self.assertFalse(result["success"], result)
        self.assertIsNone(result["data"])
        self.assertEqual(result["error_code"], code, result["message"])
        self.assertTrue(result["message"])
        return result

    def book(self, user: str, doctor: str, start: datetime, reason: str | None = None) -> dict:
        """propose + confirm; returns the confirmed appointment dict."""
        proposal = self.assertOk(svc.propose_booking(user, doctor, start, reason))
        return self.assertOk(svc.confirm_proposal(user, proposal["proposal_id"]))["appointment"]


# --- Availability ---------------------------------------------------------------------
class AvailableSlotTests(DBTestCase):
    def test_list_doctors(self):
        doctors = scheduling.list_doctors()
        self.assertEqual([d["name"] for d in doctors], ["Dr. Amna Farooq", "Dr. Kashif Mir", "Dr. Nadia Rehman"])
        kashif = next(d for d in doctors if d["id"] == DOCTOR_KASHIF_ID)
        self.assertEqual([s["weekday"] for s in kashif["schedule"]], [0, 2, 4])
        self.assertEqual(kashif["schedule_text"], "Monday, Wednesday and Friday, 3:00 PM to 6:00 PM")
        nadia = next(d for d in doctors if d["id"] == DOCTOR_NADIA_ID)
        self.assertEqual(nadia["schedule_text"], "Monday to Friday, 10:00 AM to 1:00 PM")
        self.assertIs(svc.list_doctors, scheduling.list_doctors)  # re-export

    def test_slots_exclude_booked_and_end_30_minutes_before_closing(self):
        slots = scheduling.get_available_slots(DOCTOR_NADIA_ID, date(2026, 12, 17))  # Bilal holds 11:00
        self.assertEqual(times(slots), ["10:00", "10:30", "11:30", "12:00", "12:30"])
        self.assertEqual(slots[0]["full_date_time"], "Thursday, 17 December 2026 at 10:00 AM")
        self.assertEqual(slots[-1]["end_time"] - slots[-1]["start_time"], scheduling.SLOT_DURATION)
        self.assertEqual(slots[0]["doctor_name"], "Dr. Nadia Rehman")

    def test_slots_other_doctors_follow_their_own_hours(self):
        self.assertEqual(
            times(scheduling.get_available_slots(DOCTOR_AMNA_ID, date(2026, 12, 17))),
            ["11:30", "12:00", "12:30", "13:00", "13:30"],  # 11:00-14:00 minus Rabia's 11:00
        )
        self.assertEqual(
            times(scheduling.get_available_slots(DOCTOR_KASHIF_ID, date(2026, 12, 16))),
            ["15:00", "15:30", "16:30", "17:00", "17:30"],  # 15:00-18:00 minus Usama's 16:00
        )

    def test_exclude_appointment_frees_its_own_slot_only(self):
        slots = scheduling.get_available_slots(DOCTOR_NADIA_ID, date(2026, 12, 17), BILAL_APPT)
        self.assertIn("11:00", times(slots))
        other = scheduling.get_available_slots(DOCTOR_AMNA_ID, date(2026, 12, 17), BILAL_APPT)
        self.assertNotIn("11:00", times(other))  # Rabia's slot stays occupied

    def test_clinic_date_itself_is_bookable(self):
        self.assertEqual(len(scheduling.get_available_slots(DOCTOR_NADIA_ID, date(2026, 12, 15))), 6)

    def test_no_slots_when_closed_not_working_past_or_invalid(self):
        self.assertEqual(scheduling.get_available_slots(DOCTOR_NADIA_ID, date(2026, 12, 19)), [])  # Saturday
        self.assertEqual(scheduling.get_available_slots(DOCTOR_NADIA_ID, date(2026, 12, 20)), [])  # Sunday
        self.assertEqual(scheduling.get_available_slots(DOCTOR_KASHIF_ID, date(2026, 12, 15)), [])  # Kashif: Mon/Wed/Fri
        self.assertEqual(scheduling.get_available_slots(DOCTOR_AMNA_ID, date(2026, 12, 21)), [])  # Amna: Tue/Thu
        self.assertEqual(scheduling.get_available_slots(DOCTOR_NADIA_ID, date(2026, 12, 14)), [])  # before clinic date
        self.assertEqual(scheduling.get_available_slots("not-a-uuid", date(2026, 12, 17)), [])
        self.assertEqual(scheduling.get_available_slots("d0000000-0000-4000-8000-0000000000ff", date(2026, 12, 17)), [])
        self.assertEqual(scheduling.get_available_slots(DOCTOR_NADIA_ID, "2026-12-17"), [])

    def test_cancelled_appointment_does_not_block_a_slot(self):
        execute("UPDATE appointments SET status = 'CANCELLED' WHERE id = %s", (BILAL_APPT,))
        self.assertIn("11:00", times(scheduling.get_available_slots(DOCTOR_NADIA_ID, date(2026, 12, 17))))

    def test_inactive_doctor_has_no_slots_and_is_not_listed(self):
        execute("UPDATE doctors SET active = FALSE WHERE id = %s", (DOCTOR_AMNA_ID,))
        try:
            self.assertEqual(scheduling.get_available_slots(DOCTOR_AMNA_ID, date(2026, 12, 22)), [])
            self.assertNotIn(DOCTOR_AMNA_ID, [d["id"] for d in scheduling.list_doctors()])
            self.assertFails(svc.propose_booking(HIRA, DOCTOR_AMNA_ID, at(22, 11)), "DOCTOR_NOT_WORKING")
        finally:
            execute("UPDATE doctors SET active = TRUE WHERE id = %s", (DOCTOR_AMNA_ID,))


# --- Schedule validation ----------------------------------------------------------------
class ScheduleValidationTests(DBTestCase):
    def assertNothingChanged(self):
        self.assertEqual(count("appointments"), 3)
        self.assertEqual(count("pending_proposals"), 0)
        self.assertEqual(count("change_logs"), 0)

    def test_saturday_is_closed(self):
        result = self.assertFails(svc.propose_booking(HIRA, DOCTOR_NADIA_ID, at(19, 10)), "CLINIC_CLOSED")
        self.assertIn("closed", result["message"])
        self.assertIn("Monday, 21 December 2026 at 10:00 AM", result["message"])  # real next free slot
        self.assertNothingChanged()

    def test_sunday_is_closed(self):
        self.assertFails(svc.propose_booking(HIRA, DOCTOR_NADIA_ID, at(20, 10)), "CLINIC_CLOSED")
        self.assertNothingChanged()

    def test_doctor_not_working_that_weekday(self):
        result = self.assertFails(svc.propose_booking(HIRA, DOCTOR_KASHIF_ID, at(22, 16)), "DOCTOR_NOT_WORKING")  # Tuesday
        self.assertIn("Monday, Wednesday and Friday", result["message"])
        self.assertFails(svc.propose_booking(HIRA, DOCTOR_AMNA_ID, at(21, 11)), "DOCTOR_NOT_WORKING")  # Monday
        self.assertNothingChanged()

    def test_outside_working_hours_or_off_the_30_minute_grid(self):
        cases = [
            (DOCTOR_NADIA_ID, at(18, 9, 30)),    # before opening
            (DOCTOR_NADIA_ID, at(18, 13, 0)),    # closing time: no appointment may start then
            (DOCTOR_NADIA_ID, at(18, 15, 0)),    # afternoon
            (DOCTOR_NADIA_ID, at(18, 10, 15)),   # off grid
            (DOCTOR_NADIA_ID, at(18, 10, 45)),
            (DOCTOR_KASHIF_ID, at(18, 18, 0)),
            (DOCTOR_KASHIF_ID, at(18, 14, 30)),
            (DOCTOR_AMNA_ID, at(17, 10, 30)),
            (DOCTOR_AMNA_ID, at(17, 14, 0)),
        ]
        for doctor, start in cases:
            with self.subTest(doctor=doctor, start=start.isoformat()):
                result = self.assertFails(svc.propose_booking(HIRA, doctor, start), "INVALID_TIME")
                self.assertIn("30-minute", result["message"])
        with self.subTest("seconds"):
            self.assertFails(svc.propose_booking(HIRA, DOCTOR_NADIA_ID, datetime(2026, 12, 18, 10, 0, 30, tzinfo=config.CLINIC_TZ)), "INVALID_TIME")
        self.assertNothingChanged()

    def test_first_and_last_valid_slots_are_accepted(self):
        self.assertOk(svc.propose_booking(HIRA, DOCTOR_NADIA_ID, at(18, 10, 0)))
        self.assertOk(svc.propose_booking(HIRA, DOCTOR_NADIA_ID, at(18, 12, 30)))  # last start: 30 min before 13:00
        self.assertOk(svc.propose_booking(HIRA, DOCTOR_KASHIF_ID, at(18, 17, 30)))

    def test_date_in_past(self):
        result = self.assertFails(svc.propose_booking(HIRA, DOCTOR_NADIA_ID, at(14, 10)), "DATE_IN_PAST")
        self.assertIn("Tuesday, 15 December 2026", result["message"])
        self.assertNothingChanged()

    def test_bad_input_is_a_validation_error(self):
        self.assertFails(svc.propose_booking(HIRA, "not-a-uuid", at(18, 10)), "VALIDATION_ERROR")
        self.assertFails(svc.propose_booking(HIRA, "d0000000-0000-4000-8000-0000000000ff", at(18, 10)), "VALIDATION_ERROR")
        self.assertFails(svc.propose_booking(HIRA, DOCTOR_NADIA_ID, "2026-12-18 10:00"), "VALIDATION_ERROR")
        self.assertFails(svc.propose_booking(HIRA, DOCTOR_NADIA_ID, at(18, 10), reason=123), "VALIDATION_ERROR")
        self.assertNothingChanged()

    def test_aware_datetimes_are_converted_to_clinic_time(self):
        utc = datetime(2026, 12, 18, 5, 0, tzinfo=timezone.utc)  # 10:00 in Karachi (UTC+5)
        proposal = self.assertOk(svc.propose_booking(HIRA, DOCTOR_NADIA_ID, utc))
        self.assertEqual(proposal["full_date_time"], "Friday, 18 December 2026 at 10:00 AM")
        naive = self.assertOk(svc.propose_booking(HIRA, DOCTOR_NADIA_ID, datetime(2026, 12, 18, 10, 30)))
        self.assertEqual(naive["full_date_time"], "Friday, 18 December 2026 at 10:30 AM")


# --- Proposals, confirmation, rejection -----------------------------------------------------
class BookingFlowTests(DBTestCase):
    def test_proposal_changes_nothing_and_has_the_agreed_shape(self):
        result = svc.propose_booking(HIRA, DOCTOR_NADIA_ID, at(18, 10), "General checkup")
        proposal = self.assertOk(result)
        self.assertEqual(set(result), {"success", "message", "data", "error_code"})
        for key in ("proposal_id", "action", "appointment_id", "doctor_id", "doctor_name", "full_date_time",
                    "old_start", "new_start", "status"):
            self.assertIn(key, proposal)
        self.assertEqual(proposal["action"], "BOOK")
        self.assertIsNone(proposal["appointment_id"])
        self.assertIsNone(proposal["old_start"])
        self.assertEqual(proposal["new_start"], at(18, 10))
        self.assertEqual(proposal["doctor_id"], DOCTOR_NADIA_ID)
        self.assertEqual(proposal["doctor_name"], "Dr. Nadia Rehman")
        self.assertEqual(proposal["full_date_time"], "Friday, 18 December 2026 at 10:00 AM")
        self.assertEqual(proposal["status"], "PENDING")
        # Nothing was booked or logged:
        self.assertEqual(count("appointments"), 3)
        self.assertEqual(count("change_logs"), 0)
        self.assertEqual(svc.get_my_appointments(HIRA), [])
        self.assertIn("10:00", times(scheduling.get_available_slots(DOCTOR_NADIA_ID, date(2026, 12, 18))))
        self.assertEqual(fetch_one("SELECT status FROM pending_proposals WHERE id = %s", (proposal["proposal_id"],))["status"], "PENDING")

    def test_confirmation_books_logs_and_marks_proposal(self):
        proposal = self.assertOk(svc.propose_booking(HIRA, DOCTOR_NADIA_ID, at(18, 10), "General checkup"))
        data = self.assertOk(svc.confirm_proposal(HIRA, proposal["proposal_id"]))
        appt = data["appointment"]
        self.assertEqual(data["action"], "BOOK")
        self.assertEqual(appt["status"], "BOOKED")
        self.assertEqual(appt["patient_id"], HIRA)
        self.assertEqual(appt["patient_name"], "Hira Siddiqui")
        self.assertEqual(appt["reason"], "General checkup")
        self.assertEqual(appt["full_date_time"], "Friday, 18 December 2026 at 10:00 AM")
        self.assertEqual(data["proposal"]["status"], "CONFIRMED")

        mine = svc.get_my_appointments(HIRA)
        self.assertEqual([a["id"] for a in mine], [appt["id"]])
        self.assertEqual(count("appointments", "status = 'BOOKED'"), 4)
        log = fetch_one("SELECT * FROM change_logs WHERE appointment_id = %s", (appt["id"],))
        self.assertEqual((log["action"], log["changed_by"], log["old_start"]), ("BOOKED", HIRA, None))
        self.assertEqual(log["new_start"], at(18, 10))
        self.assertNotIn("10:00", times(scheduling.get_available_slots(DOCTOR_NADIA_ID, date(2026, 12, 18))))

    def test_confirming_twice_never_creates_a_duplicate(self):
        proposal = self.assertOk(svc.propose_booking(HIRA, DOCTOR_NADIA_ID, at(18, 10)))
        self.assertOk(svc.confirm_proposal(HIRA, proposal["proposal_id"]))
        self.assertFails(svc.confirm_proposal(HIRA, proposal["proposal_id"]), "VALIDATION_ERROR")
        self.assertEqual(count("appointments", "status = 'BOOKED'"), 4)
        self.assertEqual(count("change_logs"), 1)
        self.assertFails(svc.reject_proposal(HIRA, proposal["proposal_id"]), "VALIDATION_ERROR")

    def test_rejection_leaves_everything_untouched(self):
        before = fetch_all("SELECT id, patient_id, doctor_id, start_time, status, updated_at FROM appointments ORDER BY id")
        proposal = self.assertOk(svc.propose_booking(HIRA, DOCTOR_NADIA_ID, at(18, 10)))
        rejected = self.assertOk(svc.reject_proposal(HIRA, proposal["proposal_id"]))
        self.assertEqual(rejected["status"], "REJECTED")
        after = fetch_all("SELECT id, patient_id, doctor_id, start_time, status, updated_at FROM appointments ORDER BY id")
        self.assertEqual(before, after)
        self.assertEqual(count("change_logs"), 0)
        self.assertIn("10:00", times(scheduling.get_available_slots(DOCTOR_NADIA_ID, date(2026, 12, 18))))
        self.assertFails(svc.confirm_proposal(HIRA, proposal["proposal_id"]), "VALIDATION_ERROR")  # cannot confirm afterwards
        self.assertEqual(count("appointments"), 3)

    def test_rejecting_a_reschedule_keeps_the_original_appointment(self):
        proposal = self.assertOk(svc.propose_reschedule(BILAL, BILAL_APPT, at(18, 11)))
        self.assertOk(svc.reject_proposal(BILAL, proposal["proposal_id"]))
        appt = svc.get_my_appointments(BILAL)[0]
        self.assertEqual(appt["start_time"], at(17, 11))
        self.assertEqual(count("change_logs"), 0)


class DoubleBookingTests(DBTestCase):
    def test_occupied_slot_is_rejected_with_real_alternatives(self):
        result = self.assertFails(svc.propose_booking(USAMA, DOCTOR_NADIA_ID, at(17, 11)), "SLOT_UNAVAILABLE")
        alternatives = scheduling.find_alternative_slots(DOCTOR_NADIA_ID, date(2026, 12, 17), near=at(17, 11))
        self.assertEqual(len(alternatives), 3)
        free = {s["full_date_time"] for s in scheduling.get_available_slots(DOCTOR_NADIA_ID, date(2026, 12, 17))}
        for slot in alternatives:
            self.assertIn(slot["full_date_time"], result["message"])
            self.assertIn(slot["full_date_time"], free)  # genuinely free, not invented
        self.assertNotIn("Thursday, 17 December 2026 at 11:00 AM; ", result["message"].split("alternatives")[1])
        self.assertEqual(count("appointments"), 3)

    def test_database_index_blocks_a_second_active_booking_but_allows_after_cancellation(self):
        with self.assertRaises(DatabaseError) as ctx:
            execute(
                "INSERT INTO appointments (patient_id, doctor_id, start_time) VALUES (%s, %s, %s)",
                (USAMA, DOCTOR_NADIA_ID, at(17, 11)),
            )
        self.assertTrue(is_slot_conflict(ctx.exception))
        execute("UPDATE appointments SET status = 'CANCELLED' WHERE id = %s", (BILAL_APPT,))
        execute(  # now allowed: the partial index only covers BOOKED rows
            "INSERT INTO appointments (patient_id, doctor_id, start_time) VALUES (%s, %s, %s)",
            (USAMA, DOCTOR_NADIA_ID, at(17, 11)),
        )

    def test_slot_taken_between_proposal_and_confirmation_fails_safely(self):
        usama = self.assertOk(svc.propose_booking(USAMA, DOCTOR_NADIA_ID, at(18, 10, 30)))
        hira = self.assertOk(svc.propose_booking(HIRA, DOCTOR_NADIA_ID, at(18, 10, 30)))  # both saw it free
        self.assertOk(svc.confirm_proposal(HIRA, hira["proposal_id"]))
        result = self.assertFails(svc.confirm_proposal(USAMA, usama["proposal_id"]), "SLOT_UNAVAILABLE")
        self.assertIn("Available alternatives", result["message"])
        self.assertEqual(count("appointments", "doctor_id = %s AND start_time = %s AND status = 'BOOKED'", (DOCTOR_NADIA_ID, at(18, 10, 30))), 1)
        self.assertEqual(len(svc.get_my_appointments(USAMA)), 1)  # only his original appointment
        self.assertEqual(fetch_one("SELECT status FROM pending_proposals WHERE id = %s", (usama["proposal_id"],))["status"], "EXPIRED")

    def test_simultaneous_confirmations_yield_exactly_one_booking(self):
        for minute_offset, slot in enumerate([(18, 10), (18, 10, 30), (18, 11), (18, 11, 30), (18, 12)]):
            with self.subTest(slot=slot):
                start = at(*slot)
                p_usama = self.assertOk(svc.propose_booking(USAMA, DOCTOR_NADIA_ID, start))
                p_hira = self.assertOk(svc.propose_booking(HIRA, DOCTOR_NADIA_ID, start))
                results: dict[str, dict] = {}
                barrier = threading.Barrier(2)

                def worker(name: str, user: str, proposal_id: str) -> None:
                    barrier.wait()
                    results[name] = svc.confirm_proposal(user, proposal_id)

                threads = [
                    threading.Thread(target=worker, args=("usama", USAMA, p_usama["proposal_id"])),
                    threading.Thread(target=worker, args=("hira", HIRA, p_hira["proposal_id"])),
                ]
                [t.start() for t in threads]
                [t.join(timeout=30) for t in threads]
                self.assertEqual(len(results), 2)
                winners = [n for n, r in results.items() if r["success"]]
                losers = [n for n, r in results.items() if not r["success"]]
                self.assertEqual(len(winners), 1, results)
                self.assertFails(results[losers[0]], "SLOT_UNAVAILABLE")
                self.assertEqual(count("appointments", "doctor_id = %s AND start_time = %s AND status = 'BOOKED'", (DOCTOR_NADIA_ID, start)), 1)

    def test_reschedule_target_taken_after_proposal_leaves_appointment_unchanged(self):
        proposal = self.assertOk(svc.propose_reschedule(BILAL, BILAL_APPT, at(18, 11)))
        self.book(USAMA, DOCTOR_NADIA_ID, at(18, 11))  # someone else takes it first
        self.assertFails(svc.confirm_proposal(BILAL, proposal["proposal_id"]), "SLOT_UNAVAILABLE")
        self.assertEqual(svc.get_my_appointments(BILAL)[0]["start_time"], at(17, 11))
        self.assertEqual(count("change_logs", "action = 'RESCHEDULED'"), 0)


class DatabaseIndexBackstopTests(DBTestCase):
    """
    The Python availability check and the INSERT/UPDATE are not atomic, so a concurrent writer can
    slip in between them. Here the first (in-transaction) Python check is forged to pass, which
    forces the unique index to be the thing that stops the double booking, and proves the
    savepoint handling leaves the transaction usable (proposal EXPIRED, nothing else changed).
    """

    @staticmethod
    def _forge_first_validation():
        real = scheduling.validate_slot
        calls = {"n": 0}

        def wrapper(doctor_id, start, **kwargs):
            calls["n"] += 1
            if calls["n"] == 1:  # the check inside confirm_proposal: pretend the slot is free
                return {"success": True, "message": "forged", "error_code": None,
                        "data": {"doctor": {"id": doctor_id}, "start_time": scheduling.to_clinic_time(start)}}
            return real(doctor_id, start, **kwargs)

        return wrapper

    def test_index_stops_a_booking_that_slipped_past_the_python_check(self):
        usama = self.assertOk(svc.propose_booking(USAMA, DOCTOR_NADIA_ID, at(18, 10)))
        self.book(HIRA, DOCTOR_NADIA_ID, at(18, 10))
        with mock.patch.object(svc, "validate_slot", self._forge_first_validation()):
            result = self.assertFails(svc.confirm_proposal(USAMA, usama["proposal_id"]), "SLOT_UNAVAILABLE")
        self.assertIn("Available alternatives", result["message"])
        self.assertEqual(count("appointments", "doctor_id = %s AND start_time = %s AND status = 'BOOKED'", (DOCTOR_NADIA_ID, at(18, 10))), 1)
        self.assertEqual(svc.get_my_appointments(USAMA)[0]["id"], USAMA_APPT)
        self.assertEqual(count("change_logs", "action = 'BOOKED'"), 1)  # Hira's only
        self.assertEqual(fetch_one("SELECT status FROM pending_proposals WHERE id = %s", (usama["proposal_id"],))["status"], "EXPIRED")

    def test_index_stops_a_reschedule_that_slipped_past_the_python_check(self):
        bilal = self.assertOk(svc.propose_reschedule(BILAL, BILAL_APPT, at(18, 11)))
        self.book(USAMA, DOCTOR_NADIA_ID, at(18, 11))
        with mock.patch.object(svc, "validate_slot", self._forge_first_validation()):
            self.assertFails(svc.confirm_proposal(BILAL, bilal["proposal_id"]), "SLOT_UNAVAILABLE")
        self.assertEqual(svc.get_my_appointments(BILAL)[0]["start_time"], at(17, 11))
        self.assertEqual(count("change_logs", "action = 'RESCHEDULED'"), 0)
        self.assertEqual(fetch_one("SELECT status FROM pending_proposals WHERE id = %s", (bilal["proposal_id"],))["status"], "EXPIRED")


class RescheduleCancelTests(DBTestCase):
    def test_reschedule_updates_the_same_appointment_and_frees_the_old_slot(self):
        proposal = self.assertOk(svc.propose_reschedule(BILAL, BILAL_APPT, at(18, 11)))
        self.assertEqual(proposal["action"], "RESCHEDULE")
        self.assertEqual(proposal["appointment_id"], BILAL_APPT)
        self.assertEqual(proposal["doctor_name"], "Dr. Nadia Rehman")
        self.assertEqual(proposal["old_start"], at(17, 11))
        self.assertEqual(proposal["new_start"], at(18, 11))
        self.assertEqual(proposal["old_full_date_time"], "Thursday, 17 December 2026 at 11:00 AM")
        self.assertEqual(proposal["full_date_time"], "Friday, 18 December 2026 at 11:00 AM")
        # Nothing moved yet:
        self.assertEqual(svc.get_my_appointments(BILAL)[0]["start_time"], at(17, 11))
        self.assertEqual(count("change_logs"), 0)

        data = self.assertOk(svc.confirm_proposal(BILAL, proposal["proposal_id"]))
        self.assertEqual(data["appointment"]["id"], BILAL_APPT)  # same appointment, not a second one
        self.assertEqual(data["appointment"]["full_date_time"], "Friday, 18 December 2026 at 11:00 AM")
        mine = svc.get_my_appointments(BILAL)
        self.assertEqual(len(mine), 1)
        self.assertEqual(mine[0]["start_time"], at(18, 11))
        self.assertEqual(count("appointments"), 3)

        log = fetch_one("SELECT * FROM change_logs WHERE appointment_id = %s", (BILAL_APPT,))
        self.assertEqual((log["action"], log["changed_by"]), ("RESCHEDULED", BILAL))
        self.assertEqual((log["old_start"], log["new_start"]), (at(17, 11), at(18, 11)))

        # The old slot is available again and genuinely bookable by someone else:
        self.assertIn("11:00", times(scheduling.get_available_slots(DOCTOR_NADIA_ID, date(2026, 12, 17))))
        self.assertNotIn("11:00", times(scheduling.get_available_slots(DOCTOR_NADIA_ID, date(2026, 12, 18))))
        taken = self.book(USAMA, DOCTOR_NADIA_ID, at(17, 11))
        self.assertEqual(taken["start_time"], at(17, 11))
        # Rabia's Dr. Amna appointment at the same clock time was never affected:
        self.assertEqual(svc.get_my_appointments(RABIA)[0]["start_time"], at(17, 11))

    def test_reschedule_rejections(self):
        self.assertFails(svc.propose_reschedule(BILAL, BILAL_APPT, at(19, 11)), "CLINIC_CLOSED")      # Saturday
        self.assertFails(svc.propose_reschedule(BILAL, BILAL_APPT, at(18, 14)), "INVALID_TIME")        # after hours
        self.assertFails(svc.propose_reschedule(BILAL, BILAL_APPT, at(14, 10)), "DATE_IN_PAST")
        self.assertFails(svc.propose_reschedule(BILAL, BILAL_APPT, at(17, 11)), "VALIDATION_ERROR")    # same time
        self.assertFails(svc.propose_reschedule(BILAL, BILAL_APPT, "Friday"), "VALIDATION_ERROR")
        self.book(USAMA, DOCTOR_NADIA_ID, at(18, 12))
        taken = self.assertFails(svc.propose_reschedule(BILAL, BILAL_APPT, at(18, 12)), "SLOT_UNAVAILABLE")
        self.assertIn("Available alternatives", taken["message"])
        self.assertNotIn("Thursday, 17 December 2026 at 11:00 AM", taken["message"])  # own slot is not an "alternative"
        self.assertEqual(count("pending_proposals", "action = 'RESCHEDULE'"), 0)

    def test_patients_cannot_touch_each_others_appointments(self):
        self.assertFails(svc.propose_reschedule(USAMA, BILAL_APPT, at(18, 11)), "APPOINTMENT_NOT_FOUND")
        self.assertFails(svc.propose_cancel(USAMA, BILAL_APPT), "APPOINTMENT_NOT_FOUND")
        self.assertFails(svc.propose_cancel(BILAL, "not-a-uuid"), "APPOINTMENT_NOT_FOUND")
        self.assertFails(svc.propose_cancel(BILAL, "e0000000-0000-4000-8000-0000000000ff"), "APPOINTMENT_NOT_FOUND")
        self.assertEqual(count("pending_proposals"), 0)

    def test_cancel_flow(self):
        proposal = self.assertOk(svc.propose_cancel(BILAL, BILAL_APPT))
        self.assertEqual(proposal["action"], "CANCEL")
        self.assertEqual(proposal["appointment_id"], BILAL_APPT)
        self.assertEqual(proposal["full_date_time"], "Thursday, 17 December 2026 at 11:00 AM")
        self.assertIsNone(proposal["new_start"])
        self.assertEqual(len(svc.get_my_appointments(BILAL)), 1)  # still booked before confirmation

        data = self.assertOk(svc.confirm_proposal(BILAL, proposal["proposal_id"]))
        self.assertEqual(data["appointment"]["status"], "CANCELLED")
        self.assertEqual(svc.get_my_appointments(BILAL), [])
        self.assertEqual(count("appointments"), 3)  # kept for history
        log = fetch_one("SELECT * FROM change_logs WHERE appointment_id = %s", (BILAL_APPT,))
        self.assertEqual((log["action"], log["old_start"], log["new_start"]), ("CANCELLED", at(17, 11), None))
        self.assertIn("11:00", times(scheduling.get_available_slots(DOCTOR_NADIA_ID, date(2026, 12, 17))))
        self.assertFails(svc.propose_cancel(BILAL, BILAL_APPT), "APPOINTMENT_NOT_FOUND")  # already cancelled
        self.assertFails(svc.propose_reschedule(BILAL, BILAL_APPT, at(18, 11)), "APPOINTMENT_NOT_FOUND")
        self.book(USAMA, DOCTOR_NADIA_ID, at(17, 11))  # slot can be re-booked


class ProposalLifecycleTests(DBTestCase):
    def test_new_proposal_supersedes_the_previous_pending_one(self):
        first = self.assertOk(svc.propose_booking(HIRA, DOCTOR_NADIA_ID, at(18, 10)))
        second = self.assertOk(svc.propose_booking(HIRA, DOCTOR_NADIA_ID, at(18, 10, 30)))
        self.assertFails(svc.confirm_proposal(HIRA, first["proposal_id"]), "PROPOSAL_EXPIRED")
        self.assertEqual(self.assertOk(svc.get_pending_proposal(HIRA))["proposal_id"], second["proposal_id"])
        self.assertOk(svc.confirm_proposal(HIRA, second["proposal_id"]))
        self.assertEqual(svc.get_pending_proposal(HIRA)["data"], {})
        self.assertEqual(count("appointments", "patient_id = %s", (HIRA,)), 1)

    def test_old_proposals_time_out(self):
        proposal = self.assertOk(svc.propose_booking(HIRA, DOCTOR_NADIA_ID, at(18, 10)))
        execute("UPDATE pending_proposals SET created_at = now() - interval '2 hours' WHERE id = %s", (proposal["proposal_id"],))
        self.assertEqual(svc.get_pending_proposal(HIRA)["data"], {})
        self.assertFails(svc.confirm_proposal(HIRA, proposal["proposal_id"]), "PROPOSAL_EXPIRED")
        self.assertEqual(count("appointments"), 3)

    def test_pending_proposal_survives_a_refresh(self):
        proposal = self.assertOk(svc.propose_reschedule(BILAL, BILAL_APPT, at(18, 11)))
        restored = self.assertOk(svc.get_pending_proposal(BILAL))  # a fresh call, as after a browser refresh
        self.assertEqual(restored["proposal_id"], proposal["proposal_id"])
        self.assertEqual(restored["old_full_date_time"], "Thursday, 17 December 2026 at 11:00 AM")
        self.assertEqual(svc.get_pending_proposal(USAMA)["data"], {})  # other patients see nothing

    def test_reschedule_proposal_goes_stale_if_the_appointment_changed(self):
        proposal = self.assertOk(svc.propose_reschedule(BILAL, BILAL_APPT, at(18, 11)))
        execute("UPDATE appointments SET start_time = %s WHERE id = %s", (at(17, 12), BILAL_APPT))
        self.assertFails(svc.confirm_proposal(BILAL, proposal["proposal_id"]), "PROPOSAL_EXPIRED")
        self.assertEqual(svc.get_my_appointments(BILAL)[0]["start_time"], at(17, 12))


class AuthorizationTests(DBTestCase):
    def test_patient_operations_validate_the_user(self):
        for bad in (RECEPTION, "not-a-uuid", None, "a0000000-0000-4000-8000-0000000000ff"):
            with self.subTest(user=bad):
                self.assertFails(svc.propose_booking(bad, DOCTOR_NADIA_ID, at(18, 10)), "UNAUTHORIZED")
                self.assertFails(svc.propose_reschedule(bad, BILAL_APPT, at(18, 11)), "UNAUTHORIZED")
                self.assertFails(svc.propose_cancel(bad, BILAL_APPT), "UNAUTHORIZED")
                self.assertFails(svc.confirm_proposal(bad, "e0000000-0000-4000-8000-0000000000aa"), "UNAUTHORIZED")
                self.assertFails(svc.reject_proposal(bad, "e0000000-0000-4000-8000-0000000000aa"), "UNAUTHORIZED")
                self.assertFails(svc.get_pending_proposal(bad), "UNAUTHORIZED")
        self.assertEqual(count("pending_proposals"), 0)

    def test_proposals_belong_to_their_patient(self):
        proposal = self.assertOk(svc.propose_booking(HIRA, DOCTOR_NADIA_ID, at(18, 10)))
        self.assertFails(svc.confirm_proposal(USAMA, proposal["proposal_id"]), "PROPOSAL_NOT_FOUND")
        self.assertFails(svc.reject_proposal(USAMA, proposal["proposal_id"]), "PROPOSAL_NOT_FOUND")
        self.assertFails(svc.confirm_proposal(HIRA, "garbage"), "PROPOSAL_NOT_FOUND")
        self.assertEqual(count("appointments"), 3)
        self.assertEqual(fetch_one("SELECT status FROM pending_proposals WHERE id = %s", (proposal["proposal_id"],))["status"], "PENDING")

    def test_get_my_appointments_returns_only_own(self):
        self.assertEqual([a["id"] for a in svc.get_my_appointments(BILAL)], [BILAL_APPT])
        self.assertEqual([a["id"] for a in svc.get_my_appointments(USAMA)], [USAMA_APPT])
        self.assertEqual([a["id"] for a in svc.get_my_appointments(RABIA)], [RABIA_APPT])
        self.assertEqual(svc.get_my_appointments(HIRA), [])  # Hira starts with none
        self.assertEqual(svc.get_my_appointments(RECEPTION), [])
        self.assertEqual(svc.get_my_appointments("not-a-uuid"), [])
        self.assertEqual(svc.get_my_appointments(None), [])

    def test_only_reception_can_see_all_appointments_and_history(self):
        everything = svc.get_all_appointments(user_id=RECEPTION)
        self.assertEqual(len(everything), 3)
        # Ordered by time, then doctor name (Bilal and Rabia share 17 Dec 11:00; Dr. Amna sorts before Dr. Nadia):
        self.assertEqual([a["patient_name"] for a in everything], ["Usama Tariq", "Rabia Anwar", "Bilal Hassan"])
        for caller in (BILAL, HIRA, "not-a-uuid", None):
            with self.subTest(caller=caller):
                with self.assertRaises(PermissionError):
                    svc.get_all_appointments(user_id=caller)
                with self.assertRaises(PermissionError):
                    svc.get_change_history(user_id=caller)
        with self.assertRaises(PermissionError):  # contract-shaped call without a user fails closed
            svc.get_all_appointments()
        with self.assertRaises(PermissionError):
            svc.get_change_history()

    def test_reception_filters_and_status_visibility(self):
        by_doctor = svc.get_all_appointments(DOCTOR_NADIA_ID, user_id=RECEPTION)
        self.assertEqual([a["id"] for a in by_doctor], [BILAL_APPT])
        by_date = svc.get_all_appointments(requested_date=date(2026, 12, 17), user_id=RECEPTION)
        self.assertEqual({a["id"] for a in by_date}, {BILAL_APPT, RABIA_APPT})
        both = svc.get_all_appointments(DOCTOR_AMNA_ID, date(2026, 12, 17), user_id=RECEPTION)
        self.assertEqual([a["id"] for a in both], [RABIA_APPT])
        self.assertEqual(svc.get_all_appointments(requested_date=date(2026, 12, 18), user_id=RECEPTION), [])
        self.assertEqual(svc.get_all_appointments("not-a-uuid", user_id=RECEPTION), [])
        proposal = self.assertOk(svc.propose_cancel(BILAL, BILAL_APPT))
        self.assertOk(svc.confirm_proposal(BILAL, proposal["proposal_id"]))
        statuses = {a["id"]: a["status"] for a in svc.get_all_appointments(user_id=RECEPTION)}
        self.assertEqual(statuses[BILAL_APPT], "CANCELLED")

    def test_reception_sees_updates_and_history_after_reschedule(self):
        proposal = self.assertOk(svc.propose_reschedule(BILAL, BILAL_APPT, at(18, 11)))
        self.assertOk(svc.confirm_proposal(BILAL, proposal["proposal_id"]))
        bilal = next(a for a in svc.get_all_appointments(user_id=RECEPTION) if a["id"] == BILAL_APPT)
        self.assertEqual(bilal["full_date_time"], "Friday, 18 December 2026 at 11:00 AM")
        self.assertEqual(svc.get_all_appointments(DOCTOR_NADIA_ID, date(2026, 12, 17), user_id=RECEPTION), [])  # old slot empty
        history = svc.get_change_history(user_id=RECEPTION)
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["action"], "RESCHEDULED")
        self.assertEqual(history[0]["patient_name"], "Bilal Hassan")
        self.assertEqual(history[0]["doctor_name"], "Dr. Nadia Rehman")
        self.assertEqual(history[0]["old_full_date_time"], "Thursday, 17 December 2026 at 11:00 AM")
        self.assertEqual(history[0]["new_full_date_time"], "Friday, 18 December 2026 at 11:00 AM")
        self.assertEqual(history[0]["changed_by_name"], "Bilal Hassan")

    def test_change_history_is_newest_first(self):
        self.book(HIRA, DOCTOR_NADIA_ID, at(18, 10))
        proposal = self.assertOk(svc.propose_cancel(BILAL, BILAL_APPT))
        self.assertOk(svc.confirm_proposal(BILAL, proposal["proposal_id"]))
        self.assertEqual([h["action"] for h in svc.get_change_history(user_id=RECEPTION)], ["CANCELLED", "BOOKED"])


# --- Reset demo data -------------------------------------------------------------------------
class ResetDemoDataTests(DBTestCase):
    def test_patients_cannot_reset_and_nothing_is_deleted(self):
        self.book(HIRA, DOCTOR_NADIA_ID, at(18, 10))
        for caller in (HIRA, BILAL, "not-a-uuid", None):
            with self.subTest(caller=caller):
                self.assertFails(svc.reset_demo_data(caller), "UNAUTHORIZED")
        self.assertEqual(count("appointments"), 4)
        self.assertEqual(count("change_logs"), 1)

    def test_reception_reset_restores_exactly_the_three_seed_appointments(self):
        self.book(HIRA, DOCTOR_NADIA_ID, at(18, 10))
        proposal = self.assertOk(svc.propose_reschedule(BILAL, BILAL_APPT, at(18, 11)))
        self.assertOk(svc.confirm_proposal(BILAL, proposal["proposal_id"]))
        self.assertOk(svc.propose_cancel(USAMA, USAMA_APPT))  # leaves a pending proposal
        execute("INSERT INTO chat_messages (patient_id, role, message) VALUES (%s, 'USER', 'hello')", (HIRA,))
        counts_before = {t: count(t) for t in ("users", "doctors", "doctor_schedules")}

        data = self.assertOk(svc.reset_demo_data(RECEPTION))
        self.assertEqual(data["appointments_restored"], 3)
        rows = svc.get_all_appointments(user_id=RECEPTION)
        self.assertEqual(len(rows), 3)
        expected = {
            BILAL_APPT: (BILAL, DOCTOR_NADIA_ID, at(17, 11)),
            USAMA_APPT: (USAMA, DOCTOR_KASHIF_ID, at(16, 16)),
            RABIA_APPT: (RABIA, DOCTOR_AMNA_ID, at(17, 11)),
        }
        for row in rows:
            self.assertEqual((row["patient_id"], row["doctor_id"], row["start_time"]), expected[row["id"]])
            self.assertEqual(row["status"], "BOOKED")
        self.assertEqual(svc.get_my_appointments(HIRA), [])
        for table in ("change_logs", "pending_proposals", "chat_messages"):
            self.assertEqual(count(table), 0, table)
        self.assertEqual({t: count(t) for t in ("users", "doctors", "doctor_schedules")}, counts_before)
        self.assertEqual(counts_before, {"users": 5, "doctors": 3, "doctor_schedules": 10})
        self.assertEqual(svc.get_pending_proposal(USAMA)["data"], {})

    def test_reset_twice_leaves_no_duplicates(self):
        self.assertOk(svc.reset_demo_data(RECEPTION))
        self.assertOk(svc.reset_demo_data(RECEPTION))
        self.assertEqual(count("appointments"), 3)


# --- Failure behaviour --------------------------------------------------------------------------
class DatabaseFailureTests(DBTestCase):
    def test_database_outage_gives_safe_errors_not_stack_traces(self):
        good = os.environ["DATABASE_URL"]
        os.environ["DATABASE_URL"] = "postgresql://nobody:secret-pw@127.0.0.1:1/none"  # connection refused
        try:
            for result in (
                svc.propose_booking(HIRA, DOCTOR_NADIA_ID, at(18, 10)),
                svc.confirm_proposal(HIRA, "e0000000-0000-4000-8000-0000000000aa"),
                svc.reset_demo_data(RECEPTION),
            ):
                self.assertFails(result, "DATABASE_ERROR")
                for secret in ("secret-pw", "127.0.0.1", "nobody", "Traceback", "SELECT"):
                    self.assertNotIn(secret, result["message"])
            with self.assertRaises(DatabaseError):
                scheduling.get_available_slots(DOCTOR_NADIA_ID, date(2026, 12, 17))
        finally:
            os.environ["DATABASE_URL"] = good
        self.assertEqual(count("appointments"), 3)  # database untouched and reachable again


if __name__ == "__main__":
    unittest.main(verbosity=2)
