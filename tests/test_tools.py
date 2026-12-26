"""Unit tests for SQLite business tools, conflict detection, and idempotency."""

from __future__ import annotations

import os
import tempfile
import unittest
from datetime import date, timedelta

from app.db import db_session, init_db, save_settings
from app.models import APIError
from app.tools import (
    add_to_waitlist,
    book_appointment,
    cancel_appointment,
    cancel_waitlist_entry,
    check_availability,
    escalate_to_human,
    get_caller_context,
    list_waitlist,
    lookup_appointments,
    lookup_ticket,
    promote_waitlist_entry,
    reschedule_appointment,
    resolve_combo_service,
)


class TestBusinessTools(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.tmp.close()
        self.db_path = self.tmp.name
        init_db(self.db_path, seed=True)
        self.tomorrow = (date.today() + timedelta(days=1)).isoformat()

    def tearDown(self) -> None:
        if os.path.exists(self.db_path):
            os.remove(self.db_path)

    def test_availability_conflict_and_cancel_frees_slot(self) -> None:
        slot = f"{self.tomorrow}T15:00"
        with db_session(self.db_path) as conn:
            before = check_availability(conn, self.tomorrow, "剪发造型")
            slot_entry = next(s for s in before["slots"] if s["start_at"] == slot)
            self.assertTrue(slot_entry["available"])

            appt = book_appointment(conn, "测试用户", "13800138000", "剪发造型", slot)
            self.assertEqual(appt["status"], "booked")

            # Availability now marks 15:00 unavailable
            during = check_availability(conn, self.tomorrow, "剪发造型")
            slot_entry_busy = next(s for s in during["slots"] if s["start_at"] == slot)
            self.assertFalse(slot_entry_busy["available"])

            # Overlapping booking raises 409 SLOT_CONFLICT
            with self.assertRaises(APIError) as ctx:
                book_appointment(conn, "另一位", "13900139000", "剪发造型", slot)
            self.assertEqual(ctx.exception.code, "SLOT_CONFLICT")
            self.assertEqual(ctx.exception.status_code, 409)

            # Cancel releases the slot
            cancelled = cancel_appointment(conn, appointment_id=appt["id"])
            self.assertEqual(cancelled["status"], "cancelled")

            after = check_availability(conn, self.tomorrow, "剪发造型")
            slot_entry_free = next(s for s in after["slots"] if s["start_at"] == slot)
            self.assertTrue(slot_entry_free["available"])

    def test_idempotency_key_prevents_duplicate_booking(self) -> None:
        slot = f"{self.tomorrow}T16:00"
        with db_session(self.db_path) as conn:
            a1 = book_appointment(
                conn,
                "幂等客户",
                "13700137000",
                "剪发造型",
                slot,
                idempotency_key="idem-book-001",
            )
            a2 = book_appointment(
                conn,
                "幂等客户",
                "13700137000",
                "剪发造型",
                slot,
                idempotency_key="idem-book-001",
            )
            self.assertEqual(a1["id"], a2["id"])
            self.assertTrue(a2.get("idempotent_replay"))

            count = conn.execute(
                "SELECT COUNT(*) FROM appointments WHERE start_at = ? AND status = 'booked'",
                (slot,),
            ).fetchone()[0]
            self.assertEqual(count, 1)

    def test_reschedule_and_outside_hours_guard(self) -> None:
        with db_session(self.db_path) as conn:
            with self.assertRaises(APIError) as ctx_hours:
                book_appointment(conn, "夜猫子", "13600136000", "剪发造型", f"{self.tomorrow}T22:00")
            self.assertEqual(ctx_hours.exception.code, "OUTSIDE_BUSINESS_HOURS")

            a1 = book_appointment(conn, "客户甲", "13600136001", "剪发造型", f"{self.tomorrow}T14:00")
            book_appointment(conn, "客户乙", "13600136002", "剪发造型", f"{self.tomorrow}T15:00")

            # Cannot reschedule onto occupied slot
            with self.assertRaises(APIError) as ctx_conflict:
                reschedule_appointment(conn, appointment_id=a1["id"], new_start_at=f"{self.tomorrow}T15:00")
            self.assertEqual(ctx_conflict.exception.code, "SLOT_CONFLICT")

            # Can reschedule onto free slot
            moved = reschedule_appointment(conn, appointment_id=a1["id"], new_start_at=f"{self.tomorrow}T17:00")
            self.assertEqual(moved["status"], "rescheduled")
            self.assertEqual(moved["start_at"], f"{self.tomorrow}T17:00")

    def test_lookup_and_escalate_ticket(self) -> None:
        with db_session(self.db_path) as conn:
            tk = lookup_ticket(conn, ticket_id="tk-1001")
            self.assertEqual(tk["id"], "TK-1001")

            esc = escalate_to_human(conn, caller_name="赵敏", phone="13500135678", reason="需要发票协助")
            self.assertEqual(esc["status"], "escalated")
            fetched = lookup_ticket(conn, ticket_id=esc["ticket_id"])
            self.assertEqual(fetched["phone_masked"], "***5678")
            self.assertEqual(fetched["note"], "需要发票协助")

    def test_past_date_and_lead_time_enforced_on_book_and_reschedule(self) -> None:
        yesterday = (date.today() - timedelta(days=1)).isoformat()
        with db_session(self.db_path) as conn:
            with self.assertRaises(APIError) as ctx:
                book_appointment(conn, "过去客户", "13500135000", "剪发造型", f"{yesterday}T14:00")
            self.assertEqual(ctx.exception.code, "OUTSIDE_LEAD_TIME")

            appt = book_appointment(conn, "改期客户", "13500135001", "剪发造型", f"{self.tomorrow}T12:00")
            with self.assertRaises(APIError) as ctx2:
                reschedule_appointment(conn, appointment_id=appt["id"], new_start_at=f"{yesterday}T15:00")
            self.assertEqual(ctx2.exception.code, "OUTSIDE_LEAD_TIME")

    def test_phone_normalization_disambiguation_and_next_available(self) -> None:
        day_after = (date.today() + timedelta(days=2)).isoformat()
        with db_session(self.db_path) as conn:
            # Normalized phone matches seeded APT-DEMO02 (13800004321) with +86 and dashes
            a1 = book_appointment(conn, "周明远", "13800004321", "剪发造型", f"{day_after}T14:00")
            with self.assertRaises(APIError) as ctx_amb:
                cancel_appointment(
                    conn,
                    phone="+86-138-0000-4321",
                    disambiguate=True,
                )
            self.assertEqual(ctx_amb.exception.code, "AMBIGUOUS_APPOINTMENT")
            self.assertEqual(ctx_amb.exception.status_code, 409)

            # Narrowing by service_hint resolves ambiguity and cancels only the matching appointment
            cancelled = cancel_appointment(
                conn,
                phone="+86-138-0000-4321",
                service_hint="剪发造型",
                disambiguate=True,
            )
            self.assertEqual(cancelled["id"], a1["id"])
            self.assertEqual(cancelled["status"], "cancelled")

            # Closed weekday returns next_available open day
            tomorrow_date = date.today() + timedelta(days=1)
            open_days = [d for d in range(1, 8) if d != tomorrow_date.isoweekday()]
            save_settings(conn, {"work_days": open_days})
            avail = check_availability(conn, self.tomorrow, "剪发造型")
            self.assertTrue(avail["closed"])
            self.assertIn("next_available", avail)
            self.assertTrue(len(avail["next_available"]["open_slots"]) > 0)

    def test_lookup_appointments_and_caller_context(self) -> None:
        with db_session(self.db_path) as conn:
            # Normalized phone matches seeded APT-DEMO02 (周明远, 13800004321)
            found = lookup_appointments(conn, phone="+86-138-0000-4321")
            self.assertEqual(len(found), 1)
            self.assertEqual(found[0]["id"], "APT-DEMO02")

            # Caller context masks phone and includes active appointments & open tickets
            escalate_to_human(conn, caller_name="周明远", phone="13800004321", reason="测试工单上下文")
            ctx = get_caller_context(conn, customer_name="周明远", phone="+86-138-0000-4321")
            self.assertTrue(ctx["is_repeat_caller"])
            self.assertEqual(len(ctx["appointments"]), 1)
            self.assertEqual(ctx["appointments"][0]["phone_masked"], "***4321")
            self.assertNotIn("phone", ctx["appointments"][0])
            self.assertEqual(len(ctx["tickets"]), 1)

    def test_waitlist_cascade_promote_and_combo_duration(self) -> None:
        day_after = (date.today() + timedelta(days=2)).isoformat()
        with db_session(self.db_path) as conn:
            # Idempotent waitlist creation masks phone
            wl1 = add_to_waitlist(
                conn,
                customer_name="陈思远",
                phone="13600008899",
                service="剪发造型",
                desired_date=self.tomorrow,
                preferred_time="15:00",
                idempotency_key="wl-idem-01",
            )
            wl2 = add_to_waitlist(
                conn,
                customer_name="陈思远",
                phone="13600008899",
                service="剪发造型",
                desired_date=self.tomorrow,
                preferred_time="15:00",
                idempotency_key="wl-idem-01",
            )
            self.assertEqual(wl1["id"], wl2["id"])
            self.assertTrue(wl2.get("idempotent_replay"))
            self.assertEqual(wl1["phone_masked"], "***8899")
            self.assertNotIn("phone", wl1)

            # Unrelated waitlist entry on another date stays waiting
            wl_other = add_to_waitlist(
                conn,
                customer_name="他日客",
                phone="13600007766",
                service="剪发造型",
                desired_date=day_after,
                preferred_time="15:00",
            )

            # Book 15:00 then cancel -> automatically notifies wl1, leaves wl_other waiting
            appt = book_appointment(conn, "原约客", "13500001122", "剪发造型", f"{self.tomorrow}T15:00")
            cancelled = cancel_appointment(conn, appointment_id=appt["id"])
            matched_ids = [m["id"] for m in cancelled.get("waitlist_matches", [])]
            self.assertIn(wl1["id"], matched_ids)
            self.assertNotIn(wl_other["id"], matched_ids)
            for m in cancelled.get("waitlist_matches", []):
                self.assertNotIn("phone", m)

            refreshed_other = next(w for w in list_waitlist(conn) if w["id"] == wl_other["id"])
            self.assertEqual(refreshed_other["status"], "waiting")

            # Seeded WL-DEMO01 is notified when APT-DEMO02 is rescheduled away from tomorrow 10:30
            moved = reschedule_appointment(
                conn,
                appointment_id="APT-DEMO02",
                new_start_at=f"{day_after}T11:00",
            )
            self.assertTrue(any(m["id"] == "WL-DEMO01" for m in moved.get("waitlist_matches", [])))

            # Promote wl1 into real appointment; conflict blocks duplicate slot promotion
            promoted = promote_waitlist_entry(conn, wl1["id"])
            self.assertEqual(promoted["waitlist"]["status"], "booked")
            self.assertEqual(promoted["appointment"]["start_at"], f"{self.tomorrow}T15:00")

            # Cancel wl_other works
            cw = cancel_waitlist_entry(conn, wl_other["id"])
            self.assertEqual(cw["status"], "cancelled")

            # Combo dual-service duration chaining enforces full 75-min overlap window
            combo_name, combo_dur = resolve_combo_service(
                {
                    "services": [
                        {"name": "剪发造型", "aliases": ["剪发"], "duration_min": 30},
                        {"name": "深度洗护", "aliases": ["洗护"], "duration_min": 45},
                    ]
                },
                ["剪发", "深度洗护"],
            )
            self.assertEqual(combo_name, "剪发造型 + 深度洗护")
            self.assertEqual(combo_dur, 75)
            combo_appt = book_appointment(
                conn,
                "连做客",
                "13400009900",
                combo_name,
                f"{day_after}T14:00",
                duration_min=combo_dur,
            )
            self.assertEqual(combo_appt["duration_min"], 75)
            with self.assertRaises(APIError) as ctx_overlap:
                book_appointment(conn, "撞车客", "13400009911", "剪发造型", f"{day_after}T15:00")
            self.assertEqual(ctx_overlap.exception.code, "SLOT_CONFLICT")


if __name__ == "__main__":
    unittest.main()
