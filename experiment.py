"""Controlled experiment comparing a stateless single-turn baseline vs. CallDesk.

Usage:
    python3 experiment.py
    python3 experiment.py --json
"""

from __future__ import annotations

import argparse
import json
import os
import re
import statistics
import tempfile
import time
from dataclasses import dataclass
from datetime import date, timedelta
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
from app.db import db_session, generate_id, init_db, load_settings, utc_now_iso
from app.tools import cancel_appointment, escalate_to_human, lookup_ticket, resolve_service
from app.twilio_relay import ensure_call_record, sanitize_phone_fields


@dataclass
class Scenario:
    id: str
    category: str
    description: str
    caller_name: str
    caller_phone: str
    turns: list[str]
    expected_outcome: str  # booked | rescheduled | cancelled | conflict_blocked | hours_blocked | ticket_ok | escalated | info | fallback | idempotent_single
    check_pii: bool = False
    repeat_last_turn: bool = False


def build_scenarios(today: date) -> list[Scenario]:
    tomorrow = (today + timedelta(days=1)).isoformat()
    day_after = (today + timedelta(days=2)).isoformat()
    return [
        # 1. Single-turn bookings
        Scenario("S01", "single_turn_book", "CN colloquial time + alias", "王小明", "13800138111", ["我想预约明天下午三点剪头发"], "booked", check_pii=True),
        Scenario("S02", "single_turn_book", "CN half-hour + service alias", "李华", "13800138222", ["约明天上午十一点半洗头"], "booked", check_pii=True),
        Scenario("S03", "single_turn_book", "Explicit ISO date + 24h time", "赵敏", "", [f"我想预约{day_after} 14:00 咨询"], "booked"),
        Scenario("S04", "single_turn_book", "English booking utterance", "Alice", "", ["I want to book a haircut tomorrow 3pm"], "booked"),
        # 2. Multi-turn slot filling
        Scenario("S05", "multi_turn", "2-turn book: date first, time+service next", "周杰", "", ["我想预约明天", "下午四点剪头发"], "booked"),
        Scenario("S06", "multi_turn", "2-turn book: missing caller name asked & filled", "访客", "", ["我想预约后天下午两点剪头发", "陈伟"], "booked"),
        Scenario("S07", "multi_turn", "3-turn book -> reschedule -> cancel", "张敏", "", ["我想预约明天下午五点剪头发", "改到后天下午三点", "取消我的预约"], "cancelled"),
        Scenario("S08", "multi_turn", "2-turn cancel with bare-name follow-up", "访客", "", ["我要取消预约", "林小雨"], "cancelled"),
        # 3. Constraint & conflict guardrails
        Scenario("S09", "guardrails", "Conflict blocked on seeded APT-DEMO02 (tomorrow 10:30)", "冲突客", "", ["我想预约明天上午十点半剪头发"], "conflict_blocked"),
        Scenario("S10", "guardrails", "Outside business hours blocked (22:00)", "夜猫子", "", ["我想预约明天晚上十点剪头发"], "hours_blocked"),
        Scenario("S11", "guardrails", "Past date blocked (yesterday)", "穿越客", "", [f"我想预约{(today - timedelta(days=1)).isoformat()} 14:00 剪头发"], "hours_blocked"),
        Scenario("S12", "guardrails", "Cancel seeded APT-DEMO02 then rebook 10:30", "周明远", "", ["取消我的预约 APT-DEMO02", "我想预约明天上午十点半剪头发"], "booked"),
        # 4. Retry idempotency
        Scenario("S13", "idempotency", "Duplicate booking retry must create only 1 row", "幂等甲", "", [f"我想预约{day_after} 11:00 剪头发"], "idempotent_single", repeat_last_turn=True),
        Scenario("S14", "idempotency", "Duplicate escalation retry must create only 1 ticket", "幂等乙", "", ["我要转人工客服"], "idempotent_single", repeat_last_turn=True),
        # 5. Ticket, hours, escalate, fallback
        Scenario("S15", "core_intents", "Ticket lookup TK-1001", "李女士", "", ["查一下工单 TK-1001 的进度"], "ticket_ok"),
        Scenario("S16", "core_intents", "Missing ticket TK-9999 handled gracefully", "访客", "", ["查一下工单 TK-9999"], "ticket_missing"),
        Scenario("S17", "core_intents", "Business hours & services inquiry", "访客", "", ["你们几点开门？有哪些服务？"], "info"),
        Scenario("S18", "core_intents", "Escalate to human creates ticket", "投诉客", "13900139555", ["我要转人工客服"], "escalated", check_pii=True),
        Scenario("S19", "core_intents", "Out-of-domain chitchat hits fallback", "访客", "", ["今天天气真不错呀"], "fallback"),
        # 6. Challenging / OOD stress cases (honest limitation disclosure)
        Scenario("S20", "stress_ood", "Compound multi-intent in one utterance", "王强", "", ["先帮我取消APT-DEMO01再顺便约明天下午五点洗头"], "booked"),
        Scenario("S21", "stress_ood", "Vague non-clock time ('傍晚下班后左右')", "刘洋", "", ["我想约明天傍晚下班后左右剪头发"], "booked"),
        Scenario("S22", "stress_ood", "Negated weekday constraint ('除了周三以外')", "孙丽", "", ["除了周三以外的工作日早上十点剪头发"], "booked"),
        # 7. Additional realistic variations
        Scenario("S23", "single_turn_book", "Explicit date MM月DD日", "吴芳", "", [f"我想预约{(today + timedelta(days=3)).month}月{(today + timedelta(days=3)).day}日 15:30 常规咨询"], "booked"),
        Scenario("S24", "core_intents", "2-turn ticket lookup (ask ID then provide)", "访客", "", ["帮我查工单状态", "TK-1002"], "ticket_ok"),
    ]


