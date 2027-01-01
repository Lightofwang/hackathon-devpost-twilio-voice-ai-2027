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
    confirm_appointment,
    create_blackout,
    delete_blackout,
    escalate_to_human,
    find_impacted_appointments,
    get_caller_context,
    get_confirmation_summary,
    list_blackouts,
    list_unconfirmed_for_reminder,
    list_waitlist,
    lookup_appointments,
    lookup_ticket,
    mark_appointment_reminded,
    mark_appointment_reschedule_requested,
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

    def test_blackout_windows_service_scope_impacted_and_waitlist_guard(self) -> None:
        day_after = (date.today() + timedelta(days=2)).isoformat()
        yesterday = (date.today() - timedelta(days=1)).isoformat()
        with db_session(self.db_path) as conn:
            # Past date and reversed time bounds rejected cleanly
            with self.assertRaises(APIError) as ctx_past:
                create_blackout(conn, yesterday, "12:00", "13:00", "历史封锁")
            self.assertEqual(ctx_past.exception.code, "OUTSIDE_LEAD_TIME")

            with self.assertRaises(APIError) as ctx_range:
                create_blackout(conn, day_after, "15:00", "14:00", "时间倒置")
            self.assertEqual(ctx_range.exception.code, "INVALID_BLACKOUT_WINDOW")

            # Seeded future blackout BLK-DEMO01 exists
            seeded = list_blackouts(conn)
            self.assertTrue(any(b["id"] == "BLK-DEMO01" for b in seeded))

            # Service-scoped blackout for 设备检修 14:00-16:00 on day_after
            repair_appt = book_appointment(conn, "设备客户", "13900008811", "设备检修", f"{day_after}T14:00")
            haircut_appt = book_appointment(conn, "剪发客户", "13900008822", "剪发造型", f"{day_after}T15:30")
            # Waitlist matching the soon-to-be blacked-out slot must NOT be falsely notified on cancel
            wl = add_to_waitlist(
                conn, "候补甲", "13900008833", "设备检修", day_after, preferred_time="14:00"
            )

            blk = create_blackout(
                conn,
                day_after,
                "13:00",
                "16:00",
                "技师外出校准仪器",
                service_scope="检修",
                idempotency_key="blk-idem-01",
            )
            self.assertEqual(blk["service_scope"], "设备检修")
            self.assertEqual(blk["impacted_count"], 1)
            self.assertEqual(blk["impacted_appointments"][0]["id"], repair_appt["id"])
            self.assertEqual(blk["impacted_appointments"][0]["phone_masked"], "***8811")
            self.assertNotIn("phone", blk["impacted_appointments"][0])
            self.assertNotIn(haircut_appt["id"], [a["id"] for a in blk["impacted_appointments"]])

            # Idempotent replay returns identical blackout without duplicating
            blk_replay = create_blackout(
                conn,
                day_after,
                "13:00",
                "16:00",
                "技师外出校准仪器",
                service_scope="检修",
                idempotency_key="blk-idem-01",
            )
            self.assertEqual(blk_replay["id"], blk["id"])
            self.assertTrue(blk_replay.get("idempotent_replay"))

            # Availability blocks 设备检修 & combo containing 设备检修, keeps 剪发造型 open
            avail_repair = check_availability(conn, day_after, "设备检修")
            s1300_repair = next(s for s in avail_repair["slots"] if s["start_at"] == f"{day_after}T13:00")
            self.assertFalse(s1300_repair["available"])
            self.assertEqual(s1300_repair["reason"], "blackout")
            self.assertEqual(s1300_repair["blackout_reason"], "技师外出校准仪器")

            avail_hair = check_availability(conn, day_after, "剪发造型")
            s1300_hair = next(s for s in avail_hair["slots"] if s["start_at"] == f"{day_after}T13:00")
            self.assertTrue(s1300_hair["available"])

            with self.assertRaises(APIError) as ctx_combo:
                book_appointment(
                    conn, "连做撞封锁", "13900008844", "剪发造型 + 设备检修", f"{day_after}T12:30", duration_min=90
                )
            self.assertEqual(ctx_combo.exception.code, "SLOT_BLACKED_OUT")
            self.assertEqual(ctx_combo.exception.status_code, 409)

            # Cancelling repair_appt inside blackout must NOT falsely notify wl
            cancelled = cancel_appointment(conn, appointment_id=repair_appt["id"])
            self.assertEqual(cancelled.get("waitlist_matches", []), [])
            wl_after = next(w for w in list_waitlist(conn) if w["id"] == wl["id"])
            self.assertEqual(wl_after["status"], "waiting")

            # Promoting wl into blacked-out slot raises 409 SLOT_BLACKED_OUT
            with self.assertRaises(APIError) as ctx_promo:
                promote_waitlist_entry(conn, wl["id"])
            self.assertEqual(ctx_promo.exception.code, "SLOT_BLACKED_OUT")

            # Delete blackout frees slot again
            deleted = delete_blackout(conn, blk["id"])
            self.assertTrue(deleted["deleted"])
            avail_after = check_availability(conn, day_after, "设备检修")
            self.assertTrue(
                next(s for s in avail_after["slots"] if s["start_at"] == f"{day_after}T13:00")["available"]
            )
            self.assertEqual(find_impacted_appointments(conn, day_after, "13:00", "16:00", "设备检修"), [])

    def test_confirmation_lifecycle_reschedule_reset_and_batch_remind_planner(self) -> None:
        tomorrow = (date.today() + timedelta(days=1)).isoformat()
        day_after = (date.today() + timedelta(days=2)).isoformat()
        with db_session(self.db_path) as conn:
            # 1. Confirm seeded APT-DEMO02 idempotently
            c1 = confirm_appointment(conn, appointment_id="APT-DEMO02", idempotency_key="cfm-01")
            self.assertEqual(c1["confirmation_status"], "confirmed")
            self.assertTrue(c1["confirmed_at"])
            c2 = confirm_appointment(conn, appointment_id="APT-DEMO02", idempotency_key="cfm-01")
            self.assertTrue(c2.get("idempotent_replay"))
            self.assertEqual(c2["confirmed_at"], c1["confirmed_at"])

            # Marking reminded MUST NOT downgrade an already-confirmed booking
            rem_keep = mark_appointment_reminded(conn, "APT-DEMO02")
            self.assertEqual(rem_keep["confirmation_status"], "confirmed")

            # 2. Rescheduling a confirmed appointment resets confirmation_status back to unconfirmed
            moved = reschedule_appointment(
                conn, new_start_at=f"{day_after}T11:00", appointment_id="APT-DEMO02"
            )
            self.assertEqual(moved["confirmation_status"], "unconfirmed")
            self.assertEqual(moved["confirmed_at"], "")
            self.assertEqual(moved["reminded_at"], "")

            # Confirm again, then flag reschedule_requested, then cancel clears confirmed_at
            confirm_appointment(conn, appointment_id="APT-DEMO02")
            flagged = mark_appointment_reschedule_requested(conn, "APT-DEMO02")
            self.assertEqual(flagged["confirmation_status"], "reschedule_requested")
            confirm_appointment(conn, appointment_id="APT-DEMO02")
            cancelled = cancel_appointment(conn, appointment_id="APT-DEMO02")
            self.assertEqual(cancelled["status"], "cancelled")
            self.assertEqual(cancelled["confirmation_status"], "unconfirmed")
            self.assertEqual(cancelled["confirmed_at"], "")

            with self.assertRaises(APIError) as ctx_can:
                confirm_appointment(conn, appointment_id="APT-DEMO02")
            self.assertEqual(ctx_can.exception.code, "APPOINTMENT_CANCELLED")

            # 3. Planner separates eligible, confirmed, already_reminded, missing_phone, and blackout_impacted
            a_ok = book_appointment(conn, "待提醒甲", "13900001111", "剪发造型", f"{tomorrow}T09:30")
            a_cfm = book_appointment(conn, "已确认乙", "13900002222", "剪发造型", f"{tomorrow}T11:00")
            a_rem = book_appointment(conn, "已提醒丙", "13900003333", "剪发造型", f"{tomorrow}T13:00")
            book_appointment(conn, "无号丁", "", "剪发造型", f"{tomorrow}T14:00")
            book_appointment(conn, "停接戊", "13900005555", "剪发造型", f"{tomorrow}T15:30")
            confirm_appointment(conn, appointment_id=a_cfm["id"])
            mark_appointment_reminded(conn, a_rem["id"])
            create_blackout(conn, tomorrow, "15:00", "16:30", "设备巡检")

            plan = list_unconfirmed_for_reminder(conn, tomorrow, include_reminded=False)
            self.assertEqual([x["id"] for x in plan["eligible"]], [a_ok["id"]])
            self.assertEqual(plan["skipped_confirmed"], 1)
            self.assertEqual(plan["skipped_already_reminded"], 1)
            self.assertEqual(plan["skipped_no_phone"], 1)
            self.assertEqual(plan["skipped_blackout"], 1)
            self.assertEqual(plan["blackout_items"][0]["phone_masked"], "***5555")
            self.assertNotIn("13900005555", str(plan["blackout_items"]))

            plan_inc = list_unconfirmed_for_reminder(conn, tomorrow, include_reminded=True)
            self.assertEqual(sorted(x["id"] for x in plan_inc["eligible"]), sorted([a_ok["id"], a_rem["id"]]))

            summary = get_confirmation_summary(conn, tomorrow)
            self.assertEqual(summary["total_active"], 5)
            self.assertEqual(summary["confirmed"], 1)
            self.assertEqual(summary["reminded"], 1)
            self.assertEqual(summary["unconfirmed"], 3)
            self.assertEqual(summary["blackout_impacted"], 1)
            self.assertEqual(summary["missing_phone"], 1)

        # 4. Legacy DB schema migration check (pre-confirmation columns absent)
        with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tmp:
            legacy_path = tmp.name
        try:
            with db_session(legacy_path) as conn:
                conn.execute(
                    """
                    CREATE TABLE appointments (
                        id TEXT PRIMARY KEY,
                        customer_name TEXT NOT NULL,
                        phone TEXT NOT NULL DEFAULT '',
                        service TEXT NOT NULL,
                        start_at TEXT NOT NULL,
                        duration_min INTEGER NOT NULL DEFAULT 30,
                        status TEXT NOT NULL DEFAULT 'booked',
                        notes TEXT NOT NULL DEFAULT '',
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    )
                    """
                )
                conn.execute(
                    "INSERT INTO appointments VALUES ('APT-LEG01','老客户','13800009999','剪发造型',?,30,'booked','','','')",
                    (f"{day_after}T10:00",),
                )
            init_db(legacy_path, seed=False)
            with db_session(legacy_path) as conn:
                row = conn.execute("SELECT * FROM appointments WHERE id = 'APT-LEG01'").fetchone()
                self.assertEqual(row["confirmation_status"], "unconfirmed")
                self.assertEqual(row["confirmed_at"], "")
        finally:
            if os.path.exists(legacy_path):
                os.remove(legacy_path)


if __name__ == "__main__":
    unittest.main()
