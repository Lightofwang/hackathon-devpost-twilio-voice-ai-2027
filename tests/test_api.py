"""Integration tests for CallDesk REST API, TwiML webhook, and WebSocket relay."""

from __future__ import annotations

import os
import tempfile
import unittest
from datetime import date, timedelta

from fastapi.testclient import TestClient

from app.config import AppConfig
from app.main import create_app
from app.twilio_relay import compute_twilio_signature


class TestCallDeskAPI(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.tmp.close()
        self.db_path = self.tmp.name
        cfg = AppConfig(
            db_path=self.db_path,
            twilio_account_sid="",
            twilio_auth_token="",
            twilio_phone_number="",
            llm_provider="",
            llm_api_key="",
            llm_model="",
            public_base_url="",
        )
        self.app = create_app(cfg)
        self.client = TestClient(self.app)
        self.tomorrow = (date.today() + timedelta(days=1)).isoformat()

    def tearDown(self) -> None:
        if os.path.exists(self.db_path):
            os.remove(self.db_path)

    def test_health_and_frontend_root(self) -> None:
        r = self.client.get("/api/health")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json(), {"status": "ok", "mode": "local", "brain": "rules"})

        home = self.client.get("/")
        self.assertEqual(home.status_code, 200)
        self.assertIn("CallDesk", home.text)

    def test_simulate_call_flow_and_phone_masking(self) -> None:
        sim = self.client.post(
            "/api/calls/simulate",
            json={
                "caller_name": "王小明",
                "caller_phone": "13800138999",
                "utterance": "我想预约明天下午三点剪头发",
            },
        )
        self.assertEqual(sim.status_code, 200)
        data = sim.json()
        self.assertEqual(data["intent"], "book")
        self.assertTrue(len(data["tool_calls"]) >= 2)
        call_id = data["call_id"]

        # Call list & detail mask phone number
        calls = self.client.get("/api/calls").json()
        self.assertGreaterEqual(calls["total"], 1)
        detail = self.client.get(f"/api/calls/{call_id}").json()
        self.assertEqual(detail["phone_masked"], "***8999")
        self.assertNotIn("13800138999", str(detail))
        self.assertEqual(len(detail["turns"]), 2)
        self.assertEqual(detail["turns"][0]["speaker"], "caller")
        self.assertEqual(detail["turns"][1]["speaker"], "agent")

        # Manual takeover
        intervene = self.client.post(
            f"/api/calls/{call_id}/intervene",
            json={"message": "店长已确认您的位置"},
        )
        self.assertEqual(intervene.status_code, 200)
        self.assertFalse(intervene.json()["delivered_live"])
        self.assertTrue(intervene.json()["taken_over"])
        detail2 = self.client.get(f"/api/calls/{call_id}").json()
        self.assertEqual(len(detail2["turns"]), 3)
        self.assertIn("caller_context", detail2)

    def test_appointments_crud_availability_and_errors(self) -> None:
        avail = self.client.get(f"/api/availability?date={self.tomorrow}&service=剪发造型")
        self.assertEqual(avail.status_code, 200)
        self.assertTrue(len(avail.json()["slots"]) > 0)

        created = self.client.post(
            "/api/appointments",
            json={
                "customer_name": "林测试",
                "phone": "13911112222",
                "service": "剪发造型",
                "start_at": f"{self.tomorrow}T14:00",
            },
        )
        self.assertEqual(created.status_code, 201)
        appt_id = created.json()["id"]

        # Conflict returns unified error envelope
        conflict = self.client.post(
            "/api/appointments",
            json={
                "customer_name": "冲突客户",
                "phone": "13911113333",
                "service": "剪发造型",
                "start_at": f"{self.tomorrow}T14:00",
            },
        )
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(conflict.json()["error"]["code"], "SLOT_CONFLICT")

        # Patch reschedule
        patched = self.client.patch(
            f"/api/appointments/{appt_id}",
            json={"start_at": f"{self.tomorrow}T16:30"},
        )
        self.assertEqual(patched.status_code, 200)
        self.assertEqual(patched.json()["status"], "rescheduled")

        # Delete (cancel)
        deleted = self.client.delete(f"/api/appointments/{appt_id}")
        self.assertEqual(deleted.status_code, 200)
        self.assertEqual(deleted.json()["status"], "cancelled")

    def test_tickets_settings_and_outbound(self) -> None:
        tk = self.client.get("/api/tickets/TK-1001")
        self.assertEqual(tk.status_code, 200)
        self.assertEqual(tk.json()["id"], "TK-1001")

        missing = self.client.get("/api/tickets/TK-9999")
        self.assertEqual(missing.status_code, 404)
        self.assertEqual(missing.json()["error"]["code"], "TICKET_NOT_FOUND")

        put_res = self.client.put(
            "/api/settings",
            json={"business_name": "CallDesk 旗舰店", "open_time": "08:30", "close_time": "19:30"},
        )
        self.assertEqual(put_res.status_code, 200)
        self.assertEqual(put_res.json()["business_name"], "CallDesk 旗舰店")

        out = self.client.post(
            "/api/calls/outbound",
            json={"to": "+14155550199", "purpose": "appointment_reminder", "appointment_id": "APT-DEMO01"},
        )
        self.assertEqual(out.status_code, 200)
        self.assertEqual(out.json()["status"], "simulated")
        self.assertEqual(out.json()["to_masked"], "***0199")

    def test_twiml_voice_and_websocket_relay(self) -> None:
        twiml = self.client.post(
            "/twilio/voice",
            data={"CallSid": "CA1234567890", "From": "+14155551234", "To": "+14155559999"},
            headers={"Host": "calldesk.example.com"},
        )
        self.assertEqual(twiml.status_code, 200)
        self.assertIn("application/xml", twiml.headers["content-type"])
        self.assertIn("<Connect>", twiml.text)
        self.assertIn("<ConversationRelay", twiml.text)
        self.assertIn("wss://calldesk.example.com/ws/relay", twiml.text)

        with self.client.websocket_connect("/ws/relay") as ws:
            ws.send_json({"type": "setup", "callSid": "CA1234567890", "from": "+14155551234"})
            ws.send_json({"type": "prompt", "voicePrompt": "请问你们几点开门？", "lang": "zh-CN", "last": True})
            msg1 = ws.receive_json()
            self.assertEqual(msg1["type"], "text")
            self.assertTrue(msg1["last"])
            self.assertIn("09:00", msg1["token"])

            # Test barge-in interrupt + DTMF + escalate end handoff
            ws.send_json({"type": "interrupt", "utteranceUntilInterrupt": "请问你们"})
            ws.send_json({"type": "dtmf", "digit": "0"})
            msg2 = ws.receive_json()
            self.assertEqual(msg2["type"], "text")
            self.assertIn("工单", msg2["token"])
            msg3 = ws.receive_json()
            self.assertEqual(msg3["type"], "end")
            self.assertIn("handoffData", msg3)

    def test_ws_relay_play_and_send_digits(self) -> None:
        put_res = self.client.put(
            "/api/settings",
            json={
                "hold_audio_url": "https://cdn.example.com/hold.mp3",
                "transfer_digits": "102#",
            },
        )
        self.assertEqual(put_res.status_code, 200)

        with self.client.websocket_connect("/ws/relay") as ws:
            ws.send_json({"type": "setup", "callSid": "CA999999", "from": "+14155557777"})
            ws.send_json({"type": "dtmf", "digit": "#"})
            digits_msg = ws.receive_json()
            self.assertEqual(digits_msg, {"type": "sendDigits", "digits": "#"})

            ws.send_json({"type": "prompt", "voicePrompt": "请帮我转人工", "lang": "zh-CN", "last": True})
            m_text = ws.receive_json()
            m_play = ws.receive_json()
            m_digits = ws.receive_json()
            m_end = ws.receive_json()
            self.assertEqual(m_text["type"], "text")
            self.assertEqual(m_play["type"], "play")
            self.assertEqual(m_play["source"], "https://cdn.example.com/hold.mp3")
            self.assertEqual(m_digits, {"type": "sendDigits", "digits": "102#"})
            self.assertEqual(m_end["type"], "end")

    def test_patch_service_duration_conflict_and_settings_validation(self) -> None:
        bad_settings = self.client.put(
            "/api/settings",
            json={"open_time": "18:00", "close_time": "09:00"},
        )
        self.assertEqual(bad_settings.status_code, 400)
        self.assertEqual(bad_settings.json()["error"]["code"], "INVALID_BUSINESS_HOURS")

        a1 = self.client.post(
            "/api/appointments",
            json={
                "customer_name": "客户一",
                "phone": "13800001111",
                "service": "剪发造型",
                "start_at": f"{self.tomorrow}T14:00",
            },
        )
        self.assertEqual(a1.status_code, 201)
        a2 = self.client.post(
            "/api/appointments",
            json={
                "customer_name": "客户二",
                "phone": "13800002222",
                "service": "剪发造型",
                "start_at": f"{self.tomorrow}T14:30",
            },
        )
        self.assertEqual(a2.status_code, 201)

        # Changing a1 service to 设备检修 (60 min) overlaps 14:30-15:00
        conflict = self.client.patch(
            f"/api/appointments/{a1.json()['id']}",
            json={"service": "设备检修"},
        )
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(conflict.json()["error"]["code"], "SLOT_CONFLICT")

        # Test pagination on /api/calls
        self.client.post("/api/calls/simulate", json={"caller_name": "甲", "utterance": "营业时间"})
        self.client.post("/api/calls/simulate", json={"caller_name": "乙", "utterance": "营业时间"})
        p1 = self.client.get("/api/calls?page=1&page_size=2").json()
        p2 = self.client.get("/api/calls?page=2&page_size=2").json()
        self.assertEqual(len(p1["items"]), 2)
        self.assertGreaterEqual(p1["total"], 3)
        self.assertGreaterEqual(len(p2["items"]), 1)
        self.assertNotEqual(p1["items"][0]["id"], p2["items"][0]["id"])

    def test_invalid_vs_missing_resource_ids(self) -> None:
        # Placeholder / malformed IDs return 400 INVALID_*_ID instead of 404
        for method, path, code in [
            ("GET", "/api/calls/{call_id}", "INVALID_CALL_ID"),
            ("GET", "/api/calls/test", "INVALID_CALL_ID"),
            ("PATCH", "/api/appointments/{id}", "INVALID_APPOINTMENT_ID"),
            ("DELETE", "/api/appointments/{id}", "INVALID_APPOINTMENT_ID"),
            ("GET", "/api/tickets/{ticket_id}", "INVALID_TICKET_ID"),
        ]:
            kwargs = {"json": {}} if method == "PATCH" else {}
            res = self.client.request(method, path, **kwargs)
            self.assertEqual(res.status_code, 400, f"{method} {path} returned {res.status_code}")
            self.assertEqual(res.json()["error"]["code"], code)

        # Valid-format nonexistent IDs still return 404 *_NOT_FOUND
        self.assertEqual(self.client.get("/api/calls/CALL-9999").status_code, 404)
        self.assertEqual(self.client.patch("/api/appointments/APT-9999", json={}).status_code, 404)
        self.assertEqual(self.client.delete("/api/appointments/APT-9999").status_code, 404)
        self.assertEqual(self.client.get("/api/tickets/TK-9999").status_code, 404)

    def test_twilio_signature_verification_and_outbound_missing_appt(self) -> None:
        # Unknown appointment_id in outbound returns 404 instead of silently sending generic message
        bad_out = self.client.post(
            "/api/calls/outbound",
            json={"to": "+14155550199", "appointment_id": "APT-NOTEXIST"},
        )
        self.assertEqual(bad_out.status_code, 404)
        self.assertEqual(bad_out.json()["error"]["code"], "APPOINTMENT_NOT_FOUND")

        # Twilio mode verifies X-Twilio-Signature when header is present
        tmp2 = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        tmp2.close()
        try:
            cfg_tw = AppConfig(
                db_path=tmp2.name,
                twilio_account_sid="AC_TEST",
                twilio_auth_token="secret_token_123",
                twilio_phone_number="+14155550000",
                llm_provider="",
                llm_api_key="",
                llm_model="",
                public_base_url="https://calldesk.example.com",
            )
            client_tw = TestClient(create_app(cfg_tw))
            form_data = {"CallSid": "CA777", "From": "+14155551111", "To": "+14155550000"}
            bad_sig = client_tw.post(
                "/twilio/voice",
                data=form_data,
                headers={"X-Twilio-Signature": "invalid-sig"},
            )
            self.assertEqual(bad_sig.status_code, 403)
            self.assertEqual(bad_sig.json()["error"]["code"], "INVALID_TWILIO_SIGNATURE")

            good_sig = compute_twilio_signature(
                "https://calldesk.example.com/twilio/voice",
                form_data,
                "secret_token_123",
            )
            ok_sig = client_tw.post(
                "/twilio/voice",
                data=form_data,
                headers={"X-Twilio-Signature": good_sig},
            )
            self.assertEqual(ok_sig.status_code, 200)
            self.assertIn("<ConversationRelay", ok_sig.text)
        finally:
            if os.path.exists(tmp2.name):
                os.remove(tmp2.name)

    def test_live_websocket_takeover_resume_and_hub_events(self) -> None:
        hub = self.app.state.relay_hub
        sub_q = hub.subscribe()
        try:
            twiml = self.client.post(
                "/twilio/voice",
                data={"CallSid": "CALIVE001", "From": "+86-138-0000-4321", "To": "+14155559999"},
                headers={"Host": "calldesk.example.com"},
            )
            self.assertEqual(twiml.status_code, 200)

            with self.client.websocket_connect("/ws/relay") as ws:
                ws.send_json({"type": "setup", "callSid": "CALIVE001", "from": "+86-138-0000-4321"})

                # Caller asks to check existing appointment -> repeat caller matched via normalized phone
                ws.send_json({"type": "prompt", "voicePrompt": "帮我查一下我的预约", "last": True})
                ai_reply = ws.receive_json()
                self.assertEqual(ai_reply["type"], "text")
                self.assertIn("APT-DEMO02", ai_reply["token"])

                # Active call registry reflects the connected session
                active = self.client.get("/api/calls/active").json()
                self.assertGreaterEqual(active["total"], 1)
                live_call = next(c for c in active["items"] if c["call_id"] == "CALL-CALIVE001")
                self.assertFalse(live_call["taken_over"])

                # Shop owner intervenes live -> pushes directly into active WebSocket and holds AI
                intervene = self.client.post(
                    "/api/calls/CALL-CALIVE001/intervene",
                    json={"message": "周先生您好，我是店长，明天十点半已为您预留好洗护工位"},
                )
                self.assertEqual(intervene.status_code, 200)
                self.assertTrue(intervene.json()["delivered_live"])
                self.assertTrue(intervene.json()["taken_over"])
                live_push = ws.receive_json()
                self.assertEqual(live_push["type"], "text")
                self.assertIn("我是店长", live_push["token"])

                # While taken over, caller utterance is recorded without automated AI reply
                ws.send_json({"type": "prompt", "voicePrompt": "好的谢谢店长", "last": True})
                import time as _time
                for _ in range(40):
                    snap = self.client.get("/api/calls/CALL-CALIVE001").json()
                    if any(t["text"] == "好的谢谢店长" for t in snap["turns"]):
                        break
                    _time.sleep(0.025)
                snap = self.client.get("/api/calls/CALL-CALIVE001").json()
                self.assertTrue(any(t["text"] == "好的谢谢店长" for t in snap["turns"]))
                self.assertEqual(snap["turns"][-1]["speaker"], "caller")

                # Resume AI托管 -> subsequent prompt gets automated AI reply again
                resumed = self.client.post("/api/calls/CALL-CALIVE001/resume")
                self.assertEqual(resumed.status_code, 200)
                self.assertFalse(resumed.json()["taken_over"])

                ws.send_json({"type": "prompt", "voicePrompt": "你们几点关门", "last": True})
                resumed_reply = ws.receive_json()
                self.assertEqual(resumed_reply["type"], "text")
                self.assertIn("18:00", resumed_reply["token"])

            # After WS close, active list is empty again
            after_active = self.client.get("/api/calls/active").json()
            self.assertEqual(after_active["total"], 0)

            # Verify caller_context & full turn log persisted cleanly with zero raw phone leak
            detail = self.client.get("/api/calls/CALL-CALIVE001").json()
            self.assertTrue(detail["caller_context"]["is_repeat_caller"])
            self.assertEqual(detail["caller_context"]["appointments"][0]["id"], "APT-DEMO02")
            self.assertNotIn("13800004321", str(detail))
            self.assertNotIn("138-0000-4321", str(detail))
            self.assertEqual(detail["outcome"], "info")
            self.assertIsNotNone(detail["ended_at"])
            speakers = [t["speaker"] for t in detail["turns"]]
            self.assertIn("system", speakers)

            # Verify simulated takeover hold + resume lifecycle
            sim = self.client.post(
                "/api/calls/simulate",
                json={"caller_name": "测试客", "utterance": "我想预约明天"},
            ).json()
            sim_id = sim["call_id"]
            self.client.post(f"/api/calls/{sim_id}/intervene", json={"message": "店主接听中", "hold_ai": True})
            held_turn = self.client.post(
                "/api/calls/simulate",
                json={"call_id": sim_id, "caller_name": "测试客", "utterance": "好的"},
            ).json()
            self.assertTrue(held_turn["taken_over"])
            self.assertEqual(held_turn["reply"], "")
            resumed_sim = self.client.post(f"/api/calls/{sim_id}/resume").json()
            self.assertFalse(resumed_sim["taken_over"])
            resumed_detail = self.client.get(f"/api/calls/{sim_id}").json()
            self.assertEqual(resumed_detail["outcome"], "in_progress")
            self.assertIsNone(resumed_detail["ended_at"])
            after_resume = self.client.post(
                "/api/calls/simulate",
                json={"call_id": sim_id, "caller_name": "测试客", "utterance": "你们几点开门"},
            ).json()
            self.assertFalse(after_resume["taken_over"])
            self.assertIn("09:00", after_resume["reply"])

            # Verify hub published lifecycle events
            events = []
            while not sub_q.empty():
                events.append(sub_q.get_nowait()["type"])
            for expected in ("call_started", "turn", "intervene", "resumed", "call_ended"):
                self.assertIn(expected, events)
        finally:
            hub.unsubscribe(sub_q)

    def test_waitlist_rest_lifecycle_privacy_and_combo_availability(self) -> None:
        tomorrow = (date.today() + timedelta(days=1)).isoformat()
        day_after = (date.today() + timedelta(days=2)).isoformat()

        # Validation: invalid vs missing WL ID
        bad_id = self.client.delete("/api/waitlist/not-an-id")
        self.assertEqual(bad_id.status_code, 400)
        miss_id = self.client.delete("/api/waitlist/WL-9999")
        self.assertEqual(miss_id.status_code, 404)

        # Create waitlist entry via REST (raw phone must NOT be returned in JSON)
        created = self.client.post(
            "/api/waitlist",
            json={
                "customer_name": "江月",
                "phone": "13700004455",
                "service": "剪发造型",
                "desired_date": tomorrow,
                "preferred_time": "10:30",
                "idempotency_key": "api-wl-001",
            },
        )
        self.assertEqual(created.status_code, 201)
        wl = created.json()
        self.assertEqual(wl["phone_masked"], "***4455")
        self.assertNotIn("phone", wl)
        self.assertNotIn("13700004455", str(wl))

        # Cancelling seeded APT-DEMO02 notifies both WL-DEMO01 and江月 via slot-release hook
        del_resp = self.client.delete("/api/appointments/APT-DEMO02")
        self.assertEqual(del_resp.status_code, 200)
        matches = del_resp.json().get("waitlist_matches", [])
        match_ids = [m["id"] for m in matches]
        self.assertIn("WL-DEMO01", match_ids)
        self.assertIn(wl["id"], match_ids)
        self.assertNotIn("13700004455", str(del_resp.json()))

        # List reflects 'notified' status with masked phones only
        wl_list = self.client.get(f"/api/waitlist?date={tomorrow}&status=notified").json()
        self.assertGreaterEqual(wl_list["total"], 2)
        self.assertNotIn("13700004455", str(wl_list))

        # Server-side outbound reminder notify uses DB phone safely
        notify_resp = self.client.post(f"/api/waitlist/{wl['id']}/notify")
        self.assertEqual(notify_resp.status_code, 200)
        self.assertEqual(notify_resp.json()["status"], "simulated")
        self.assertEqual(notify_resp.json()["to_masked"], "***4455")

        # Promote waitlist entry into real appointment (200)
        promo = self.client.post(f"/api/waitlist/{wl['id']}/promote", json={})
        self.assertEqual(promo.status_code, 200)
        self.assertEqual(promo.json()["waitlist"]["status"], "booked")
        self.assertEqual(promo.json()["appointment"]["start_at"], f"{tomorrow}T10:30")

        # Promoting WL-DEMO01 into the now-taken 10:30 slot fails cleanly with 409 SLOT_CONFLICT
        promo_conflict = self.client.post("/api/waitlist/WL-DEMO01/promote", json={})
        self.assertEqual(promo_conflict.status_code, 409)
        self.assertEqual(promo_conflict.json()["error"]["code"], "SLOT_CONFLICT")

        # Availability supports combo duration_min query param
        avail_75 = self.client.get(f"/api/availability?date={day_after}&duration_min=75").json()
        self.assertEqual(avail_75["duration_min"], 75)
        self.assertTrue(all(s["start_at"].split("T")[1] <= "16:45" for s in avail_75["slots"]))

    def test_blackout_rest_lifecycle_patch_guard_and_notify_impacted(self) -> None:
        tomorrow = (date.today() + timedelta(days=1)).isoformat()
        day_after = (date.today() + timedelta(days=2)).isoformat()

        # Invalid vs missing blackout ID
        self.assertEqual(self.client.delete("/api/blackouts/bad-id").status_code, 400)
        self.assertEqual(self.client.delete("/api/blackouts/BLK-9999").status_code, 404)
        self.assertEqual(self.client.post("/api/blackouts/bad-id/notify-impacted").status_code, 400)
        self.assertEqual(self.client.post("/api/blackouts/BLK-9999/notify-impacted").status_code, 404)

        # Create blackout overlapping seeded APT-DEMO02 (tomorrow 10:30 深度洗护, phone 13800004321)
        created = self.client.post(
            "/api/blackouts",
            json={
                "block_date": tomorrow,
                "start_time": "10:00",
                "end_time": "12:00",
                "reason": "紧急电路检修",
                "service_scope": "",
                "idempotency_key": "api-blk-001",
            },
        )
        self.assertEqual(created.status_code, 201)
        blk = created.json()
        self.assertEqual(blk["impacted_count"], 1)
        self.assertEqual(blk["impacted_appointments"][0]["id"], "APT-DEMO02")
        self.assertEqual(blk["impacted_appointments"][0]["phone_masked"], "***4321")
        self.assertNotIn("13800004321", str(blk))

        # Duplicate exact blackout without idempotency key returns 409
        dup = self.client.post(
            "/api/blackouts",
            json={
                "block_date": tomorrow,
                "start_time": "10:00",
                "end_time": "12:00",
                "reason": "重复封锁",
            },
        )
        self.assertEqual(dup.status_code, 409)
        self.assertEqual(dup.json()["error"]["code"], "BLACKOUT_DUPLICATE")

        # List includes live impacted_count
        listed = self.client.get(f"/api/blackouts?date={tomorrow}").json()
        self.assertEqual(listed["total"], 1)
        self.assertEqual(listed["items"][0]["impacted_count"], 1)

        # PATCH appointment into blacked-out window fails with 409 SLOT_BLACKED_OUT
        appt = self.client.post(
            "/api/appointments",
            json={
                "customer_name": "测试改期",
                "phone": "13600002233",
                "service": "剪发造型",
                "start_at": f"{day_after}T15:00",
            },
        ).json()
        patch_blk = self.client.patch(
            f"/api/appointments/{appt['id']}",
            json={"start_at": f"{tomorrow}T11:30"},
        )
        self.assertEqual(patch_blk.status_code, 409)
        self.assertEqual(patch_blk.json()["error"]["code"], "SLOT_BLACKED_OUT")

        # Notify impacted callers via server-side DB phone without leaking raw phone
        notify = self.client.post(f"/api/blackouts/{blk['id']}/notify-impacted")
        self.assertEqual(notify.status_code, 200)
        n_data = notify.json()
        self.assertEqual(n_data["notified_count"], 1)
        self.assertEqual(n_data["calls"][0]["to_masked"], "***4321")
        self.assertNotIn("13800004321", str(n_data))

        # Delete blackout restores availability
        deleted = self.client.delete(f"/api/blackouts/{blk['id']}")
        self.assertEqual(deleted.status_code, 200)
        self.assertTrue(deleted.json()["deleted"])
        avail = self.client.get(f"/api/availability?date={tomorrow}&service=剪发造型").json()
        self.assertTrue(
            next(s for s in avail["slots"] if s["start_at"] == f"{tomorrow}T11:30")["available"]
        )

    def test_confirm_rest_batch_remind_privacy_and_ws_reminder_dtmf(self) -> None:
        tomorrow = (date.today() + timedelta(days=1)).isoformat()

        # Invalid vs missing IDs
        self.assertEqual(self.client.post("/api/appointments/bad-id/confirm").status_code, 400)
        self.assertEqual(self.client.post("/api/appointments/APT-9999/confirm").status_code, 404)
        self.assertEqual(self.client.post("/api/appointments/bad-id/remind").status_code, 400)
        self.assertEqual(self.client.post("/api/appointments/APT-9999/remind").status_code, 404)
        self.assertEqual(
            self.client.patch("/api/appointments/APT-DEMO02", json={"confirmation_status": "bogus"}).status_code,
            400,
        )

        # Create additional appointments: one missing phone, one covered by blackout
        a_no_phone = self.client.post(
            "/api/appointments",
            json={
                "customer_name": "无号客户",
                "phone": "",
                "service": "剪发造型",
                "start_at": f"{tomorrow}T09:30",
            },
        ).json()
        a_blk = self.client.post(
            "/api/appointments",
            json={
                "customer_name": "停接客户",
                "phone": "13700008899",
                "service": "剪发造型",
                "start_at": f"{tomorrow}T15:30",
            },
        ).json()
        self.client.post(
            "/api/blackouts",
            json={
                "block_date": tomorrow,
                "start_time": "15:00",
                "end_time": "16:30",
                "reason": "临时消毒",
            },
        )

        # Single remind on blackout-impacted booking MUST be blocked (409)
        blk_rem = self.client.post(f"/api/appointments/{a_blk['id']}/remind")
        self.assertEqual(blk_rem.status_code, 409)
        self.assertEqual(blk_rem.json()["error"]["code"], "SLOT_BLACKED_OUT")

        # Single remind on no-phone booking fails with 400 MISSING_PHONE
        np_rem = self.client.post(f"/api/appointments/{a_no_phone['id']}/remind")
        self.assertEqual(np_rem.status_code, 400)
        self.assertEqual(np_rem.json()["error"]["code"], "MISSING_PHONE")

        # Batch remind skips no-phone and blackout, reminds APT-DEMO02 server-side with masked output
        batch = self.client.post("/api/appointments/remind-unconfirmed", json={"date": tomorrow})
        self.assertEqual(batch.status_code, 200)
        b_data = batch.json()
        self.assertEqual(b_data["sent_count"], 1)
        self.assertEqual(b_data["skipped_no_phone"], 1)
        self.assertEqual(b_data["skipped_blackout"], 1)
        self.assertEqual(b_data["calls"][0]["appointment_id"], "APT-DEMO02")
        self.assertEqual(b_data["calls"][0]["to_masked"], "***4321")
        self.assertEqual(b_data["calls"][0]["confirmation_status"], "reminded")
        self.assertNotIn("13800004321", str(b_data))

        # Second batch call skips already-reminded by default
        batch_dup = self.client.post("/api/appointments/remind-unconfirmed", json={"date": tomorrow})
        self.assertEqual(batch_dup.json()["sent_count"], 0)
        self.assertEqual(batch_dup.json()["skipped_already_reminded"], 1)

        # Confirmation summary reflects live counts
        summary = self.client.get(f"/api/appointments/confirmation-summary?date={tomorrow}").json()
        self.assertEqual(summary["total_active"], 3)
        self.assertEqual(summary["reminded"], 1)
        self.assertEqual(summary["unconfirmed"], 2)
        self.assertEqual(summary["blackout_impacted"], 1)
        self.assertEqual(summary["missing_phone"], 1)

        # WS ConversationRelay outbound reminder mode: DTMF '1' confirms APT-DEMO02 directly
        with self.client.websocket_connect("/ws/relay") as ws:
            ws.send_json(
                {
                    "type": "setup",
                    "callSid": "CA1234567890",
                    "from": "+8613800004321",
                    "customParameters": {
                        "purpose": "appointment_reminder",
                        "appointmentId": "APT-DEMO02",
                    },
                }
            )
            ws.send_json({"type": "dtmf", "digit": "1"})
            resp = ws.receive_json()
            self.assertEqual(resp["type"], "text")
            self.assertIn("确认", resp["token"])
            self.assertIn("APT-DEMO02", resp["token"])

        appts_cfm = self.client.get(f"/api/appointments?date={tomorrow}&confirmation_status=confirmed").json()
        self.assertEqual([a["id"] for a in appts_cfm["items"]], ["APT-DEMO02"])

        # WS reminder mode: DTMF '2' flags reschedule_requested on APT-DEMO02
        with self.client.websocket_connect("/ws/relay") as ws:
            ws.send_json(
                {
                    "type": "setup",
                    "callSid": "CA0987654321",
                    "from": "+8613800004321",
                    "customParameters": {
                        "purpose": "appointment_reminder",
                        "appointmentId": "APT-DEMO02",
                    },
                }
            )
            ws.send_json({"type": "dtmf", "digit": "2"})
            resp2 = ws.receive_json()
            self.assertEqual(resp2["type"], "text")
            self.assertIn("改", resp2["token"])

        after_dtmf2 = self.client.get(f"/api/appointments?date={tomorrow}").json()["items"]
        demo02 = next(a for a in after_dtmf2 if a["id"] == "APT-DEMO02")
        self.assertEqual(demo02["confirmation_status"], "reschedule_requested")

        # Manual REST confirm restores confirmed status
        cfm_rest = self.client.post("/api/appointments/APT-DEMO02/confirm")
        self.assertEqual(cfm_rest.status_code, 200)
        self.assertEqual(cfm_rest.json()["confirmation_status"], "confirmed")


if __name__ == "__main__":
    unittest.main()