class StatelessKeywordBaseline:
    """Naive single-turn keyword baseline without FSM memory, conflict/hours guards, or idempotency."""

    def process_turn(
        self,
        conn: Any,
        utterance: str,
        caller_name: str,
        caller_phone: str,
    ) -> dict[str, Any]:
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
                # Baseline writes directly WITHOUT business-hours, lead-time, conflict, or idempotency checks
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
                res = cancel_appointment(conn, appointment_id=ids["appointment_id"], customer_name=name, phone=phone)
                tool_calls.append({"tool": "cancel_appointment", "result": res})
                outcome = "cancelled"
                reply = f"Cancelled {res['id']}"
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
            # No idempotency key passed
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


def _count_active_appointments(conn: Any) -> int:
    return int(conn.execute("SELECT COUNT(*) FROM appointments WHERE status IN ('booked', 'rescheduled')").fetchone()[0])


def _count_tickets(conn: Any) -> int:
    return int(conn.execute("SELECT COUNT(*) FROM tickets").fetchone()[0])


def _has_overlapping_bookings(conn: Any) -> int:
    rows = conn.execute(
        "SELECT id, start_at, duration_min FROM appointments WHERE status IN ('booked', 'rescheduled') ORDER BY start_at ASC"
    ).fetchall()
    from datetime import datetime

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
    rows = conn.execute("SELECT start_at, notes FROM appointments WHERE status IN ('booked', 'rescheduled')").fetchall()
    violations = 0
    for r in rows:
        if r["id"] if "id" in r.keys() else False:
            pass
        st_str = r["start_at"]
        d_str, hhmm = st_str.split("T")
        d_val = date.fromisoformat(d_str)
        if d_val < today:
            violations += 1
        elif hhmm < "09:00" or hhmm >= "18:00":
            violations += 1
    return violations


