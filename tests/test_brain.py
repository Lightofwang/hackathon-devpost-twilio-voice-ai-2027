"""Unit tests for the CallDesk rule+FSM dialogue brain."""

from __future__ import annotations

import os
import tempfile
import unittest
from datetime import date, timedelta
from unittest.mock import patch

from app.brain import DialogueBrain, detect_intent, extract_date, extract_time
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


if __name__ == "__main__":
    unittest.main()
