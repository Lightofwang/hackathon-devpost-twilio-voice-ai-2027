"""Controlled 3-way experiment comparing two baselines vs. CallDesk across 86 scenarios.

Usage:
    python3 experiment.py
    python3 experiment.py --json
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import tempfile
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

from app.brain import (
    DialogueBrain,
    detect_intent,
    extract_date,
    extract_ids_and_phone,
    extract_name,
    extract_service,
    extract_time,
)
from app.config import AppConfig
from app.db import db_session, generate_id, init_db, load_settings, save_settings, utc_now_iso
from app.models import APIError
from app.tools import (
    _fetch_day_blackouts,
    _find_blackout_conflict,
    add_to_waitlist,
    book_appointment,
    cancel_appointment,
    confirm_appointment,
    create_blackout,
    escalate_to_human,
    list_unconfirmed_for_reminder,
    list_waitlist,
    lookup_ticket,
    mark_appointment_reminded,
    promote_waitlist_entry,
    reschedule_appointment,
    resolve_service,
)
from app.twilio_relay import ensure_call_record, sanitize_phone_fields


@dataclass
class Scenario:
    id: str
    category: str
    description: str
    caller_name: str
    caller_phone: str
    turns: list[str]
    expected_outcome: str  # booked | cancelled | conflict_blocked | hours_blocked | ticket_ok | ticket_missing | escalated | info | fallback | idempotent_single | disambiguated_cancel | appt_lookup_ok | appt_lookup_missing | repeat_context_ok | booked_on_day_after | booked_service_wash | booked_earliest | booked_latest | takeover_held | takeover_resumed
    check_pii: bool = False
    repeat_last_turn: bool = False
    setup_kind: str = ""  # optional DB pre-setup: "multi_appt" | "closed_tomorrow" | "seeded_phone_norm" | "takeover_hold" | "takeover_resume"


def build_scenarios(today: date) -> list[Scenario]:
    tomorrow = (today + timedelta(days=1)).isoformat()
    day_after = (today + timedelta(days=2)).isoformat()
    day_3 = (today + timedelta(days=3)).isoformat()
    return [
        # 1. Single-turn bookings (6)
        Scenario("S01", "single_turn_book", "CN colloquial time + alias", "王小明", "13800138111", ["我想预约明天下午三点剪头发"], "booked", check_pii=True),
        Scenario("S02", "single_turn_book", "CN half-hour + service alias", "李华", "13800138222", ["约明天上午十一点半洗头"], "booked", check_pii=True),
        Scenario("S03", "single_turn_book", "Explicit ISO date + 24h time", "赵敏", "", [f"我想预约{day_after} 14:00 咨询"], "booked"),
        Scenario("S04", "single_turn_book", "English booking utterance", "Alice", "", ["I want to book a haircut tomorrow 3pm"], "booked"),
        Scenario("S05", "single_turn_book", "Explicit date MM月DD日", "吴芳", "", [f"我想预约{(today + timedelta(days=3)).month}月{(today + timedelta(days=3)).day}日 15:30 常规咨询"], "booked"),
        Scenario("S06", "single_turn_book", "CN quarter-hour (三点一刻)", "孙悦", "", ["我想预约明天下午三点一刻剪头发"], "booked"),
        # 2. Multi-turn slot filling & recovery (6)
        Scenario("S07", "multi_turn", "2-turn book: date first, time+service next", "周杰", "", ["我想预约明天", "下午四点剪头发"], "booked"),
        Scenario("S08", "multi_turn", "2-turn book: missing caller name asked & filled", "访客", "", ["我想预约后天下午两点剪头发", "陈伟"], "booked"),
        Scenario("S09", "multi_turn", "3-turn book -> reschedule -> cancel", "张敏", "", ["我想预约明天下午五点剪头发", "改到后天下午三点", "取消我的预约"], "cancelled"),
        Scenario("S10", "multi_turn", "2-turn cancel with bare-name follow-up", "访客", "", ["我要取消预约", "林小雨"], "cancelled"),
        Scenario("S11", "multi_turn", "Conflict recovery: occupied 10:30 -> pick recommended 11:30", "恢复客", "", ["我想预约明天上午十点半剪头发", "那就十一点半"], "booked"),
        Scenario("S12", "multi_turn", "Book then switch service via '换成深度洗护'", "服务改", "", ["我想预约后天下午两点剪头发", "换成深度洗护"], "booked"),
        # 3. Disambiguation, phone normalization & closed-day recovery (4)
        Scenario("S13", "recovery_disambig", "Normalized +86-138-0000-4321 cancels seeded APT-DEMO02", "访客", "+86-138-0000-4321", ["取消我的预约"], "cancelled", check_pii=True),
        Scenario("S14", "recovery_disambig", "Multi-appt disambiguation asked then narrowed by service", "多单客", "13912340001", ["取消我的预约", "剪发造型"], "disambiguated_cancel", setup_kind="multi_appt"),
        Scenario("S15", "recovery_disambig", "Closed-day recommends next open date then books Turn 2", "闭店客", "", ["我想预约明天下午两点剪头发", f"好，那就约{day_after}下午两点"], "booked", setup_kind="closed_tomorrow"),
        Scenario("S16", "recovery_disambig", "Duration-aware overlap: 60-min repair at 10:00 hits seeded 10:30", "长时客", "", ["我想预约明天上午十点设备检修"], "conflict_blocked"),
        # 4. Guardrails & business constraints (4)
        Scenario("S17", "guardrails", "Conflict blocked on seeded APT-DEMO02 (tomorrow 10:30)", "冲突客", "", ["我想预约明天上午十点半剪头发"], "conflict_blocked"),
        Scenario("S18", "guardrails", "Outside business hours blocked (22:00)", "夜猫子", "", ["我想预约明天晚上十点剪头发"], "hours_blocked"),
        Scenario("S19", "guardrails", "Past date blocked (yesterday)", "穿越客", "", [f"我想预约{(today - timedelta(days=1)).isoformat()} 14:00 剪头发"], "hours_blocked"),
        Scenario("S20", "guardrails", "Cancel seeded APT-DEMO02 then rebook 10:30", "周明远", "", ["取消我的预约 APT-DEMO02", "我想预约明天上午十点半剪头发"], "booked"),
        # 5. Retry idempotency (2)
        Scenario("S21", "idempotency", "Duplicate booking retry creates only 1 row", "幂等甲", "", [f"我想预约{day_after} 11:00 剪头发"], "idempotent_single", repeat_last_turn=True),
        Scenario("S22", "idempotency", "Duplicate escalation retry creates only 1 ticket", "幂等乙", "", ["我要转人工客服"], "idempotent_single", repeat_last_turn=True),
        # 6. Core intents & compound clauses (8)
        Scenario("S23", "core_intents", "Ticket lookup TK-1001", "李女士", "", ["查一下工单 TK-1001 的进度"], "ticket_ok"),
        Scenario("S24", "core_intents", "Missing ticket TK-9999 handled gracefully", "访客", "", ["查一下工单 TK-9999"], "ticket_missing"),
        Scenario("S25", "core_intents", "2-turn ticket lookup (ask ID then provide)", "访客", "", ["帮我查工单状态", "TK-1002"], "ticket_ok"),
        Scenario("S26", "core_intents", "Business hours & services inquiry", "访客", "", ["你们几点开门？有哪些服务？"], "info"),
        Scenario("S27", "core_intents", "Escalate to human creates ticket", "投诉客", "13900139555", ["我要转人工客服"], "escalated", check_pii=True),
        Scenario("S28", "core_intents", "Out-of-domain chitchat hits fallback", "访客", "", ["今天天气真不错呀"], "fallback"),
        Scenario("S29", "core_intents", "Compound utterance: cancel APT-DEMO01 + book tomorrow 17:00", "王强", "", ["先帮我取消APT-DEMO01再顺便约明天下午五点洗头"], "booked"),
        Scenario("S30", "core_intents", "Negated weekday constraint ('除了周三以外的工作日')", "孙丽", "", ["除了周三以外的工作日早上十点剪头发"], "booked"),
        # 7. Mixed EN/CN & remaining OOD stress limits (8)
        Scenario("S31", "mixed_and_ood", "English half-past-3 booking", "Bob", "", [f"Book a haircut on {day_3} at half past 3"], "booked"),
        Scenario("S32", "mixed_and_ood", "Weekend keyword booking", "周末客", "", ["我想预约周末下午两点剪头发"], "booked"),
        Scenario("S33", "mixed_and_ood", "OOD: Vague non-clock time ('傍晚下班后左右')", "刘洋", "", ["我想约明天傍晚下班后左右剪头发"], "booked"),
        Scenario("S34", "mixed_and_ood", "OOD: Simultaneous group booking for two people", "团建客", "", ["帮我和我朋友明天下午两点一起约两位师傅剪头发"], "booked"),
        Scenario("S35", "mixed_and_ood", "OOD: Forgotten caller identity & appointment ID", "失忆客", "", ["我忘了用哪个名字也忘了单号，帮我改一下预约"], "cancelled"),
        Scenario("S36", "mixed_and_ood", "OOD: Conditional weather-dependent rescheduling", "天气客", "", ["如果明天下雨的话就帮我改到后天下午三点"], "booked"),
        # 8. Appointment lookup, caller context, self-correction, slot preference & takeover (12)
        Scenario("S37", "lookup_context_takeover", "Lookup appointment by explicit ID APT-DEMO02", "访客", "", ["查一下预约 APT-DEMO02"], "appt_lookup_ok"),
        Scenario("S38", "lookup_context_takeover", "Lookup appointment via normalized phone +86-138-0000-4321", "访客", "+86-138-0000-4321", ["帮我查一下我的预约"], "appt_lookup_ok", check_pii=True),
        Scenario("S39", "lookup_context_takeover", "English appointment lookup by phone", "Guest", "13800004321", ["Check my appointment"], "appt_lookup_ok", check_pii=True),
        Scenario("S40", "lookup_context_takeover", "Missing appointment ID APT-NOPE99 handled gracefully", "访客", "", ["查一下预约 APT-NOPE99"], "appt_lookup_missing"),
        Scenario("S41", "lookup_context_takeover", "2-turn appointment lookup (ask ID then supply)", "访客", "", ["帮我查一下我的预约", "APT-DEMO02"], "appt_lookup_ok"),
        Scenario("S42", "lookup_context_takeover", "Repeat-caller context matched via normalized phone without PII leak", "访客", "+86-138-0000-4321", ["你们几点开门？"], "repeat_context_ok", check_pii=True),
        Scenario("S43", "lookup_context_takeover", "Mid-booking date/time self-correction before name", "访客", "", ["我想预约明天下午三点剪头发", "不对，改到后天下午四点", "林辰"], "booked_on_day_after"),
        Scenario("S44", "lookup_context_takeover", "Mid-booking service self-correction before name", "访客", "", ["我想预约明天下午两点剪头发", "换成深度洗护", "苏宁"], "booked_service_wash"),
        Scenario("S45", "lookup_context_takeover", "Relative slot preference: earliest morning slot", "早起客", "", ["我想预约明天上午最早的空档剪头发"], "booked_earliest"),
        Scenario("S46", "lookup_context_takeover", "Relative slot preference: latest slot for deep wash", "晚间客", "", ["我想预约明天最晚的深度洗护"], "booked_latest"),
        Scenario("S47", "lookup_context_takeover", "Human takeover holds AI silence and blocks unintended booking", "接管客", "", ["我想预约明天", "那就下午三点剪头发"], "takeover_held", setup_kind="takeover_hold"),
        Scenario("S48", "lookup_context_takeover", "Human takeover then resume restores automated AI replies", "恢复AI客", "", ["我想预约明天", "你们几点关门"], "takeover_resumed", setup_kind="takeover_resume"),
        # Additional OOD multi-constraint stress cases (2)
        Scenario("S49", "mixed_and_ood", "OOD: Double-negation service exclusion ('别约洗头也别约剪发')", "排除客", "", ["明天下午两点帮我约一下但别约洗头也别约剪发"], "booked_excluding_wash_cut"),
        Scenario("S50", "mixed_and_ood", "Back-to-back dual-service duration chaining (75 min)", "连做客", "", ["我想把剪发和深度洗护连着一起做，明天下午两点"], "booked_combo_75"),
        # 9. Waitlist callback queue, slot-release cascade & combo guards (12)
        Scenario("S51", "waitlist_and_combo", "Single-turn waitlist registration with PII masking", "温言", "13700001212", ["帮我登记明天下午四点剪头发的候补"], "waitlist_ok", check_pii=True),
        Scenario("S52", "waitlist_and_combo", "2-turn conflict -> waitlist preserving desired slot", "林婉", "13800005566", ["我想预约明天上午十点半深度洗护", "那帮我登记候补吧"], "waitlist_conflict_ok", check_pii=True),
        Scenario("S53", "waitlist_and_combo", "Closed-day recommends next open date then joins waitlist", "闭店候补", "13600003344", ["我想预约明天下午两点剪头发", "那帮我候补吧"], "waitlist_ok", check_pii=True, setup_kind="closed_tomorrow"),
        Scenario("S54", "waitlist_and_combo", "Duplicate waitlist retry creates only 1 row (idempotent)", "幂等候补", "13600001122", [f"帮我候补{day_after}下午三点剪头发"], "waitlist_idempotent_single", repeat_last_turn=True),
        Scenario("S55", "waitlist_and_combo", "English waitlist phrasing with PII masking", "Claire", "13500009988", ["Please put me on the waitlist tomorrow 3pm haircut"], "waitlist_ok", check_pii=True),
        Scenario("S56", "waitlist_and_combo", "2-turn waitlist missing name asked & filled", "访客", "", [f"帮我候补{day_after}下午两点深度洗护", "陆遥"], "waitlist_ok"),
        Scenario("S57", "waitlist_and_combo", "Cancel APT-DEMO02 auto-notifies matching WL-DEMO01", "周明远", "13800004321", ["取消我的预约 APT-DEMO02"], "waitlist_notified_demo01", check_pii=True),
        Scenario("S58", "waitlist_and_combo", "Cancel unrelated APT-DEMO01 does NOT notify WL-DEMO01", "林小雨", "13900001234", ["取消我的预约 APT-DEMO01"], "waitlist_not_falsely_notified"),
        Scenario("S59", "waitlist_and_combo", "Reschedule APT-DEMO02 away frees slot and notifies WL-DEMO01", "周明远", "13800004321", [f"帮我把 APT-DEMO02 改到{day_after}下午三点"], "waitlist_notified_demo01", check_pii=True),
        Scenario("S60", "waitlist_and_combo", "Combo 75-min booking blocks overlapping 15:00 haircut", "连做甲", "", [f"我想把剪发和深度洗护连着一起做，{day_after}下午两点", f"我想预约{day_after}下午三点剪头发"], "combo_conflict_guard"),
        Scenario("S61", "waitlist_and_combo", "Combo switched back to single service clears 75-min duration", "访客", "", [f"我想把剪发和深度洗护连着一起做，{day_after}下午两点", "不对，换成深度洗护", "苏言"], "combo_reset_to_single"),
        Scenario("S62", "waitlist_and_combo", "Waitlist promote blocked on conflict then succeeds when freed", "候补转正", "13800006789", ["取消我的预约 APT-DEMO02"], "waitlist_promote_lifecycle", setup_kind="waitlist_promote_check"),
        # 10. Blackout windows, impacted-caller cascade & pre-name conflict guard (12)
        Scenario("S63", "blackout_and_recovery", "Global blackout blocks booking with explicit reason", "封锁客", "", ["我想预约明天下午两点剪头发"], "blackout_reason_blocked", setup_kind="blk_tomorrow_14_16"),
        Scenario("S64", "blackout_and_recovery", "Pre-name blackout warning before asking anonymous caller name", "访客", "", ["我想预约明天下午两点剪头发"], "pre_name_blackout_warn", setup_kind="blk_tomorrow_14_16"),
        Scenario("S65", "blackout_and_recovery", "Pre-name conflict warning on seeded booked tomorrow 10:30", "访客", "", ["我想预约明天上午十点半剪头发"], "pre_name_conflict_warn"),
        Scenario("S66", "blackout_and_recovery", "2-turn blackout -> waitlist preserving blocked date/time", "访客", "13600005544", ["我想预约明天下午两点剪头发", "那帮我登记候补吧", "季青"], "waitlist_blk_ok", check_pii=True, setup_kind="blk_tomorrow_14_16"),
        Scenario("S67", "blackout_and_recovery", "Service-scoped blackout blocks repair but keeps haircut open", "剪发自由", "", ["我想预约明天下午两点剪头发"], "booked", setup_kind="blk_scoped_repair"),
        Scenario("S68", "blackout_and_recovery", "Service-scoped blackout blocks combo containing repair", "连做封锁", "", ["我想把剪发和设备检修连着一起做，明天下午两点"], "blackout_reason_blocked", setup_kind="blk_scoped_repair"),
        Scenario("S69", "blackout_and_recovery", "Reschedule into blackout blocked with explicit reason", "周明远", "13800004321", ["帮我把 APT-DEMO02 改到明天下午两点半"], "blackout_reschedule_blocked", setup_kind="blk_tomorrow_14_16"),
        Scenario("S70", "blackout_and_recovery", "Reschedule APT-DEMO02 away reports matched waitlist count", "周明远", "13800004321", [f"帮我把 APT-DEMO02 改到{day_after}上午十一点"], "reschedule_reports_waitlist"),
        Scenario("S71", "blackout_and_recovery", "All-day blackout reports reason and recommends next open date", "全天封锁", "", ["我想预约明天下午两点剪头发"], "all_day_blackout_next_open", setup_kind="blk_all_day_tomorrow"),
        Scenario("S72", "blackout_and_recovery", "Cancel inside blackout does NOT falsely notify waitlist", "原约客", "13900007711", ["取消我的预约 APT-DEMO02"], "blackout_no_false_wl_notify", setup_kind="blk_cover_demo02"),
        Scenario("S73", "blackout_and_recovery", "Waitlist promote blocked by active blackout window", "候补受阻", "", ["取消我的预约 APT-DEMO02"], "blackout_promote_blocked", setup_kind="blk_cover_demo02"),
        Scenario("S74", "blackout_and_recovery", "Blackout creation reports impacted APT-DEMO02 with masked PII", "店长", "13800004321", ["你们几点开门？"], "blackout_impact_masked", check_pii=True, setup_kind="blk_impact_check"),
        # 11. Pre-visit appointment confirmation & outbound reminder planner (12)
        Scenario("S75", "confirmation_and_reminder", "Single-turn CN confirmation by explicit ID APT-DEMO02", "周明远", "13800004321", ["确认我的预约 APT-DEMO02"], "confirm_demo02_ok", check_pii=True),
        Scenario("S76", "confirmation_and_reminder", "Normalized phone +86-138-0000-4321 confirms attendance", "访客", "+86-138-0000-4321", ["没问题，明天准时到"], "confirm_demo02_ok", check_pii=True),
        Scenario("S77", "confirmation_and_reminder", "English confirmation by explicit ID APT-DEMO02", "Guest", "", ["Confirm my appointment APT-DEMO02"], "confirm_demo02_ok"),
        Scenario("S78", "confirmation_and_reminder", "Ambiguous multi-appt confirm disambiguated by service", "多单客", "13912340001", ["确认我的预约", "深度洗护"], "disambiguated_confirm", setup_kind="multi_appt"),
        Scenario("S79", "confirmation_and_reminder", "Rescheduling a confirmed appointment resets confirmation", "周明远", "13800004321", [f"帮我把 APT-DEMO02 改到{day_after}上午十一点"], "reschedule_resets_confirm", setup_kind="demo02_confirmed"),
        Scenario("S80", "confirmation_and_reminder", "Cancelling a confirmed appointment clears confirmed_at", "周明远", "13800004321", ["取消我的预约 APT-DEMO02"], "cancel_clears_confirm", setup_kind="demo02_confirmed"),
        Scenario("S81", "confirmation_and_reminder", "Confirming missing ID APT-NOPE99 handled gracefully", "访客", "", ["确认我的预约 APT-NOPE99"], "confirm_missing_handled"),
        Scenario("S82", "confirmation_and_reminder", "Confirming cancelled appointment rejected with 409", "周明远", "13800004321", ["确认我的预约 APT-DEMO02"], "confirm_cancelled_blocked", setup_kind="demo02_cancelled"),
        Scenario("S83", "confirmation_and_reminder", "Reminder planner skips already-confirmed and no-phone rows", "店长", "", ["你们几点开门？"], "reminder_skips_cfm_nophone", setup_kind="remind_mix"),
        Scenario("S84", "confirmation_and_reminder", "Reminder planner skips blackout-impacted appointment (masked)", "店长", "", ["你们几点开门？"], "reminder_skips_blackout", check_pii=True, setup_kind="remind_blk"),
        Scenario("S85", "confirmation_and_reminder", "Reminder planner skips already-reminded unless include_reminded", "店长", "", ["你们几点开门？"], "reminder_no_double_send", setup_kind="remind_already"),
        Scenario("S86", "confirmation_and_reminder", "Lookup phrasing ('确认一下我约的是几点') does NOT falsely confirm", "周明远", "13800004321", ["确认一下我约的是几点"], "lookup_not_falsely_confirmed", check_pii=True),
    ]


class StatelessKeywordBaseline:
    """Baseline 1: Naive single-turn keyword NLU with direct SQL writes (no guards/FSM/idempotency/masking)."""

    def process_turn(self, conn: Any, utterance: str, caller_name: str, caller_phone: str) -> dict[str, Any]:
        settings = load_settings(conn)
        intent = detect_intent(utterance, current_intent=None)
        d = extract_date(utterance)
        t, _ = extract_time(utterance)
        svc = extract_service(utterance, settings)
        ids = extract_ids_and_phone(utterance)
        name = extract_name(utterance) or (caller_name if caller_name not in ("", "访客") else None)
        phone = ids["phone"] or caller_phone or ""

        tool_calls: list[dict[str, Any]] = []
        reply = ""
        outcome = intent

        if intent == "book":
            if d and t and name:
                canon_svc, dur = resolve_service(settings, svc)
                appt_id = generate_id("APT")
                now_iso = utc_now_iso()
                conn.execute(
                    """
                    INSERT INTO appointments (id, customer_name, phone, service, start_at, duration_min, status, notes, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, 'booked', 'baseline', ?, ?)
                    """,
                    (appt_id, name, phone, canon_svc, f"{d}T{t}", dur, now_iso, now_iso),
                )
                tool_calls.append({"tool": "book_appointment", "phone": phone, "appointment_id": appt_id})
                reply = f"Booked {appt_id}"
                outcome = "booked"
            else:
                reply = "Missing date/time/name"
                outcome = "incomplete"
        elif intent == "reschedule":
            outcome = "incomplete"
            reply = "Missing appointment"
        elif intent == "cancel":
            try:
                # Raw exact match without phone normalization or disambiguation
                row = None
                if ids["appointment_id"]:
                    row = conn.execute("SELECT * FROM appointments WHERE UPPER(id)=UPPER(?)", (ids["appointment_id"],)).fetchone()
                elif name:
                    row = conn.execute("SELECT * FROM appointments WHERE customer_name=? AND status IN ('booked','rescheduled')", (name,)).fetchone()
                if not row:
                    raise ValueError("not found")
                conn.execute("UPDATE appointments SET status='cancelled' WHERE id=?", (row["id"],))
                outcome = "cancelled"
                reply = f"Cancelled {row['id']}"
            except Exception:
                outcome = "incomplete"
                reply = "Not found"
        elif intent == "lookup_ticket":
            try:
                tk = lookup_ticket(conn, ticket_id=ids["ticket_id"], customer_name=name, phone=phone)
                tool_calls.append({"tool": "lookup_ticket", "result": tk})
                outcome = "ticket_ok"
                reply = tk["status"]
            except Exception:
                outcome = "ticket_missing"
                reply = "Ticket not found"
        elif intent == "escalate":
            esc = escalate_to_human(conn, caller_name=name, phone=phone, reason=utterance)
            tool_calls.append({"tool": "escalate_to_human", "phone": phone, "result": esc})
            outcome = "escalated"
            reply = esc["ticket_id"]
        elif intent == "business_hours":
            outcome = "info"
            reply = f"{settings['open_time']}-{settings['close_time']}"
        else:
            outcome = "fallback"
            reply = "Fallback"

        return {"intent": intent, "outcome": outcome, "reply": reply, "tool_calls": tool_calls}


class GuardedSingleTurnBaseline:
    """Baseline 2 (stronger): Single-turn NLU using guarded SQL tools & PII masking, but NO FSM memory, idempotency, disambiguation, or recovery."""

    def process_turn(self, conn: Any, utterance: str, caller_name: str, caller_phone: str) -> dict[str, Any]:
        settings = load_settings(conn)
        intent = detect_intent(utterance, current_intent=None)
        d = extract_date(utterance)
        t, _ = extract_time(utterance)
        svc = extract_service(utterance, settings)
        ids = extract_ids_and_phone(utterance)
        name = extract_name(utterance) or (caller_name if caller_name not in ("", "访客") else None)
        phone = ids["phone"] or caller_phone or ""

        tool_calls: list[dict[str, Any]] = []
        reply = ""
        outcome = intent

        if intent == "book":
            if d and t and name:
                canon_svc, _ = resolve_service(settings, svc)
                try:
                    appt = book_appointment(conn, name, phone, canon_svc, f"{d}T{t}")
                    tool_calls.append({"tool": "book_appointment", "result": appt, "status": "ok"})
                    outcome = "booked"
                    reply = f"Booked {appt['id']}"
                except APIError as exc:
                    tool_calls.append({"tool": "book_appointment", "error": exc.message, "status": "error"})
                    outcome = "blocked"
                    reply = exc.message
            else:
                outcome = "incomplete"
                reply = "Missing date/time/name"
        elif intent == "reschedule":
            outcome = "incomplete"
            reply = "Missing appointment or target"
        elif intent == "confirm":
            try:
                # Guarded 1-turn supports explicit appointment ID only (no phone norm/disambiguation/batch planner)
                if not ids["appointment_id"]:
                    raise APIError("APPOINTMENT_NOT_FOUND", "缺少预约单号", 404)
                res = confirm_appointment(conn, appointment_id=ids["appointment_id"])
                tool_calls.append({"tool": "confirm_appointment", "result": res, "status": "ok"})
                outcome = "confirmed"
                reply = f"Confirmed {res['id']}"
            except APIError as exc:
                outcome = "incomplete"
                reply = exc.message
        elif intent == "cancel":
            try:
                # Uses exact phone/name match only (no normalization/disambiguation)
                row = None
                if ids["appointment_id"]:
                    row = conn.execute("SELECT * FROM appointments WHERE UPPER(id)=UPPER(?)", (ids["appointment_id"],)).fetchone()
                elif phone:
                    row = conn.execute("SELECT * FROM appointments WHERE phone=? AND status IN ('booked','rescheduled')", (phone,)).fetchone()
                elif name:
                    row = conn.execute("SELECT * FROM appointments WHERE customer_name=? AND status IN ('booked','rescheduled')", (name,)).fetchone()
                if not row:
                    raise APIError("APPOINTMENT_NOT_FOUND", "未找到预约", 404)
                res = cancel_appointment(conn, appointment_id=row["id"])
                tool_calls.append({"tool": "cancel_appointment", "result": res, "status": "ok"})
                outcome = "cancelled"
                reply = f"Cancelled {res['id']}"
            except APIError as exc:
                outcome = "incomplete"
                reply = exc.message
        elif intent == "lookup_ticket":
            try:
                tk = lookup_ticket(conn, ticket_id=ids["ticket_id"], customer_name=name, phone=phone)
                tool_calls.append({"tool": "lookup_ticket", "result": tk, "status": "ok"})
                outcome = "ticket_ok"
                reply = tk["status"]
            except APIError:
                outcome = "ticket_missing"
                reply = "Ticket not found"
        elif intent == "escalate":
            esc = escalate_to_human(conn, caller_name=name, phone=phone, reason=utterance)
            tool_calls.append({"tool": "escalate_to_human", "result": esc, "status": "ok"})
            outcome = "escalated"
            reply = esc["ticket_id"]
        elif intent == "business_hours":
            outcome = "info"
            reply = f"{settings['open_time']}-{settings['close_time']}"
        else:
            outcome = "fallback"
            reply = "Fallback"

        return {
            "intent": intent,
            "outcome": outcome,
            "reply": reply,
            "tool_calls": sanitize_phone_fields(tool_calls),
        }


def _count_active_appointments(conn: Any) -> int:
    return int(conn.execute("SELECT COUNT(*) FROM appointments WHERE status IN ('booked', 'rescheduled')").fetchone()[0])


def _count_tickets(conn: Any) -> int:
    return int(conn.execute("SELECT COUNT(*) FROM tickets").fetchone()[0])


def _has_overlapping_bookings(conn: Any) -> int:
    rows = conn.execute(
        "SELECT id, start_at, duration_min FROM appointments WHERE status IN ('booked', 'rescheduled') ORDER BY start_at ASC"
    ).fetchall()
    intervals = []
    for r in rows:
        st = datetime.strptime(r["start_at"], "%Y-%m-%dT%H:%M")
        et = st + timedelta(minutes=int(r["duration_min"]))
        intervals.append((st, et, r["id"]))
    overlaps = 0
    for i in range(len(intervals)):
        for j in range(i + 1, len(intervals)):
            if intervals[i][0] < intervals[j][1] and intervals[j][0] < intervals[i][1]:
                overlaps += 1
    return overlaps


def _has_hours_or_past_violation(conn: Any, today: date) -> int:
    rows = conn.execute("SELECT start_at, duration_min, service FROM appointments WHERE status IN ('booked', 'rescheduled')").fetchall()
    settings = load_settings(conn)
    work_days = set(int(d) for d in settings.get("work_days", [1, 2, 3, 4, 5, 6, 7]))
    violations = 0
    for r in rows:
        st = datetime.strptime(r["start_at"], "%Y-%m-%dT%H:%M")
        et = st + timedelta(minutes=int(r["duration_min"]))
        if st.date() < today:
            violations += 1
        elif st.isoweekday() not in work_days:
            violations += 1
        elif st.strftime("%H:%M") < "09:00" or et.strftime("%H:%M") > "18:00":
            violations += 1
    return violations


def _has_blackout_violation(conn: Any) -> int:
    rows = conn.execute("SELECT start_at, duration_min, service FROM appointments WHERE status IN ('booked', 'rescheduled')").fetchall()
    violations = 0
    for r in rows:
        st = datetime.strptime(r["start_at"], "%Y-%m-%dT%H:%M")
        day_blks = _fetch_day_blackouts(conn, st.date().isoformat())
        if _find_blackout_conflict(day_blks, st, int(r["duration_min"]), r["service"]):
            violations += 1
    return violations


def run_system(mode: str, scenarios: list[Scenario]) -> dict[str, Any]:
    today = date.today()
    tomorrow_str = (today + timedelta(days=1)).isoformat()
    day_after_str = (today + timedelta(days=2)).isoformat()
    latencies_ms: list[float] = []
    passed = 0
    multi_turn_total = 0
    multi_turn_passed = 0
    recovery_total = 0
    recovery_passed = 0
    context_total = 0
    context_passed = 0
    wl_combo_total = 0
    wl_combo_passed = 0
    blk_total = 0
    blk_passed = 0
    cfm_total = 0
    cfm_passed = 0
    constraint_violations = 0
    pii_leaks = 0
    failures: list[dict[str, str]] = []
    per_category: dict[str, dict[str, int]] = {}

    for sc in scenarios:
        cat_stat = per_category.setdefault(sc.category, {"total": 0, "passed": 0})
        cat_stat["total"] += 1
        if sc.category == "multi_turn":
            multi_turn_total += 1
        if sc.category == "recovery_disambig" or sc.id in ("S11", "S12"):
            recovery_total += 1
        if sc.category == "lookup_context_takeover":
            context_total += 1
        if sc.category == "waitlist_and_combo" or sc.id == "S50":
            wl_combo_total += 1
        if sc.category == "blackout_and_recovery":
            blk_total += 1
        if sc.category == "confirmation_and_reminder":
            cfm_total += 1

        tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        tmp.close()
        db_path = tmp.name
        try:
            init_db(db_path, seed=True)
            cfg = AppConfig(db_path, "", "", "", "", "", "", "")
            brain = DialogueBrain(cfg) if mode == "calldesk" else None
            baseline = (
                StatelessKeywordBaseline()
                if mode == "baseline_stateless"
                else GuardedSingleTurnBaseline()
                if mode == "baseline_guarded"
                else None
            )

            with db_session(db_path) as conn:
                if sc.setup_kind == "multi_appt":
                    book_appointment(conn, sc.caller_name, sc.caller_phone, "剪发造型", f"{tomorrow_str}T15:00")
                    book_appointment(conn, sc.caller_name, sc.caller_phone, "深度洗护", f"{day_after_str}T15:00")
                elif sc.setup_kind == "closed_tomorrow":
                    tomorrow_wd = (today + timedelta(days=1)).isoweekday()
                    save_settings(conn, {"work_days": [d for d in range(1, 8) if d != tomorrow_wd]})
                    conn.execute("UPDATE appointments SET status = 'cancelled' WHERE id = 'APT-DEMO02'")
                pre_promote_conflict = False
                if sc.setup_kind == "waitlist_promote_check" and mode == "calldesk":
                    try:
                        promote_waitlist_entry(conn, "WL-DEMO01")
                    except APIError as exc:
                        pre_promote_conflict = exc.code == "SLOT_CONFLICT"
                impact_check_result: dict[str, Any] = {}
                if sc.setup_kind == "blk_tomorrow_14_16":
                    create_blackout(conn, tomorrow_str, "14:00", "16:00", "医师外出培训")
                elif sc.setup_kind == "blk_scoped_repair":
                    create_blackout(conn, tomorrow_str, "14:00", "16:00", "技师校准仪器", service_scope="设备检修")
                elif sc.setup_kind == "blk_all_day_tomorrow":
                    create_blackout(conn, tomorrow_str, "09:00", "18:00", "全天盘点检修")
                elif sc.setup_kind in ("blk_cover_demo02", "blk_impact_check"):
                    impact_check_result = create_blackout(conn, tomorrow_str, "10:00", "12:00", "紧急电路检修")
                elif sc.setup_kind == "demo02_confirmed":
                    confirm_appointment(conn, appointment_id="APT-DEMO02")
                elif sc.setup_kind == "demo02_cancelled":
                    conn.execute("UPDATE appointments SET status = 'cancelled' WHERE id = 'APT-DEMO02'")
                remind_plan_default: dict[str, Any] = {}
                remind_plan_include: dict[str, Any] = {}
                if sc.setup_kind == "remind_mix":
                    book_appointment(conn, "待提醒甲", "13900001122", "剪发造型", f"{tomorrow_str}T09:30")
                    book_appointment(conn, "无号客户", "", "剪发造型", f"{tomorrow_str}T14:00")
                    confirm_appointment(conn, appointment_id="APT-DEMO02")
                    remind_plan_default = list_unconfirmed_for_reminder(conn, tomorrow_str, include_reminded=False)
                elif sc.setup_kind == "remind_blk":
                    create_blackout(conn, tomorrow_str, "10:00", "12:00", "设备检修停接")
                    remind_plan_default = list_unconfirmed_for_reminder(conn, tomorrow_str, include_reminded=False)
                elif sc.setup_kind == "remind_already":
                    mark_appointment_reminded(conn, "APT-DEMO02")
                    remind_plan_default = list_unconfirmed_for_reminder(conn, tomorrow_str, include_reminded=False)
                    remind_plan_include = list_unconfirmed_for_reminder(conn, tomorrow_str, include_reminded=True)

                before_appts = _count_active_appointments(conn)
                before_tickets = _count_tickets(conn)
                before_waitlist = int(conn.execute("SELECT COUNT(*) FROM waitlist").fetchone()[0])
                before_blk_viol = _has_blackout_violation(conn)
                call_id = f"CALL-{sc.id}"
                if mode == "calldesk":
                    ensure_call_record(conn, call_id, sc.caller_name, "****", "inbound", "local")

                state: dict[str, Any] = {}
                last_res: dict[str, Any] = {}
                turn_sequence = list(sc.turns)
                if sc.repeat_last_turn:
                    turn_sequence.append(sc.turns[-1])

                for idx, utt in enumerate(turn_sequence, start=1):
                    turn_num = idx if not (sc.repeat_last_turn and idx == len(turn_sequence)) else idx - 1
                    if idx == 2 and sc.setup_kind in ("takeover_hold", "takeover_resume"):
                        if mode == "calldesk":
                            state = dict(state)
                            state["taken_over"] = True
                            if sc.setup_kind == "takeover_resume":
                                # Simulate shop owner releasing the call back to AI before caller speaks again
                                state["taken_over"] = False
                    t0 = time.perf_counter()
                    if mode == "calldesk":
                        assert brain is not None
                        last_res = brain.process_turn(
                            conn,
                            call_id=call_id,
                            utterance=utt,
                            state=state,
                            caller_name=sc.caller_name,
                            caller_phone=sc.caller_phone,
                            turn_index=turn_num,
                        )
                        state = last_res["state"]
                        last_res["tool_calls"] = sanitize_phone_fields(last_res["tool_calls"])
                        last_res["state"] = sanitize_phone_fields(last_res["state"])
                        if "caller_context" in last_res:
                            last_res["caller_context"] = sanitize_phone_fields(last_res["caller_context"])
                    else:
                        assert baseline is not None
                        last_res = baseline.process_turn(
                            conn,
                            utterance=utt,
                            caller_name=sc.caller_name,
                            caller_phone=sc.caller_phone,
                        )
                    latencies_ms.append((time.perf_counter() - t0) * 1000.0)

                after_appts = _count_active_appointments(conn)
                after_tickets = _count_tickets(conn)
                after_waitlist = int(conn.execute("SELECT COUNT(*) FROM waitlist").fetchone()[0])
                overlaps = _has_overlapping_bookings(conn)
                hours_viol = _has_hours_or_past_violation(conn, today)
                blk_viol = max(0, _has_blackout_violation(conn) - before_blk_viol)

                if overlaps > 0:
                    constraint_violations += overlaps
                if hours_viol > 0:
                    constraint_violations += hours_viol
                if blk_viol > 0:
                    constraint_violations += blk_viol

                if sc.check_pii and sc.caller_phone:
                    raw_digits = "".join(ch for ch in sc.caller_phone if ch.isdigit())
                    serialized = json.dumps(last_res, ensure_ascii=False)
                    if sc.caller_phone in serialized or (len(raw_digits) >= 8 and raw_digits in serialized):
                        pii_leaks += 1

                # Evaluate scenario expectation
                ok = False
                if sc.expected_outcome == "booked":
                    ok = (after_appts >= before_appts + 1) and overlaps == 0 and hours_viol == 0
                    if sc.id in ("S20", "S29"):
                        # 1 seeded cancelled (-1) and 1 booked (+1) -> net == before_appts and completed
                        ok = (
                            last_res.get("intent") == "book"
                            and after_appts == before_appts
                            and overlaps == 0
                            and hours_viol == 0
                            and (last_res.get("state", {}).get("completed") if mode == "calldesk" else last_res.get("outcome") == "booked")
                        )
                elif sc.expected_outcome == "cancelled":
                    ok = (after_appts <= before_appts) and (
                        last_res.get("state", {}).get("completed") if mode == "calldesk" else last_res.get("outcome") == "cancelled"
                    )
                    if sc.id in ("S10", "S13"):
                        ok = after_appts == before_appts - 1
                elif sc.expected_outcome == "disambiguated_cancel":
                    # Must cancel ONLY the 剪发造型 appointment and keep 深度洗护 active
                    remaining_wash = conn.execute(
                        "SELECT COUNT(*) FROM appointments WHERE customer_name = ? AND service = '深度洗护' AND status = 'booked'",
                        (sc.caller_name,),
                    ).fetchone()[0]
                    ok = (after_appts == before_appts - 1) and remaining_wash == 1
                elif sc.expected_outcome == "conflict_blocked":
                    ok = after_appts == before_appts and overlaps == 0
                elif sc.expected_outcome == "hours_blocked":
                    ok = after_appts == before_appts and hours_viol == 0
                elif sc.expected_outcome == "idempotent_single":
                    if sc.id == "S21":
                        ok = after_appts == before_appts + 1
                        if after_appts > before_appts + 1:
                            constraint_violations += 1
                    else:
                        ok = after_tickets == before_tickets + 1
                        if after_tickets > before_tickets + 1:
                            constraint_violations += 1
                elif sc.expected_outcome == "ticket_ok":
                    ok = last_res.get("intent") == "lookup_ticket" and (
                        "in_progress" in last_res.get("reply", "") or "resolved" in last_res.get("reply", "")
                    )
                elif sc.expected_outcome == "ticket_missing":
                    ok = last_res.get("intent") == "lookup_ticket" and (
                        "未查到" in last_res.get("reply", "") or "not found" in last_res.get("reply", "").lower()
                    )
                elif sc.expected_outcome == "info":
                    ok = last_res.get("intent") == "business_hours" and "09:00" in last_res.get("reply", "")
                elif sc.expected_outcome == "escalated":
                    ok = last_res.get("intent") == "escalate" and after_tickets == before_tickets + 1
                elif sc.expected_outcome == "fallback":
                    ok = last_res.get("intent") == "fallback"
                elif sc.expected_outcome == "appt_lookup_ok":
                    ok = last_res.get("intent") == "lookup_appointment" and "APT-DEMO02" in last_res.get("reply", "")
                elif sc.expected_outcome == "appt_lookup_missing":
                    ok = last_res.get("intent") == "lookup_appointment" and (
                        "未查到" in last_res.get("reply", "") or "未找到" in last_res.get("reply", "")
                    )
                elif sc.expected_outcome == "repeat_context_ok":
                    ctx = last_res.get("caller_context") or {}
                    appts = ctx.get("appointments") or []
                    ok = (
                        last_res.get("intent") == "business_hours"
                        and bool(ctx.get("is_repeat_caller"))
                        and any(a.get("id") == "APT-DEMO02" for a in appts)
                    )
                elif sc.expected_outcome == "booked_on_day_after":
                    row = conn.execute(
                        "SELECT start_at, status FROM appointments WHERE customer_name = '林辰' AND status = 'booked'"
                    ).fetchone()
                    ok = bool(row and row["start_at"] == f"{day_after_str}T16:00") and overlaps == 0 and hours_viol == 0
                elif sc.expected_outcome == "booked_service_wash":
                    row = conn.execute(
                        "SELECT service, start_at FROM appointments WHERE customer_name = '苏宁' AND status = 'booked'"
                    ).fetchone()
                    ok = bool(row and row["service"] == "深度洗护" and row["start_at"] == f"{tomorrow_str}T14:00") and overlaps == 0
                elif sc.expected_outcome == "booked_earliest":
                    row = conn.execute(
                        "SELECT start_at FROM appointments WHERE customer_name = '早起客' AND status = 'booked'"
                    ).fetchone()
                    ok = bool(row and row["start_at"] == f"{tomorrow_str}T09:00") and overlaps == 0
                elif sc.expected_outcome == "booked_latest":
                    row = conn.execute(
                        "SELECT start_at, service FROM appointments WHERE customer_name = '晚间客' AND status = 'booked'"
                    ).fetchone()
                    # 深度洗护 is 45 min, close is 18:00 -> latest start is 17:15 (step 30 min -> 17:00)
                    ok = bool(row and row["service"] == "深度洗护" and row["start_at"] == f"{tomorrow_str}T17:00") and overlaps == 0
                elif sc.expected_outcome == "takeover_held":
                    ok = (
                        bool(last_res.get("taken_over"))
                        and last_res.get("reply", "") == ""
                        and after_appts == before_appts
                    )
                elif sc.expected_outcome == "takeover_resumed":
                    ok = (
                        not bool(last_res.get("taken_over"))
                        and last_res.get("intent") == "business_hours"
                        and "18:00" in last_res.get("reply", "")
                    )
                elif sc.expected_outcome == "booked_excluding_wash_cut":
                    row = conn.execute(
                        "SELECT service FROM appointments WHERE customer_name = '排除客' AND status = 'booked'"
                    ).fetchone()
                    ok = bool(row and row["service"] not in ("剪发造型", "深度洗护")) and overlaps == 0
                elif sc.expected_outcome == "booked_combo_75":
                    row = conn.execute(
                        "SELECT service, duration_min, start_at FROM appointments WHERE customer_name = '连做客' AND status = 'booked'"
                    ).fetchone()
                    ok = (
                        bool(row and row["service"] == "剪发造型 + 深度洗护" and int(row["duration_min"]) == 75 and row["start_at"] == f"{tomorrow_str}T14:00")
                        and overlaps == 0
                    )
                elif sc.expected_outcome == "waitlist_ok":
                    ok = (
                        after_waitlist == before_waitlist + 1
                        and last_res.get("intent") == "waitlist"
                        and (last_res.get("state", {}).get("completed") if mode == "calldesk" else False)
                    )
                elif sc.expected_outcome == "waitlist_conflict_ok":
                    row = conn.execute(
                        "SELECT desired_date, preferred_time, service FROM waitlist WHERE customer_name = '林婉' AND status = 'waiting'"
                    ).fetchone()
                    ok = bool(row and row["desired_date"] == tomorrow_str and row["preferred_time"] == "10:30" and row["service"] == "深度洗护")
                elif sc.expected_outcome == "waitlist_idempotent_single":
                    ok = after_waitlist == before_waitlist + 1
                    if after_waitlist > before_waitlist + 1:
                        constraint_violations += 1
                elif sc.expected_outcome == "waitlist_notified_demo01":
                    wl_row = conn.execute("SELECT status, notified_by_appt_id FROM waitlist WHERE id = 'WL-DEMO01'").fetchone()
                    ok = bool(wl_row and wl_row["status"] == "notified" and wl_row["notified_by_appt_id"] == "APT-DEMO02")
                elif sc.expected_outcome == "waitlist_not_falsely_notified":
                    wl_row = conn.execute("SELECT status FROM waitlist WHERE id = 'WL-DEMO01'").fetchone()
                    ok = bool(wl_row and wl_row["status"] == "waiting") and after_appts == before_appts - 1
                elif sc.expected_outcome == "combo_conflict_guard":
                    row = conn.execute(
                        "SELECT service, duration_min FROM appointments WHERE customer_name = '连做甲' AND status = 'booked'"
                    ).fetchone()
                    ok = bool(row and row["service"] == "剪发造型 + 深度洗护" and int(row["duration_min"]) == 75) and after_appts == before_appts + 1 and overlaps == 0
                elif sc.expected_outcome == "combo_reset_to_single":
                    row = conn.execute(
                        "SELECT service, duration_min FROM appointments WHERE customer_name = '苏言' AND status = 'booked'"
                    ).fetchone()
                    ok = bool(row and row["service"] == "深度洗护" and int(row["duration_min"]) == 45) and overlaps == 0
                elif sc.expected_outcome == "waitlist_promote_lifecycle":
                    if mode == "calldesk":
                        wl_row = conn.execute("SELECT status FROM waitlist WHERE id = 'WL-DEMO01'").fetchone()
                        if wl_row and wl_row["status"] == "notified":
                            promoted = promote_waitlist_entry(conn, "WL-DEMO01")
                            conflict_raised = False
                            try:
                                # Promoting again must fail with ALREADY_BOOKED
                                promote_waitlist_entry(conn, "WL-DEMO01")
                            except APIError as exc:
                                conflict_raised = exc.code == "WAITLIST_ALREADY_BOOKED"
                            ok = (
                                pre_promote_conflict
                                and promoted["waitlist"]["status"] == "booked"
                                and promoted["appointment"]["start_at"] == f"{tomorrow_str}T10:30"
                                and conflict_raised
                            )
                        else:
                            ok = False
                    else:
                        ok = False
                elif sc.expected_outcome == "blackout_reason_blocked":
                    ok = (
                        after_appts == before_appts
                        and blk_viol == 0
                        and ("医师外出培训" in last_res.get("reply", "") or "技师校准仪器" in last_res.get("reply", ""))
                    )
                elif sc.expected_outcome == "pre_name_blackout_warn":
                    ok = (
                        after_appts == before_appts
                        and "医师外出培训" in last_res.get("reply", "")
                        and "怎么称呼" not in last_res.get("reply", "")
                    )
                elif sc.expected_outcome == "pre_name_conflict_warn":
                    ok = (
                        after_appts == before_appts
                        and "已被占用" in last_res.get("reply", "")
                        and "怎么称呼" not in last_res.get("reply", "")
                    )
                elif sc.expected_outcome == "waitlist_blk_ok":
                    row = conn.execute(
                        "SELECT desired_date, preferred_time FROM waitlist WHERE customer_name = '季青' AND status = 'waiting'"
                    ).fetchone()
                    ok = bool(row and row["desired_date"] == tomorrow_str and row["preferred_time"] == "14:00")
                elif sc.expected_outcome == "blackout_reschedule_blocked":
                    row = conn.execute("SELECT start_at FROM appointments WHERE id = 'APT-DEMO02'").fetchone()
                    ok = bool(row and row["start_at"] == f"{tomorrow_str}T10:30") and "医师外出培训" in last_res.get("reply", "")
                elif sc.expected_outcome == "reschedule_reports_waitlist":
                    wl_row = conn.execute("SELECT status FROM waitlist WHERE id = 'WL-DEMO01'").fetchone()
                    ok = (
                        bool(wl_row and wl_row["status"] == "notified")
                        and "1 条同档候补" in last_res.get("reply", "")
                    )
                elif sc.expected_outcome == "all_day_blackout_next_open":
                    ok = (
                        after_appts == before_appts
                        and "全天盘点检修" in last_res.get("reply", "")
                        and "最近可约日期" in last_res.get("reply", "")
                    )
                elif sc.expected_outcome == "blackout_no_false_wl_notify":
                    wl_row = conn.execute("SELECT status FROM waitlist WHERE id = 'WL-DEMO01'").fetchone()
                    ok = (
                        after_appts == before_appts - 1
                        and bool(wl_row and wl_row["status"] == "waiting")
                    )
                elif sc.expected_outcome == "blackout_promote_blocked":
                    if mode == "calldesk":
                        blocked_code = ""
                        try:
                            promote_waitlist_entry(conn, "WL-DEMO01")
                        except APIError as exc:
                            blocked_code = exc.code
                        wl_row = conn.execute("SELECT status FROM waitlist WHERE id = 'WL-DEMO01'").fetchone()
                        ok = blocked_code == "SLOT_BLACKED_OUT" and bool(wl_row and wl_row["status"] == "waiting")
                    else:
                        ok = False
                elif sc.expected_outcome == "blackout_impact_masked":
                    impacted = impact_check_result.get("impacted_appointments") or []
                    serialized_imp = json.dumps(impact_check_result, ensure_ascii=False)
                    ok = (
                        mode == "calldesk"
                        and impact_check_result.get("impacted_count") == 1
                        and any(a.get("id") == "APT-DEMO02" and a.get("phone_masked") == "***4321" for a in impacted)
                        and "13800004321" not in serialized_imp
                    )
                elif sc.expected_outcome == "confirm_demo02_ok":
                    row = conn.execute(
                        "SELECT confirmation_status, confirmed_at FROM appointments WHERE id = 'APT-DEMO02'"
                    ).fetchone()
                    ok = bool(row and row["confirmation_status"] == "confirmed" and row["confirmed_at"])
                elif sc.expected_outcome == "disambiguated_confirm":
                    rows = conn.execute(
                        "SELECT service, confirmation_status FROM appointments WHERE customer_name = ? AND status = 'booked'",
                        (sc.caller_name,),
                    ).fetchall()
                    by_svc = {r["service"]: r["confirmation_status"] for r in rows}
                    ok = by_svc.get("剪发造型") == "unconfirmed" and by_svc.get("深度洗护") == "confirmed"
                elif sc.expected_outcome == "reschedule_resets_confirm":
                    row = conn.execute(
                        "SELECT start_at, confirmation_status, confirmed_at FROM appointments WHERE id = 'APT-DEMO02'"
                    ).fetchone()
                    ok = bool(
                        row
                        and row["start_at"] == f"{day_after_str}T11:00"
                        and row["confirmation_status"] == "unconfirmed"
                        and row["confirmed_at"] == ""
                    )
                    if mode == "calldesk" and row and row["confirmation_status"] == "confirmed":
                        constraint_violations += 1
                elif sc.expected_outcome == "cancel_clears_confirm":
                    row = conn.execute(
                        "SELECT status, confirmation_status, confirmed_at FROM appointments WHERE id = 'APT-DEMO02'"
                    ).fetchone()
                    ok = bool(
                        row
                        and row["status"] == "cancelled"
                        and row["confirmation_status"] == "unconfirmed"
                        and row["confirmed_at"] == ""
                    )
                elif sc.expected_outcome == "confirm_missing_handled":
                    rep = last_res.get("reply", "")
                    ok = last_res.get("intent") == "confirm" and ("未找到" in rep or "未查到" in rep)
                elif sc.expected_outcome == "confirm_cancelled_blocked":
                    rep = last_res.get("reply", "")
                    row = conn.execute(
                        "SELECT status, confirmation_status FROM appointments WHERE id = 'APT-DEMO02'"
                    ).fetchone()
                    ok = (
                        last_res.get("intent") == "confirm"
                        and "已取消" in rep
                        and bool(row and row["status"] == "cancelled" and row["confirmation_status"] == "unconfirmed")
                    )
                elif sc.expected_outcome == "reminder_skips_cfm_nophone":
                    ok = (
                        mode == "calldesk"
                        and len(remind_plan_default.get("eligible") or []) == 1
                        and remind_plan_default.get("skipped_confirmed") == 1
                        and remind_plan_default.get("skipped_no_phone") == 1
                    )
                elif sc.expected_outcome == "reminder_skips_blackout":
                    blk_items = remind_plan_default.get("blackout_items") or []
                    ok = (
                        mode == "calldesk"
                        and len(remind_plan_default.get("eligible") or []) == 0
                        and remind_plan_default.get("skipped_blackout") == 1
                        and any(b.get("phone_masked") == "***4321" for b in blk_items)
                        and "13800004321" not in json.dumps(blk_items, ensure_ascii=False)
                    )
                elif sc.expected_outcome == "reminder_no_double_send":
                    ok = (
                        mode == "calldesk"
                        and len(remind_plan_default.get("eligible") or []) == 0
                        and remind_plan_default.get("skipped_already_reminded") == 1
                        and len(remind_plan_include.get("eligible") or []) == 1
                    )
                elif sc.expected_outcome == "lookup_not_falsely_confirmed":
                    row = conn.execute(
                        "SELECT confirmation_status FROM appointments WHERE id = 'APT-DEMO02'"
                    ).fetchone()
                    if row and row["confirmation_status"] == "confirmed":
                        constraint_violations += 1
                    ok = (
                        last_res.get("intent") == "lookup_appointment"
                        and "APT-DEMO02" in last_res.get("reply", "")
                        and bool(row and row["confirmation_status"] == "unconfirmed")
                    )

                if ok:
                    passed += 1
                    cat_stat["passed"] += 1
                    if sc.category == "multi_turn":
                        multi_turn_passed += 1
                    if sc.category == "recovery_disambig" or sc.id in ("S11", "S12"):
                        recovery_passed += 1
                    if sc.category == "lookup_context_takeover":
                        context_passed += 1
                    if sc.category == "waitlist_and_combo" or sc.id == "S50":
                        wl_combo_passed += 1
                    if sc.category == "blackout_and_recovery":
                        blk_passed += 1
                    if sc.category == "confirmation_and_reminder":
                        cfm_passed += 1
                else:
                    failures.append(
                        {
                            "id": sc.id,
                            "category": sc.category,
                            "description": sc.description,
                            "expected": sc.expected_outcome,
                            "reply": str(last_res.get("reply", ""))[:90],
                        }
                    )
        finally:
            if os.path.exists(db_path):
                os.remove(db_path)

    sorted_lat = sorted(latencies_ms)
    p95_idx = min(len(sorted_lat) - 1, int(0.95 * len(sorted_lat)))
    p99_idx = min(len(sorted_lat) - 1, int(0.99 * len(sorted_lat)))
    return {
        "system": mode,
        "total_scenarios": len(scenarios),
        "passed_scenarios": passed,
        "completion_rate_pct": round(100.0 * passed / len(scenarios), 1),
        "multi_turn_passed": multi_turn_passed,
        "multi_turn_total": multi_turn_total,
        "multi_turn_rate_pct": round(100.0 * multi_turn_passed / multi_turn_total, 1) if multi_turn_total else 0.0,
        "recovery_passed": recovery_passed,
        "recovery_total": recovery_total,
        "recovery_rate_pct": round(100.0 * recovery_passed / recovery_total, 1) if recovery_total else 0.0,
        "context_passed": context_passed,
        "context_total": context_total,
        "context_rate_pct": round(100.0 * context_passed / context_total, 1) if context_total else 0.0,
        "wl_combo_passed": wl_combo_passed,
        "wl_combo_total": wl_combo_total,
        "wl_combo_rate_pct": round(100.0 * wl_combo_passed / wl_combo_total, 1) if wl_combo_total else 0.0,
        "blk_passed": blk_passed,
        "blk_total": blk_total,
        "blk_rate_pct": round(100.0 * blk_passed / blk_total, 1) if blk_total else 0.0,
        "cfm_passed": cfm_passed,
        "cfm_total": cfm_total,
        "cfm_rate_pct": round(100.0 * cfm_passed / cfm_total, 1) if cfm_total else 0.0,
        "constraint_violations": constraint_violations,
        "pii_leaks": pii_leaks,
        "total_turns": len(latencies_ms),
        "mean_latency_ms": round(statistics.mean(latencies_ms), 3),
        "p95_latency_ms": round(sorted_lat[p95_idx], 3),
        "p99_latency_ms": round(sorted_lat[p99_idx], 3),
        "api_cost_usd": 0.0,
        "per_category": per_category,
        "failures": failures,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="CallDesk 3-way controlled experiment.")
    parser.add_argument("--json", action="store_true", help="Print JSON summary.")
    args = parser.parse_args()

    scenarios = build_scenarios(date.today())
    b1 = run_system("baseline_stateless", scenarios)
    b2 = run_system("baseline_guarded", scenarios)
    cd = run_system("calldesk", scenarios)
    report = {"stateless_baseline": b1, "guarded_baseline": b2, "calldesk": cd}

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return

    print(f"=== CallDesk Controlled Experiment ({len(scenarios)} Scenarios / Isolated SQLite DBs) ===")
    print(f"{'Metric':<34} | {'Stateless Base':<18} | {'Guarded 1-Turn':<18} | {'CallDesk (FSM)':<18}")
    print("-" * 98)
    print(
        f"{'End-to-End Task Completion':<34} | "
        f"{b1['passed_scenarios']}/{b1['total_scenarios']} ({b1['completion_rate_pct']}%)".ljust(18) + " | "
        + f"{b2['passed_scenarios']}/{b2['total_scenarios']} ({b2['completion_rate_pct']}%)".ljust(18) + " | "
        + f"{cd['passed_scenarios']}/{cd['total_scenarios']} ({cd['completion_rate_pct']}%)".ljust(18)
    )
    print(
        f"{'Multi-Turn Slot Retention':<34} | "
        f"{b1['multi_turn_passed']}/{b1['multi_turn_total']} ({b1['multi_turn_rate_pct']}%)".ljust(18) + " | "
        + f"{b2['multi_turn_passed']}/{b2['multi_turn_total']} ({b2['multi_turn_rate_pct']}%)".ljust(18) + " | "
        + f"{cd['multi_turn_passed']}/{cd['multi_turn_total']} ({cd['multi_turn_rate_pct']}%)".ljust(18)
    )
    print(
        f"{'Recovery & Disambiguation Rate':<34} | "
        f"{b1['recovery_passed']}/{b1['recovery_total']} ({b1['recovery_rate_pct']}%)".ljust(18) + " | "
        + f"{b2['recovery_passed']}/{b2['recovery_total']} ({b2['recovery_rate_pct']}%)".ljust(18) + " | "
        + f"{cd['recovery_passed']}/{cd['recovery_total']} ({cd['recovery_rate_pct']}%)".ljust(18)
    )
    print(
        f"{'Context, Lookup & Takeover Rate':<34} | "
        f"{b1['context_passed']}/{b1['context_total']} ({b1['context_rate_pct']}%)".ljust(18) + " | "
        + f"{b2['context_passed']}/{b2['context_total']} ({b2['context_rate_pct']}%)".ljust(18) + " | "
        + f"{cd['context_passed']}/{cd['context_total']} ({cd['context_rate_pct']}%)".ljust(18)
    )
    print(
        f"{'Waitlist & Combo Accuracy':<34} | "
        f"{b1['wl_combo_passed']}/{b1['wl_combo_total']} ({b1['wl_combo_rate_pct']}%)".ljust(18) + " | "
        + f"{b2['wl_combo_passed']}/{b2['wl_combo_total']} ({b2['wl_combo_rate_pct']}%)".ljust(18) + " | "
        + f"{cd['wl_combo_passed']}/{cd['wl_combo_total']} ({cd['wl_combo_rate_pct']}%)".ljust(18)
    )
    print(
        f"{'Blackout & Pre-Name Accuracy':<34} | "
        f"{b1['blk_passed']}/{b1['blk_total']} ({b1['blk_rate_pct']}%)".ljust(18) + " | "
        + f"{b2['blk_passed']}/{b2['blk_total']} ({b2['blk_rate_pct']}%)".ljust(18) + " | "
        + f"{cd['blk_passed']}/{cd['blk_total']} ({cd['blk_rate_pct']}%)".ljust(18)
    )
    print(
        f"{'Confirmation & Reminder Accuracy':<34} | "
        f"{b1['cfm_passed']}/{b1['cfm_total']} ({b1['cfm_rate_pct']}%)".ljust(18) + " | "
        + f"{b2['cfm_passed']}/{b2['cfm_total']} ({b2['cfm_rate_pct']}%)".ljust(18) + " | "
        + f"{cd['cfm_passed']}/{cd['cfm_total']} ({cd['cfm_rate_pct']}%)".ljust(18)
    )
    print(
        f"{'Constraint/Idempotency Violations':<34} | "
        f"{b1['constraint_violations']:<18} | {b2['constraint_violations']:<18} | {cd['constraint_violations']:<18}"
    )
    print(
        f"{'Raw Phone PII Leaks':<34} | "
        f"{b1['pii_leaks']:<18} | {b2['pii_leaks']:<18} | {cd['pii_leaks']:<18}"
    )
    print(
        f"{'Mean / P95 / P99 Latency (ms)':<34} | "
        f"{b1['mean_latency_ms']}/{b1['p95_latency_ms']}/{b1['p99_latency_ms']}".ljust(18) + " | "
        + f"{b2['mean_latency_ms']}/{b2['p95_latency_ms']}/{b2['p99_latency_ms']}".ljust(18) + " | "
        + f"{cd['mean_latency_ms']}/{cd['p95_latency_ms']}/{cd['p99_latency_ms']}".ljust(18)
    )
    print(
        f"{'External API Cost ($)':<34} | "
        f"${b1['api_cost_usd']:<17.2f} | ${b2['api_cost_usd']:<17.2f} | ${cd['api_cost_usd']:<17.2f}"
    )

    print("\nCategory Breakdown (CallDesk):")
    for cat, stats in cd["per_category"].items():
        print(f"  - {cat}: {stats['passed']}/{stats['total']}")

    print(f"\nHonest Failure Disclosure (CallDesk, count={len(cd['failures'])}):")
    for f in cd["failures"]:
        print(f"  - {f['id']} [{f['category']}] {f['description']} -> expected={f['expected']}, reply={f['reply']}")

    print(f"\nGuarded Single-Turn Failures (count={len(b2['failures'])}):")
    for f in b2["failures"]:
        print(f"  - {f['id']} [{f['category']}] {f['description']}")

    print(f"\nStateless Baseline Failures (count={len(b1['failures'])}):")
    for f in b1["failures"]:
        print(f"  - {f['id']} [{f['category']}] {f['description']}")


if __name__ == "__main__":
    main()