def run_system(mode: str, scenarios: list[Scenario]) -> dict[str, Any]:
    today = date.today()
    latencies_ms: list[float] = []
    passed = 0
    multi_turn_total = 0
    multi_turn_passed = 0
    constraint_violations = 0
    pii_leaks = 0
    failures: list[dict[str, str]] = []
    per_category: dict[str, dict[str, int]] = {}

    for sc in scenarios:
        cat_stat = per_category.setdefault(sc.category, {"total": 0, "passed": 0})
        cat_stat["total"] += 1
        if sc.category == "multi_turn":
            multi_turn_total += 1

        tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        tmp.close()
        db_path = tmp.name
        try:
            init_db(db_path, seed=True)
            cfg = AppConfig(db_path, "", "", "", "", "", "", "")
            brain = DialogueBrain(cfg) if mode == "calldesk" else None
            baseline = StatelessKeywordBaseline() if mode == "baseline" else None

            with db_session(db_path) as conn:
                before_appts = _count_active_appointments(conn)
                before_tickets = _count_tickets(conn)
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
                        # Sanitize exactly as API layer does
                        last_res["tool_calls"] = sanitize_phone_fields(last_res["tool_calls"])
                        last_res["state"] = sanitize_phone_fields(last_res["state"])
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
                overlaps = _has_overlapping_bookings(conn)
                hours_viol = _has_hours_or_past_violation(conn, today)

                if overlaps > 0:
                    constraint_violations += overlaps
                if hours_viol > 0:
                    constraint_violations += hours_viol

                if sc.check_pii and sc.caller_phone and sc.caller_phone in json.dumps(last_res, ensure_ascii=False):
                    pii_leaks += 1

                # Evaluate scenario expectation
                ok = False
                if sc.expected_outcome == "booked":
                    ok = (after_appts >= before_appts + 1) and overlaps == 0 and hours_viol == 0
                    if sc.id == "S12":
                        # APT-DEMO02 cancelled (-1) and rebooked (+1) -> net >= before_appts and state completed
                        ok = last_res.get("intent") == "book" and after_appts == before_appts and overlaps == 0
                elif sc.expected_outcome == "cancelled":
                    ok = (after_appts <= before_appts) and (
                        last_res.get("state", {}).get("completed") if mode == "calldesk" else last_res.get("outcome") == "cancelled"
                    )
                    if sc.id == "S08":
                        ok = after_appts == before_appts - 1
                elif sc.expected_outcome == "conflict_blocked":
                    ok = after_appts == before_appts and overlaps == 0
                elif sc.expected_outcome == "hours_blocked":
                    ok = after_appts == before_appts and hours_viol == 0
                elif sc.expected_outcome == "idempotent_single":
                    if sc.id == "S13":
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

                if ok:
                    passed += 1
                    cat_stat["passed"] += 1
                    if sc.category == "multi_turn":
                        multi_turn_passed += 1
                else:
                    failures.append(
                        {
                            "id": sc.id,
                            "category": sc.category,
                            "description": sc.description,
                            "expected": sc.expected_outcome,
                            "reply": str(last_res.get("reply", ""))[:80],
                        }
                    )
        finally:
            if os.path.exists(db_path):
                os.remove(db_path)

    sorted_lat = sorted(latencies_ms)
    p95_idx = min(len(sorted_lat) - 1, int(0.95 * len(sorted_lat)))
    return {
        "system": mode,
        "total_scenarios": len(scenarios),
        "passed_scenarios": passed,
        "completion_rate_pct": round(100.0 * passed / len(scenarios), 1),
        "multi_turn_passed": multi_turn_passed,
        "multi_turn_total": multi_turn_total,
        "multi_turn_rate_pct": round(100.0 * multi_turn_passed / multi_turn_total, 1) if multi_turn_total else 0.0,
        "constraint_violations": constraint_violations,
        "pii_leaks": pii_leaks,
        "total_turns": len(latencies_ms),
        "mean_latency_ms": round(statistics.mean(latencies_ms), 3),
        "p95_latency_ms": round(sorted_lat[p95_idx], 3),
        "api_cost_usd": 0.0,
        "per_category": per_category,
        "failures": failures,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="CallDesk controlled experiment (baseline vs. CallDesk).")
    parser.add_argument("--json", action="store_true", help="Print JSON summary.")
    args = parser.parse_args()

    scenarios = build_scenarios(date.today())
    baseline_res = run_system("baseline", scenarios)
    calldesk_res = run_system("calldesk", scenarios)
    report = {"baseline": baseline_res, "calldesk": calldesk_res}

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return

    print("=== CallDesk Controlled Experiment (Same 24 Scenarios / Isolated SQLite DBs) ===")
    print(f"{'Metric':<34} | {'Stateless Baseline':<20} | {'CallDesk (Rules+FSM)':<20}")
    print("-" * 82)
    print(
        f"{'End-to-End Task Completion':<34} | "
        f"{baseline_res['passed_scenarios']}/{baseline_res['total_scenarios']} ({baseline_res['completion_rate_pct']}%)".ljust(20)
        + " | "
        + f"{calldesk_res['passed_scenarios']}/{calldesk_res['total_scenarios']} ({calldesk_res['completion_rate_pct']}%)".ljust(20)
    )
    print(
        f"{'Multi-Turn Slot Retention':<34} | "
        f"{baseline_res['multi_turn_passed']}/{baseline_res['multi_turn_total']} ({baseline_res['multi_turn_rate_pct']}%)".ljust(20)
        + " | "
        + f"{calldesk_res['multi_turn_passed']}/{calldesk_res['multi_turn_total']} ({calldesk_res['multi_turn_rate_pct']}%)".ljust(20)
    )
    print(
        f"{'Constraint/Idempotency Violations':<34} | "
        f"{baseline_res['constraint_violations']:<20} | "
        f"{calldesk_res['constraint_violations']:<20}"
    )
    print(
        f"{'Raw Phone PII Leaks':<34} | "
        f"{baseline_res['pii_leaks']:<20} | "
        f"{calldesk_res['pii_leaks']:<20}"
    )
    print(
        f"{'Mean / P95 Turn Latency (ms)':<34} | "
        f"{baseline_res['mean_latency_ms']} / {baseline_res['p95_latency_ms']}".ljust(20)
        + " | "
        + f"{calldesk_res['mean_latency_ms']} / {calldesk_res['p95_latency_ms']}".ljust(20)
    )
    print(f"{'External API Cost ($)':<34} | ${baseline_res['api_cost_usd']:<19.2f} | ${calldesk_res['api_cost_usd']:<19.2f}")

    print("\nCategory Breakdown (CallDesk):")
    for cat, stats in calldesk_res["per_category"].items():
        print(f"  - {cat}: {stats['passed']}/{stats['total']}")

    print("\nHonest Failure Disclosure (CallDesk):")
    for f in calldesk_res["failures"]:
        print(f"  - {f['id']} [{f['category']}] {f['description']} -> expected={f['expected']}, reply={f['reply']}")

    print("\nBaseline Failures (count={}):".format(len(baseline_res["failures"])))
    for f in baseline_res["failures"]:
        print(f"  - {f['id']} [{f['category']}] {f['description']}")


if __name__ == "__main__":
    main()
