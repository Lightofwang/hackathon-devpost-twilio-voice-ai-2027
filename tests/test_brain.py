"""Unit tests for the CallDesk rule+FSM dialogue brain."""

from __future__ import annotations

import os
import tempfile
import unittest
from datetime import date, timedelta
from unittest.mock import patch

from app.brain import DialogueBrain, detect_intent, extract_date, extract_time
from app.tools import create_blackout
from app.twilio_relay import sanitize_phone_fields
from app.config import AppConfig
from app.db import db_session, init_db
from app.twilio_relay import ensure_call_record


def _make_config(db_path: str, llm_provider: str = "", llm_api_key: str = "") -> AppConfig:
    return AppConfig(
        db_path=db_path,
        twilio_account_sid="",
        twilio_auth_token="",
        twilio_phone_number="",
        llm_provider=llm_provider,
        llm_api_key=llm_api_key,
        llm_model="",
        public_base_url="",
    )


class TestDialogueBrain(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.tmp.close()
        self.db_path = self.tmp.name
        init_db(self.db_path, seed=True)
        self.cfg = _make_config(self.db_path)
        self.brain = DialogueBrain(self.cfg)

    def tearDown(self) -> None:
        if os.path.exists(self.db_path):
            os.remove(self.db_path)

    def test_intent_detection_all_six_plus_fallback(self) -> None:
        self.assertEqual(detect_intent("我想预约明天下午三点剪头发"), "book")
        self.assertEqual(detect_intent("约明天上午十点半洗头"), "book")
        self.assertEqual(detect_intent("帮我改到后天上午十点"), "reschedule")
        self.assertEqual(detect_intent("我要取消预约"), "cancel")
        self.assertEqual(detect_intent("查一下工单 TK-1001 的进度"), "lookup_ticket")
        self.assertEqual(detect_intent("你们几点开门？有哪些服务？"), "business_hours")
        self.assertEqual(detect_intent("我要转人工客服"), "escalate")
        self.assertEqual(detect_intent("查一下我的预约"), "lookup_appointment")
        self.assertEqual(detect_intent("我约的是几点来着"), "lookup_appointment")
        self.assertEqual(detect_intent("剪头发多少钱？要多久？"), "business_hours")
        self.assertEqual(detect_intent("今天天气真不错呀"), "fallback")

    def test_date_and_time_extraction(self) -> None:
        base = date(2026, 12, 2)
        self.assertEqual(extract_date("明天下午三点", today=base), "2026-12-03")
        self.assertEqual(extract_date("后天", today=base), "2026-12-04")
        self.assertEqual(extract_date("2027-01-15", today=base), "2027-01-15")
        self.assertEqual(extract_date("我想预约2027-01-15 14:00 剪头发", today=base), "2027-01-15")
        t1, p1 = extract_time("明天下午三点半")
        self.assertEqual(t1, "15:30")
        self.assertEqual(p1, "afternoon")
        t2, p2 = extract_time("上午十点")
        self.assertEqual(t2, "10:00")
        self.assertEqual(p2, "morning")
        t3, _ = extract_time("下午三点一刻")
        self.assertEqual(t3, "15:15")
        t4, _ = extract_time("half past 3")
        self.assertEqual(t4, "15:30")

        # Negated weekday + workday resolution (2026-12-02 is Wednesday; excluding Thu picks Fri 2026-12-04)
        self.assertEqual(
            extract_date("除了周四以外的工作日早上十点", today=base, work_days=[1, 2, 3, 4, 5]),
            "2026-12-04",
        )
        # Excluding Wednesday from Tue 2026-12-01 picks Thu 2026-12-03
        self.assertEqual(
            extract_date("除了周三以外的工作日", today=date(2026, 12, 1), work_days=[1, 2, 3, 4, 5]),
            "2026-12-03",
        )

    def test_multi_turn_book_reschedule_cancel(self) -> None:
        tomorrow = (date.today() + timedelta(days=1)).isoformat()
        day_after = (date.today() + timedelta(days=2)).isoformat()
        call_id = "CALL-TEST01"

        with db_session(self.db_path) as conn:
            ensure_call_record(conn, call_id, "张三", "***8888", "inbound", "local")

            # Turn 1: partial booking (missing time & service)
            r1 = self.brain.process_turn(conn, call_id, "我想预约明天", state={}, caller_name="张三", turn_index=1)
            self.assertEqual(r1["intent"], "book")
            self.assertFalse(r1["state"]["completed"])
            self.assertEqual(r1["state"]["slots"]["date"], tomorrow)
            self.assertEqual(r1["tool_calls"][0]["tool"], "check_availability")

            # Turn 2: provide time and service
            r2 = self.brain.process_turn(
                conn, call_id, "下午两点剪头发", state=r1["state"], caller_name="张三", turn_index=2
            )
            self.assertEqual(r2["intent"], "book")
            self.assertTrue(r2["state"]["completed"])
            appt_id = r2["state"]["slots"]["appointment_id"]
            self.assertTrue(appt_id.startswith("APT-"))
            self.assertIn(f"{tomorrow}T14:00", r2["reply"])

            # Turn 3: reschedule to day after tomorrow 16:00
            r3 = self.brain.process_turn(
                conn, call_id, "改到后天下午四点", state=r2["state"], caller_name="张三", turn_index=3
            )
            self.assertEqual(r3["intent"], "reschedule")
            self.assertTrue(r3["state"]["completed"])
            self.assertIn(f"{day_after}T16:00", r3["reply"])

            # Turn 4: cancel
            r4 = self.brain.process_turn(
                conn, call_id, "不去了，帮我取消预约", state=r3["state"], caller_name="张三", turn_index=4
            )
            self.assertEqual(r4["intent"], "cancel")
            self.assertTrue(r4["state"]["completed"])
            self.assertIn(appt_id, r4["reply"])

    def test_ticket_hours_escalate_and_fallback(self) -> None:
        with db_session(self.db_path) as conn:
            ensure_call_record(conn, "CALL-TEST02", "李四", "****", "inbound", "local")

            r_tk = self.brain.process_turn(conn, "CALL-TEST02", "查一下工单 TK-1001", state={}, turn_index=1)
            self.assertEqual(r_tk["intent"], "lookup_ticket")
            self.assertIn("TK-1001", r_tk["reply"])

            r_hr = self.brain.process_turn(conn, "CALL-TEST02", "你们营业时间是几点到几点？", state={}, turn_index=2)
            self.assertEqual(r_hr["intent"], "business_hours")
            self.assertIn("09:00", r_hr["reply"])

            r_fb = self.brain.process_turn(conn, "CALL-TEST02", "嗯嗯啊哈哈", state={}, turn_index=3)
            self.assertEqual(r_fb["intent"], "fallback")
            self.assertIn("预约", r_fb["reply"])

            r_esc = self.brain.process_turn(conn, "CALL-TEST02", "请帮我转人工", state={}, turn_index=4)
            self.assertEqual(r_esc["intent"], "escalate")
            self.assertTrue(r_esc["should_end"])
            self.assertEqual(r_esc["tool_calls"][0]["tool"], "escalate_to_human")

    def test_llm_failure_falls_back_gracefully_to_rules(self) -> None:
        cfg_bad = _make_config(self.db_path, llm_provider="openai", llm_api_key="invalid-key-not-used")
        brain_bad = DialogueBrain(cfg_bad)
        with patch("app.brain.httpx.Client", side_effect=RuntimeError("offline test")):
            with db_session(self.db_path) as conn:
                ensure_call_record(conn, "CALL-TEST03", "王五", "****", "inbound", "local")
                res = brain_bad.process_turn(
                    conn,
                    "CALL-TEST03",
                    "我想预约明天下午三点剪头发",
                    state={},
                    caller_name="王五",
                    turn_index=1,
                )
                self.assertEqual(res["intent"], "book")
                self.assertTrue(res["state"]["completed"])

    def test_cancel_bare_name_followup_and_llm_fenced_slot_merge(self) -> None:
        tomorrow = (date.today() + timedelta(days=1)).isoformat()
        with db_session(self.db_path) as conn:
            ensure_call_record(conn, "CALL-TEST04", "访客", "****", "inbound", "local")
            r1 = self.brain.process_turn(conn, "CALL-TEST04", "我要取消预约", state={}, turn_index=1)
            self.assertEqual(r1["intent"], "cancel")
            self.assertEqual(r1["state"]["awaiting_slot"], "appointment_id")

            # Bare name follow-up resolves seeded appointment APT-DEMO01 (林小雨)
            r2 = self.brain.process_turn(conn, "CALL-TEST04", "林小雨", state=r1["state"], turn_index=2)
            self.assertEqual(r2["intent"], "cancel")
            self.assertTrue(r2["state"]["completed"])
            self.assertIn("APT-DEMO01", r2["reply"])

        class _FakeResp:
            def raise_for_status(self) -> None:
                return None

            def json(self) -> dict:
                return {
                    "choices": [
                        {
                            "message": {
                                "content": f'```json\n{{"intent":"book","date":"{tomorrow}","time":"16:00","service":"剪发造型","customer_name":"陈测试"}}\n```'
                            }
                        }
                    ]
                }

        class _FakeClient:
            def __init__(self, *args, **kwargs) -> None:
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args) -> None:
                return None

            def post(self, *args, **kwargs):
                return _FakeResp()

        cfg_llm = _make_config(self.db_path, llm_provider="openai", llm_api_key="test-key")
        brain_llm = DialogueBrain(cfg_llm)
        with patch("app.brain.httpx.Client", _FakeClient):
            with db_session(self.db_path) as conn:
                ensure_call_record(conn, "CALL-TEST05", "访客", "****", "inbound", "local")
                res = brain_llm.process_turn(conn, "CALL-TEST05", "我想找老样子那个服务", state={}, turn_index=1)
                self.assertEqual(res["intent"], "book")
                self.assertEqual(res["brain_mode"], "llm")
                self.assertTrue(res["state"]["completed"])
                self.assertIn(f"{tomorrow}T16:00", res["reply"])

    def test_compound_utterance_nearest_slot_and_service_change(self) -> None:
        tomorrow = (date.today() + timedelta(days=1)).isoformat()
        with db_session(self.db_path) as conn:
            ensure_call_record(conn, "CALL-TEST06", "王强", "****", "inbound", "local")
            # Compound utterance: cancel seeded APT-DEMO01 then book tomorrow 17:00 洗头
            res = self.brain.process_turn(
                conn,
                "CALL-TEST06",
                "先帮我取消APT-DEMO01再顺便约明天下午五点洗头",
                state={},
                caller_name="王强",
                turn_index=1,
            )
            self.assertEqual(res["intent"], "book")
            self.assertTrue(res["state"]["completed"])
            tools_executed = [t["tool"] for t in res["tool_calls"]]
            self.assertIn("cancel_appointment", tools_executed)
            self.assertIn("book_appointment", tools_executed)
            self.assertIn(f"{tomorrow}T17:00", res["reply"])

            # Service change on booked appointment via reschedule
            res_svc = self.brain.process_turn(
                conn,
                "CALL-TEST06",
                "换成剪发造型",
                state=res["state"],
                caller_name="王强",
                turn_index=2,
            )
            self.assertEqual(res_svc["intent"], "reschedule")
            self.assertTrue(res_svc["state"]["completed"])
            self.assertEqual(res_svc["tool_calls"][0]["result"]["service"], "剪发造型")

            # Conflict at seeded 10:30 recommends nearest slots (10:00 / 11:30) rather than 09:00
            ensure_call_record(conn, "CALL-TEST07", "赵六", "****", "inbound", "local")
            res_conflict = self.brain.process_turn(
                conn,
                "CALL-TEST07",
                "我想预约明天上午十点半剪头发",
                state={},
                caller_name="赵六",
                turn_index=1,
            )
            self.assertFalse(res_conflict["state"]["completed"])
            self.assertIn("10:00", res_conflict["reply"])
            self.assertIn("11:30", res_conflict["reply"])

    def test_appointment_lookup_self_correction_and_slot_preference(self) -> None:
        tomorrow = (date.today() + timedelta(days=1)).isoformat()
        day_after = (date.today() + timedelta(days=2)).isoformat()
        with db_session(self.db_path) as conn:
            # 1. Lookup existing appointment via normalized phone then follow up with reschedule
            ensure_call_record(conn, "CALL-TEST08", "访客", "***4321", "inbound", "local")
            r_lk = self.brain.process_turn(
                conn,
                "CALL-TEST08",
                "帮我查一下我的预约",
                state={},
                caller_phone="+86-138-0000-4321",
                turn_index=1,
            )
            self.assertEqual(r_lk["intent"], "lookup_appointment")
            self.assertTrue(r_lk["state"]["completed"])
            self.assertIn("APT-DEMO02", r_lk["reply"])
            self.assertTrue(r_lk["caller_context"]["is_repeat_caller"])

            r_mv = self.brain.process_turn(
                conn,
                "CALL-TEST08",
                "帮我改到后天下午三点",
                state=r_lk["state"],
                caller_phone="+86-138-0000-4321",
                turn_index=2,
            )
            self.assertEqual(r_mv["intent"], "reschedule")
            self.assertTrue(r_mv["state"]["completed"])
            self.assertIn(f"{day_after}T15:00", r_mv["reply"])

            # 2. Mid-booking self-correction does not fail into reschedule
            ensure_call_record(conn, "CALL-TEST09", "刘备", "****", "inbound", "local")
            b1 = self.brain.process_turn(conn, "CALL-TEST09", "我想预约明天", state={}, caller_name="刘备", turn_index=1)
            self.assertEqual(b1["intent"], "book")
            self.assertFalse(b1["state"]["completed"])
            b2 = self.brain.process_turn(
                conn, "CALL-TEST09", "不对，改到后天下午四点剪头发", state=b1["state"], caller_name="刘备", turn_index=2
            )
            self.assertEqual(b2["intent"], "book")
            self.assertTrue(b2["state"]["completed"])
            self.assertIn(f"{day_after}T16:00", b2["reply"])

            # 3. Service-specific pricing/duration inquiry followed by earliest slot booking
            ensure_call_record(conn, "CALL-TEST10", "关羽", "****", "inbound", "local")
            q1 = self.brain.process_turn(
                conn, "CALL-TEST10", "剪头发多少钱？要多久？", state={}, caller_name="关羽", turn_index=1
            )
            self.assertEqual(q1["intent"], "business_hours")
            self.assertIn("68", q1["reply"])
            self.assertIn("30", q1["reply"])
            q2 = self.brain.process_turn(
                conn, "CALL-TEST10", "那帮我约明天最早的时段", state=q1["state"], caller_name="关羽", turn_index=2
            )
            self.assertEqual(q2["intent"], "book")
            self.assertTrue(q2["state"]["completed"])
            self.assertIn(f"{tomorrow}T09:00", q2["reply"])

            # 4. Human takeover hold suppresses automated replies
            held_state = dict(q2["state"])
            held_state["taken_over"] = True
            h1 = self.brain.process_turn(
                conn, "CALL-TEST10", "喂，有人在吗", state=held_state, caller_name="关羽", turn_index=3
            )
            self.assertEqual(h1["intent"], "manual_takeover")
            self.assertEqual(h1["reply"], "")
            self.assertTrue(h1["taken_over"])

            # 5. Mid-booking self-correction while awaiting customer_name must not hijack the name slot
            ensure_call_record(conn, "CALL-TEST11", "访客", "****", "inbound", "local")
            c1 = self.brain.process_turn(conn, "CALL-TEST11", "我想预约明天下午三点剪头发", state={}, caller_name="访客", turn_index=1)
            self.assertEqual(c1["state"]["awaiting_slot"], "customer_name")
            c2 = self.brain.process_turn(conn, "CALL-TEST11", "不对，改到后天下午四点半", state=c1["state"], caller_name="访客", turn_index=2)
            self.assertEqual(c2["intent"], "book")
            self.assertFalse(c2["state"]["completed"])
            self.assertEqual(c2["state"]["awaiting_slot"], "customer_name")
            c3 = self.brain.process_turn(conn, "CALL-TEST11", "林辰", state=c2["state"], caller_name="访客", turn_index=3)
            self.assertTrue(c3["state"]["completed"])
            self.assertIn(f"{day_after}T16:30", c3["reply"])
            self.assertIn("林辰", c3["reply"])

    def test_waitlist_conflict_followup_combo_booking_and_negation_guard(self) -> None:
        tomorrow = (date.today() + timedelta(days=1)).isoformat()
        day_after = (date.today() + timedelta(days=2)).isoformat()
        with db_session(self.db_path) as conn:
            # 1. Hit conflict on seeded tomorrow 10:30 then join waitlist on Turn 2
            ensure_call_record(conn, "CALL-WL01", "林婉", "***5566", "inbound", "local")
            c1 = self.brain.process_turn(
                conn,
                "CALL-WL01",
                "我想预约明天上午十点半深度洗护",
                state={},
                caller_name="林婉",
                caller_phone="13800005566",
                turn_index=1,
            )
            self.assertFalse(c1["state"]["completed"])
            self.assertIn("登记候补", c1["reply"])
            c2 = self.brain.process_turn(
                conn,
                "CALL-WL01",
                "那帮我登记候补吧",
                state=c1["state"],
                caller_name="林婉",
                caller_phone="13800005566",
                turn_index=2,
            )
            self.assertEqual(c2["intent"], "waitlist")
            self.assertTrue(c2["state"]["completed"])
            self.assertIn("WL-", c2["reply"])
            self.assertIn(tomorrow, c2["reply"])
            self.assertIn("10:30", c2["reply"])
            self.assertNotIn("13800005566", c2["reply"])
            self.assertNotIn("13800005566", str(c2["tool_calls"]))
            self.assertNotIn("13800005566", str(sanitize_phone_fields(c2["state"])))

            # 2. Combo dual-service booking chains 30 + 45 = 75 min contiguous duration
            ensure_call_record(conn, "CALL-COMBO01", "沈舟", "****", "inbound", "local")
            combo_res = self.brain.process_turn(
                conn,
                "CALL-COMBO01",
                "我想把剪发和深度洗护连着一起做，后天下午两点",
                state={},
                caller_name="沈舟",
                turn_index=1,
            )
            self.assertEqual(combo_res["intent"], "book")
            self.assertTrue(combo_res["state"]["completed"])
            self.assertIn("剪发造型 + 深度洗护", combo_res["reply"])
            self.assertIn("75", combo_res["reply"])
            row = conn.execute(
                "SELECT service, duration_min, start_at FROM appointments WHERE customer_name = '沈舟'"
            ).fetchone()
            self.assertEqual(row["service"], "剪发造型 + 深度洗护")
            self.assertEqual(int(row["duration_min"]), 75)
            self.assertEqual(row["start_at"], f"{day_after}T14:00")

            # 3. Negated service exclusion refuses to book excluded services
            ensure_call_record(conn, "CALL-NEG01", "许诺", "****", "inbound", "local")
            neg_res = self.brain.process_turn(
                conn,
                "CALL-NEG01",
                "明天下午两点帮我约一下但别约洗头也别约剪发",
                state={},
                caller_name="许诺",
                turn_index=1,
            )
            self.assertFalse(neg_res["state"]["completed"])
            self.assertIn("已排除", neg_res["reply"])
            self.assertIn("常规咨询", neg_res["reply"])
            count_neg = conn.execute("SELECT COUNT(*) FROM appointments WHERE customer_name = '许诺'").fetchone()[0]
            self.assertEqual(count_neg, 0)

    def test_blackout_reason_pre_name_guard_and_reschedule_waitlist_feedback(self) -> None:
        day_after = (date.today() + timedelta(days=2)).isoformat()
        with db_session(self.db_path) as conn:
            # 1. Anonymous caller asking for booked tomorrow 10:30 is warned BEFORE being asked for name
            ensure_call_record(conn, "CALL-PRE01", "访客", "****", "inbound", "local")
            p1 = self.brain.process_turn(conn, "CALL-PRE01", "我想预约明天上午十点半剪头发", state={}, caller_name="访客", turn_index=1)
            self.assertFalse(p1["state"]["completed"])
            self.assertNotEqual(p1["state"]["awaiting_slot"], "customer_name")
            self.assertIn("已被占用", p1["reply"])

            # 2. Blackout window gives explicit reason pre-name and preserves slot for waitlist follow-up
            create_blackout(conn, day_after, "14:00", "16:00", "医师外出培训")
            ensure_call_record(conn, "CALL-BLK01", "访客", "****", "inbound", "local")
            b1 = self.brain.process_turn(conn, "CALL-BLK01", "我想预约后天下午两点剪头发", state={}, caller_name="访客", turn_index=1)
            self.assertFalse(b1["state"]["completed"])
            self.assertIn("医师外出培训", b1["reply"])
            self.assertIn("登记候补", b1["reply"])
            self.assertEqual(b1["state"]["last_conflict_date"], day_after)
            self.assertEqual(b1["state"]["last_conflict_time"], "14:00")

            b2 = self.brain.process_turn(conn, "CALL-BLK01", "那帮我登记候补吧", state=b1["state"], caller_name="访客", turn_index=2)
            self.assertEqual(b2["state"]["awaiting_slot"], "customer_name")
            b3 = self.brain.process_turn(conn, "CALL-BLK01", "季青", state=b2["state"], caller_name="访客", turn_index=3)
            self.assertTrue(b3["state"]["completed"])
            self.assertEqual(b3["intent"], "waitlist")
            self.assertIn(day_after, b3["reply"])
            self.assertIn("14:00", b3["reply"])

            # 3. Reschedule into blackout is blocked with reason; rescheduling away reports waitlist matches
            ensure_call_record(conn, "CALL-RES01", "周明远", "***4321", "inbound", "local")
            r_blk = self.brain.process_turn(
                conn,
                "CALL-RES01",
                f"帮我把 APT-DEMO02 改到{day_after}下午两点半",
                state={},
                caller_name="周明远",
                caller_phone="13800004321",
                turn_index=1,
            )
            self.assertFalse(r_blk["state"]["completed"])
            self.assertIn("医师外出培训", r_blk["reply"])

            r_ok = self.brain.process_turn(
                conn,
                "CALL-RES01",
                f"帮我把 APT-DEMO02 改到{day_after}上午十一点",
                state=r_blk["state"],
                caller_name="周明远",
                caller_phone="13800004321",
                turn_index=2,
            )
            self.assertTrue(r_ok["state"]["completed"])
            self.assertIn("1 条同档候补", r_ok["reply"])

            # 4. All-day blackout includes explicit blackout reason when recommending next open date
            day_3 = (date.today() + timedelta(days=3)).isoformat()
            create_blackout(conn, day_3, "09:00", "18:00", "全天盘点检修")
            ensure_call_record(conn, "CALL-ALLBLK", "宋泽", "****", "inbound", "local")
            a1 = self.brain.process_turn(conn, "CALL-ALLBLK", f"我想预约{day_3}下午两点剪头发", state={}, caller_name="宋泽", turn_index=1)
            self.assertFalse(a1["state"]["completed"])
            self.assertIn("全天盘点检修", a1["reply"])
            self.assertIn("最近可约日期", a1["reply"])

    def test_confirm_intent_disambiguation_and_lookup_non_regression(self) -> None:
        day_after = (date.today() + timedelta(days=2)).isoformat()
        with db_session(self.db_path) as conn:
            # 1. Lookup phrasing ("确认一下我约的是几点") MUST stay lookup_appointment and NOT confirm
            self.assertEqual(detect_intent("确认一下我约的是几点"), "lookup_appointment")
            self.assertEqual(detect_intent("确认我的预约 APT-DEMO02"), "confirm")
            self.assertEqual(detect_intent("Confirm my appointment APT-DEMO02"), "confirm")
            self.assertEqual(detect_intent("没问题，明天准时到"), "confirm")

            ensure_call_record(conn, "CALL-CFM-LK", "周明远", "***4321", "inbound", "local")
            lk = self.brain.process_turn(
                conn,
                "CALL-CFM-LK",
                "确认一下我约的是几点",
                state={},
                caller_name="周明远",
                caller_phone="13800004321",
                turn_index=1,
            )
            self.assertEqual(lk["intent"], "lookup_appointment")
            row_after_lk = conn.execute("SELECT confirmation_status FROM appointments WHERE id = 'APT-DEMO02'").fetchone()
            self.assertEqual(row_after_lk["confirmation_status"], "unconfirmed")

            # Short affirmative right after lookup prompt confirms APT-DEMO02
            cfm_follow = self.brain.process_turn(
                conn,
                "CALL-CFM-LK",
                "好的确认",
                state=lk["state"],
                caller_name="周明远",
                caller_phone="13800004321",
                turn_index=2,
            )
            self.assertEqual(cfm_follow["intent"], "confirm")
            self.assertTrue(cfm_follow["state"]["completed"])
            row_after_cfm = conn.execute("SELECT confirmation_status FROM appointments WHERE id = 'APT-DEMO02'").fetchone()
            self.assertEqual(row_after_cfm["confirmation_status"], "confirmed")

            # 2. Ambiguous multi-appointment confirmation asks disambiguation then confirms chosen service
            from app.tools import book_appointment

            a1 = book_appointment(conn, "双单客", "13988887777", "剪发造型", f"{day_after}T10:00")
            a2 = book_appointment(conn, "双单客", "13988887777", "深度洗护", f"{day_after}T14:00")
            ensure_call_record(conn, "CALL-CFM-AMB", "双单客", "***7777", "inbound", "local")
            r1 = self.brain.process_turn(
                conn,
                "CALL-CFM-AMB",
                "确认我的预约",
                state={},
                caller_name="双单客",
                caller_phone="13988887777",
                turn_index=1,
            )
            self.assertFalse(r1["state"]["completed"])
            self.assertIn("多个有效预约", r1["reply"])

            r2 = self.brain.process_turn(
                conn,
                "CALL-CFM-AMB",
                "深度洗护",
                state=r1["state"],
                caller_name="双单客",
                caller_phone="13988887777",
                turn_index=2,
            )
            self.assertTrue(r2["state"]["completed"])
            s1 = conn.execute("SELECT confirmation_status FROM appointments WHERE id = ?", (a1["id"],)).fetchone()[0]
            s2 = conn.execute("SELECT confirmation_status FROM appointments WHERE id = ?", (a2["id"],)).fetchone()[0]
            self.assertEqual(s1, "unconfirmed")
            self.assertEqual(s2, "confirmed")


if __name__ == "__main__":
    unittest.main()
