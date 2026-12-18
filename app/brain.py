"""Rule + FSM dialogue brain with optional LLM adapter and automatic fallback."""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from datetime import date, timedelta
from typing import Any, Optional

import httpx

from app.config import AppConfig, mask_phone
from app.db import load_settings, local_now
from app.models import APIError
from app.tools import (
    book_appointment,
    cancel_appointment,
    check_availability,
    escalate_to_human,
    lookup_ticket,
    reschedule_appointment,
    resolve_service,
)

logger = logging.getLogger("calldesk.brain")

CN_NUM = {
    "零": 0,
    "〇": 0,
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
    "十": 10,
    "十一": 11,
    "十二": 12,
}

WEEKDAY_MAP = {
    "一": 0,
    "二": 1,
    "三": 2,
    "四": 3,
    "五": 4,
    "六": 5,
    "日": 6,
    "天": 6,
}

GENERIC_NAMES = {"", "访客", "匿名来电", "匿名", "来电者", "caller", "guest"}


def _cn_to_int(token: str) -> Optional[int]:
    token = token.strip()
    if token.isdigit():
        return int(token)
    if token in CN_NUM:
        return CN_NUM[token]
    if token.startswith("十") and len(token) == 2 and token[1] in CN_NUM:
        return 10 + CN_NUM[token[1]]
    if len(token) == 2 and token[0] in CN_NUM and token[1] == "十":
        return CN_NUM[token[0]] * 10
    if len(token) == 3 and token[0] in CN_NUM and token[1] == "十" and token[2] in CN_NUM:
        return CN_NUM[token[0]] * 10 + CN_NUM[token[2]]
    return None


def extract_date(text: str, today: Optional[date] = None) -> Optional[str]:
    """Extract YYYY-MM-DD date from Chinese or English expressions."""
    base = today or local_now().date()
    lower = text.lower()

    m_iso = re.search(r"(?<!\d)(20\d{2})[-/](\d{1,2})[-/](\d{1,2})(?!\d)", text)
    if m_iso:
        try:
            d = date(int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3)))
            return d.isoformat()
        except ValueError:
            pass

    m_cn = re.search(r"(\d{1,2})月(\d{1,2})[日号]?", text)
    if m_cn:
        month, day = int(m_cn.group(1)), int(m_cn.group(2))
        year = base.year
        try:
            candidate = date(year, month, day)
            if candidate < base - timedelta(days=30):
                candidate = date(year + 1, month, day)
            return candidate.isoformat()
        except ValueError:
            pass

    if "大后天" in text:
        return (base + timedelta(days=3)).isoformat()
    if "后天" in text or "day after tomorrow" in lower:
        return (base + timedelta(days=2)).isoformat()
    if "明天" in text or "明日" in text or "tomorrow" in lower:
        return (base + timedelta(days=1)).isoformat()
    if "今天" in text or "今日" in text or "today" in lower:
        return base.isoformat()

    m_wk = re.search(r"(下)?(?:周|星期)([一二三四五六日天])", text)
    if m_wk:
        is_next_week = bool(m_wk.group(1))
        target_wd = WEEKDAY_MAP[m_wk.group(2)]
        delta = (target_wd - base.weekday()) % 7
        if delta == 0:
            delta = 7
        if is_next_week and delta < 7:
            delta += 7
        return (base + timedelta(days=delta)).isoformat()

    return None


def extract_time(text: str) -> tuple[Optional[str], Optional[str]]:
    """Extract (HH:MM, period_hint) from natural text."""
    lower = text.lower()
    period_hint: Optional[str] = None
    if any(k in text for k in ("上午", "早上", "早间", "清晨")) or "morning" in lower:
        period_hint = "morning"
    elif any(k in text for k in ("中午", "午间")) or "noon" in lower:
        period_hint = "noon"
    elif any(k in text for k in ("下午", "午后")) or "afternoon" in lower:
        period_hint = "afternoon"
    elif any(k in text for k in ("晚上", "傍晚", "晚间")) or "evening" in lower:
        period_hint = "evening"

    # Match 24h HH:MM (exclude dates like 2026-01-01 by checking negative lookbehind)
    m_hhmm = re.search(r"(?<!\d)(\d{1,2}):(\d{2})(?:\s*(am|pm))?\b", lower)
    if m_hhmm:
        hour = int(m_hhmm.group(1))
        minute = int(m_hhmm.group(2))
        ampm = m_hhmm.group(3)
        if ampm == "pm" and hour < 12:
            hour += 12
        elif ampm == "am" and hour == 12:
            hour = 0
        elif not ampm and period_hint in ("afternoon", "evening") and 1 <= hour <= 11:
            hour += 12
        if 0 <= hour <= 23 and 0 <= minute <= 59:
            return f"{hour:02d}:{minute:02d}", period_hint

    # Match English 3pm / 10 am
    m_ampm = re.search(r"\b(\d{1,2})\s*(am|pm)\b", lower)
    if m_ampm:
        hour = int(m_ampm.group(1))
        ampm = m_ampm.group(2)
        if ampm == "pm" and hour < 12:
            hour += 12
        elif ampm == "am" and hour == 12:
            hour = 0
        if 0 <= hour <= 23:
            return f"{hour:02d}:00", period_hint

    # Match Chinese X点 / X点半 / X点Y分 / X时
    m_cn = re.search(
        r"(上午|早上|中午|下午|晚上|傍晚)?\s*([零〇一二两三四五六七八九十\d]{1,3})\s*[点时](半|([零〇一二两三四五六七八九十\d]{1,3})分?)?",
        text,
    )
    if m_cn:
        local_period = m_cn.group(1)
        hour = _cn_to_int(m_cn.group(2))
        tail = m_cn.group(3)
        if hour is not None:
            if tail == "半":
                minute = 30
            elif m_cn.group(4):
                minute = _cn_to_int(m_cn.group(4)) or 0
            else:
                minute = 0

            effective_period = period_hint
            if local_period in ("下午", "晚上", "傍晚"):
                effective_period = "afternoon"
            elif local_period in ("上午", "早上"):
                effective_period = "morning"

            if effective_period in ("afternoon", "evening") and 1 <= hour <= 11:
                hour += 12
            if 0 <= hour <= 23 and 0 <= minute <= 59:
                return f"{hour:02d}:{minute:02d}", period_hint

    return None, period_hint


def extract_service(text: str, settings: dict[str, Any]) -> Optional[str]:
    """Match service name or alias from settings."""
    lower = text.lower()
    for svc in settings.get("services", []):
        name = str(svc["name"])
        if name.lower() in lower:
            return name
        for alias in svc.get("aliases", []):
            if str(alias).lower() in lower:
                return name
    return None


def extract_ids_and_phone(text: str) -> dict[str, Optional[str]]:
    """Extract ticket_id, appointment_id, and phone number if present."""
    ticket_match = re.search(r"\b(TK-[A-Z0-9]+)\b", text, re.IGNORECASE)
    appt_match = re.search(r"\b(APT-[A-Z0-9]+)\b", text, re.IGNORECASE)

    # Strip dates and IDs before scanning for phone digits
    cleaned = re.sub(r"20\d{2}[-/]\d{1,2}[-/]\d{1,2}", " ", text)
    cleaned = re.sub(r"\b(?:TK|APT)-[A-Z0-9]+\b", " ", cleaned, flags=re.IGNORECASE)
    phone_match = re.search(r"(\+?\d[\d\-]{6,14}\d)", cleaned)
    phone = re.sub(r"[^\d+]", "", phone_match.group(1)) if phone_match else None

    return {
        "ticket_id": ticket_match.group(1).upper() if ticket_match else None,
        "appointment_id": appt_match.group(1).upper() if appt_match else None,
        "phone": phone,
    }


def extract_name(text: str) -> Optional[str]:
    """Extract caller name from explicit introductions."""
    m = re.search(r"(?:我叫|我是|姓名是|名字是|叫我)\s*([^\s，。,.!！?？]{2,12})", text)
    if m:
        candidate = m.group(1)
        if not any(stop in candidate for stop in ("预约", "改期", "取消", "工单", "服务")):
            return candidate
    m_en = re.search(r"(?:my name is|i am|i'm)\s+([A-Za-z][A-Za-z\s]{1,24})", text, re.IGNORECASE)
    if m_en:
        return m_en.group(1).strip()
    return None


def detect_intent(text: str, current_intent: Optional[str] = None) -> str:
    """Classify user utterance into one of the 6 supported intents or fallback."""
    lower = text.lower()

    if any(k in text for k in ("转人工", "人工", "客服", "真人", "投诉", "找人")) or any(
        k in lower for k in ("human", "representative", "operator", "escalate")
    ):
        return "escalate"

    if any(k in text for k in ("工单", "进度", "到哪一步", "查状态", "查询状态")) or "tk-" in lower or any(
        k in lower for k in ("ticket", "work order")
    ):
        return "lookup_ticket"

    if any(k in text for k in ("取消", "退订", "不去了", "作废")) or "cancel" in lower:
        return "cancel"

    if any(k in text for k in ("改期", "改约", "改到", "换个时间", "换时间", "推迟", "提前")) or "reschedule" in lower:
        return "reschedule"

    if any(
        k in text for k in ("营业时间", "几点开门", "几点关门", "周几营业", "有哪些服务", "服务项目", "怎么收费", "价格")
    ) or any(k in lower for k in ("business hours", "opening hours", "what services", "price")):
        return "business_hours"

    if (
        any(k in text for k in ("预约", "预订", "约个", "约一下", "想约", "订位", "挂号", "空档", "有空吗"))
        or re.search(r"(?:^|[\s，,。])约(?:今天|明天|后天|大后天|下?周|星期|\d)", text)
        or any(k in lower for k in ("book", "appointment", "availability", "available slots"))
    ):
        return "book"

    if current_intent in ("book", "reschedule", "cancel", "lookup_ticket"):
        return current_intent

    return "fallback"


def _format_open_slots(slots: list[dict[str, Any]], period_hint: Optional[str] = None, limit: int = 5) -> str:
    open_times: list[str] = []
    for item in slots:
        if not item.get("available"):
            continue
        hhmm = item["start_at"].split("T")[1]
        hour = int(hhmm.split(":")[0])
        if period_hint == "morning" and hour >= 12:
            continue
        if period_hint in ("afternoon", "evening") and hour < 12:
            continue
        open_times.append(hhmm)
    if not open_times:
        open_times = [item["start_at"].split("T")[1] for item in slots if item.get("available")]
    if not open_times:
        return "暂无可约时段"
    return "、".join(open_times[:limit])


def _parse_llm_json(raw_text: str) -> dict[str, Any]:
    """Strip optional markdown code fences and parse JSON object."""
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    data = json.loads(cleaned)
    return data if isinstance(data, dict) else {}


def _maybe_llm_extract(
    config: AppConfig, utterance: str, settings: dict[str, Any], state: dict[str, Any]
) -> Optional[dict[str, Any]]:
    """Optional LLM NLU extraction hook; returns None cleanly when disabled or on failure."""
    if not config.llm_configured:
        return None

    prompt = (
        "Extract intent and slots as strict JSON from the caller utterance. "
        "Allowed intents: book, reschedule, cancel, lookup_ticket, business_hours, escalate, fallback. "
        "Optional slot keys: date (YYYY-MM-DD), time (HH:MM), service, customer_name, phone, ticket_id, appointment_id. "
        f"Known services: {[s['name'] for s in settings.get('services', [])]}. "
        f"Current state: {json.dumps(state, ensure_ascii=False)}. "
        f"Utterance: {utterance}"
    )

    try:
        with httpx.Client(timeout=8.0) as client:
            if config.llm_provider == "openai":
                model = config.llm_model or "gpt-4o-mini"
                resp = client.post(
                    "https://api.openai.com/v1/chat/completions",
                    headers={"Authorization": f"Bearer {config.llm_api_key}"},
                    json={
                        "model": model,
                        "response_format": {"type": "json_object"},
                        "messages": [{"role": "user", "content": prompt}],
                    },
                )
                resp.raise_for_status()
                content = resp.json()["choices"][0]["message"]["content"]
                return _parse_llm_json(content)
            if config.llm_provider == "anthropic":
                model = config.llm_model or "claude-3-5-haiku-latest"
                resp = client.post(
                    "https://api.anthropic.com/v1/messages",
                    headers={
                        "x-api-key": config.llm_api_key,
                        "anthropic-version": "2023-06-01",
                    },
                    json={
                        "model": model,
                        "max_tokens": 256,
                        "messages": [{"role": "user", "content": prompt}],
                    },
                )
                resp.raise_for_status()
                content = resp.json()["content"][0]["text"]
                return _parse_llm_json(content)
            if config.llm_provider == "gemini":
                model = config.llm_model or "gemini-2.0-flash"
                resp = client.post(
                    f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                    params={"key": config.llm_api_key},
                    json={"contents": [{"parts": [{"text": prompt}]}]},
                )
                resp.raise_for_status()
                content = resp.json()["candidates"][0]["content"]["parts"][0]["text"]
                return _parse_llm_json(content)
    except Exception as exc:
        logger.warning("LLM provider '%s' unavailable (%s); falling back to rule engine.", config.llm_provider, exc)
    return None


class DialogueBrain:
    """Stateful voice/chat dialogue manager orchestrating NLU and SQLite tools."""

    def __init__(self, config: AppConfig) -> None:
        self.config = config
        if not config.llm_configured:
            logger.info("LLM credentials not configured; DialogueBrain running in zero-key rules mode.")

    def process_turn(
        self,
        conn: sqlite3.Connection,
        call_id: str,
        utterance: str,
        state: Optional[dict[str, Any]] = None,
        caller_name: Optional[str] = None,
        caller_phone: Optional[str] = None,
        turn_index: int = 1,
    ) -> dict[str, Any]:
        """Process a single caller turn, execute tools, and return updated state and reply."""
        settings = load_settings(conn)
        templates = settings.get("templates", {})
        cur_state: dict[str, Any] = json.loads(json.dumps(state or {}))
        slots: dict[str, Any] = cur_state.setdefault("slots", {})
        tool_calls: list[dict[str, Any]] = []

        # Seed caller identity if provided externally
        if caller_name and caller_name.strip() and caller_name.strip().lower() not in GENERIC_NAMES:
            slots.setdefault("customer_name", caller_name.strip())
        if caller_phone and caller_phone.strip():
            slots.setdefault("phone", caller_phone.strip())

        # Optional LLM NLU extraction (falls back transparently if unavailable)
        llm_hint = _maybe_llm_extract(self.config, utterance, settings, cur_state)
        active_intent = None if cur_state.get("completed") else cur_state.get("intent")
        intent = detect_intent(utterance, active_intent)
        if llm_hint and isinstance(llm_hint.get("intent"), str) and intent == "fallback":
            candidate = llm_hint["intent"]
            if candidate in ("book", "reschedule", "cancel", "lookup_ticket", "business_hours", "escalate"):
                intent = candidate

        # Extract slots from utterance
        found_date = extract_date(utterance)
        found_time, period_hint = extract_time(utterance)
        found_service = extract_service(utterance, settings)
        ids_phone = extract_ids_and_phone(utterance)
        found_name = extract_name(utterance)

        # If we specifically asked for customer_name or appointment_id on the prior turn, accept short bare-name answer
        awaiting = cur_state.get("awaiting_slot")
        if awaiting in ("customer_name", "appointment_id") and not found_name and not ids_phone["appointment_id"]:
            cleaned = utterance.strip(" ，。,.!！")
            if (
                1 < len(cleaned) <= 16
                and not any(ch.isdigit() for ch in cleaned)
                and not any(kw in cleaned for kw in ("预约", "改期", "取消", "工单", "人工", "营业"))
            ):
                found_name = cleaned

        # Merge optional LLM-extracted slots when regex extractors found nothing
        if llm_hint:
            if not found_date and isinstance(llm_hint.get("date"), str):
                found_date = extract_date(llm_hint["date"]) or (
                    llm_hint["date"].strip() if re.fullmatch(r"20\d{2}-\d{2}-\d{2}", llm_hint["date"].strip()) else None
                )
            if not found_time and isinstance(llm_hint.get("time"), str):
                t_hint = llm_hint["time"].strip()
                if re.fullmatch(r"\d{2}:\d{2}", t_hint):
                    found_time = t_hint
                else:
                    found_time, _ = extract_time(t_hint)
            if not found_service and isinstance(llm_hint.get("service"), str):
                found_service = extract_service(llm_hint["service"], settings)
            if not found_name and isinstance(llm_hint.get("customer_name"), str) and llm_hint["customer_name"].strip():
                found_name = llm_hint["customer_name"].strip()
            if not ids_phone["phone"] and isinstance(llm_hint.get("phone"), str) and llm_hint["phone"].strip():
                ids_phone["phone"] = llm_hint["phone"].strip()
            if not ids_phone["ticket_id"] and isinstance(llm_hint.get("ticket_id"), str) and llm_hint["ticket_id"].strip():
                ids_phone["ticket_id"] = llm_hint["ticket_id"].strip().upper()
            if (
                not ids_phone["appointment_id"]
                and isinstance(llm_hint.get("appointment_id"), str)
                and llm_hint["appointment_id"].strip()
            ):
                ids_phone["appointment_id"] = llm_hint["appointment_id"].strip().upper()

        if found_date:
            slots["date"] = found_date
        if found_time:
            slots["time"] = found_time
        if found_service:
            slots["service"] = found_service
        if ids_phone["ticket_id"]:
            slots["ticket_id"] = ids_phone["ticket_id"]
        if ids_phone["appointment_id"]:
            slots["appointment_id"] = ids_phone["appointment_id"]
        if ids_phone["phone"]:
            slots["phone"] = ids_phone["phone"]
        if found_name:
            slots["customer_name"] = found_name

        # Clear completed flag when starting a new explicit intent
        if intent != active_intent:
            cur_state["completed"] = False
            if intent == "book" and active_intent in ("reschedule", "cancel"):
                slots.pop("date", None)
                slots.pop("time", None)

        cur_state["intent"] = intent
        cur_state["awaiting_slot"] = None
        should_end = False
        send_digits: Optional[str] = None
        play_url: Optional[str] = None
        reply = ""

        logger.info(
            "Turn call_id=%s intent=%s phone=%s",
            call_id,
            intent,
            mask_phone(slots.get("phone")),
        )

        if intent == "escalate":
            res = escalate_to_human(
                conn,
                call_id=call_id,
                caller_name=slots.get("customer_name") or caller_name,
                phone=slots.get("phone"),
                reason=utterance,
                idempotency_key=f"{call_id}:turn:{turn_index}:escalate",
            )
            tool_calls.append({"tool": "escalate_to_human", "args": {"reason": utterance}, "result": res, "status": "ok"})
            reply = templates.get(
                "escalate",
                "好的，已为您创建人工跟进工单 {ticket_id}，客服人员预计{eta}回电联系您。",
            ).format(**res)
            cur_state["completed"] = True
            should_end = True
            send_digits = str(settings.get("transfer_digits") or "").strip() or None
            play_url = str(settings.get("hold_audio_url") or "").strip() or None

        elif intent == "business_hours":
            svc_desc = "、".join(f"{s['name']}({s['duration_min']}分钟)" for s in settings.get("services", []))
            reply = (
                f"{settings.get('business_name', 'CallDesk')} 营业时间为每日 "
                f"{settings.get('open_time', '09:00')} - {settings.get('close_time', '18:00')}。"
                f"目前支持的服务项目有：{svc_desc}。如需预约请告诉我您想预约的日期与时间。"
            )
            cur_state["completed"] = True

        elif intent == "lookup_ticket":
            if not slots.get("ticket_id") and not slots.get("phone") and not slots.get("customer_name"):
                cur_state["awaiting_slot"] = "ticket_id"
                reply = "请问您的工单号是多少（例如 TK-1001）？"
            else:
                try:
                    ticket = lookup_ticket(
                        conn,
                        ticket_id=slots.get("ticket_id"),
                        customer_name=slots.get("customer_name"),
                        phone=slots.get("phone"),
                    )
                    tool_calls.append(
                        {
                            "tool": "lookup_ticket",
                            "args": {"ticket_id": slots.get("ticket_id")},
                            "result": ticket,
                            "status": "ok",
                        }
                    )
                    reply = (
                        f"工单 {ticket['id']} 当前状态：{ticket['status']}，"
                        f"预计处理时间：{ticket['eta']}。备注：{ticket['note']}"
                    )
                    cur_state["completed"] = True
                except APIError as exc:
                    tool_calls.append(
                        {
                            "tool": "lookup_ticket",
                            "args": {"ticket_id": slots.get("ticket_id")},
                            "error": exc.message,
                            "status": "error",
                        }
                    )
                    cur_state["awaiting_slot"] = "ticket_id"
                    reply = f"未查到相关工单（{exc.message}），请确认工单号如 TK-1001，或说“转人工”由客服协助。"

        elif intent == "cancel":
            try:
                cancelled = cancel_appointment(
                    conn,
                    appointment_id=slots.get("appointment_id"),
                    customer_name=slots.get("customer_name"),
                    phone=slots.get("phone"),
                    idempotency_key=f"{call_id}:turn:{turn_index}:cancel",
                )
                tool_calls.append(
                    {
                        "tool": "cancel_appointment",
                        "args": {"appointment_id": cancelled["id"]},
                        "result": cancelled,
                        "status": "ok",
                    }
                )
                reply = templates.get(
                    "cancel_confirmed",
                    "已为您取消预约（{appointment_id}），该时段已重新释放。",
                ).format(appointment_id=cancelled["id"], **cancelled)
                cur_state["completed"] = True
            except APIError as exc:
                tool_calls.append(
                    {"tool": "cancel_appointment", "args": {}, "error": exc.message, "status": "error"}
                )
                cur_state["awaiting_slot"] = "appointment_id"
                reply = "未找到待取消的预约，请提供您的预约单号（如 APT-XXXX）或预约人姓名。"

        elif intent == "reschedule":
            target_date = slots.get("date")
            target_time = slots.get("time")
            if not target_date and target_time:
                target_date = (local_now().date() + timedelta(days=1)).isoformat()
                slots["date"] = target_date

            if not target_date or not target_time:
                if target_date:
                    avail = check_availability(conn, target_date, slots.get("service"))
                    tool_calls.append(
                        {
                            "tool": "check_availability",
                            "args": {"date": target_date, "service": slots.get("service")},
                            "result": avail,
                            "status": "ok",
                        }
                    )
                    open_str = _format_open_slots(avail["slots"], period_hint)
                    cur_state["awaiting_slot"] = "time"
                    reply = f"{target_date} 可改期的空闲时段有：{open_str}。请问您想改到几点？"
                else:
                    cur_state["awaiting_slot"] = "date"
                    reply = "请问您想把预约改到哪一天几点？例如“改到后天下午两点”。"
            else:
                new_start_at = f"{target_date}T{target_time}"
                try:
                    updated = reschedule_appointment(
                        conn,
                        new_start_at=new_start_at,
                        appointment_id=slots.get("appointment_id"),
                        customer_name=slots.get("customer_name"),
                        phone=slots.get("phone"),
                        idempotency_key=f"{call_id}:turn:{turn_index}:reschedule:{new_start_at}",
                    )
                    slots["appointment_id"] = updated["id"]
                    tool_calls.append(
                        {
                            "tool": "reschedule_appointment",
                            "args": {"appointment_id": updated["id"], "new_start_at": new_start_at},
                            "result": updated,
                            "status": "ok",
                        }
                    )
                    reply = templates.get(
                        "reschedule_confirmed",
                        "已将您的预约（{appointment_id}）改期至 {start_at}。",
                    ).format(appointment_id=updated["id"], **updated)
                    cur_state["completed"] = True
                except APIError as exc:
                    tool_calls.append(
                        {
                            "tool": "reschedule_appointment",
                            "args": {"new_start_at": new_start_at},
                            "error": exc.message,
                            "status": "error",
                        }
                    )
                    if exc.code == "SLOT_CONFLICT":
                        avail = check_availability(conn, target_date, slots.get("service"))
                        open_str = _format_open_slots(avail["slots"], period_hint)
                        cur_state["awaiting_slot"] = "time"
                        reply = f"{exc.message}。{target_date} 其他空闲时段：{open_str}，您看换到几点合适？"
                    else:
                        cur_state["awaiting_slot"] = "appointment_id"
                        reply = f"{exc.message}。请提供您的预约单号（如 APT-XXXX）或姓名。"

        elif intent == "book":
            target_date = slots.get("date")
            target_time = slots.get("time")
            service_name = slots.get("service")
            cust_name = slots.get("customer_name")

            if not target_date:
                cur_state["awaiting_slot"] = "date"
                reply = "好的，请问您想预约哪一天？例如“明天”或“后天”。"
            else:
                avail = check_availability(conn, target_date, service_name)
                tool_calls.append(
                    {
                        "tool": "check_availability",
                        "args": {"date": target_date, "service": avail["service"]},
                        "result": {"date": avail["date"], "open_count": sum(1 for s in avail["slots"] if s["available"])},
                        "status": "ok",
                    }
                )
                if not service_name and not target_time:
                    svc_list = "、".join(s["name"] for s in settings.get("services", []))
                    open_str = _format_open_slots(avail["slots"], period_hint)
                    cur_state["awaiting_slot"] = "time"
                    reply = f"{target_date} 可预约时段包括：{open_str}。请问您想预约哪项服务（{svc_list}）以及具体几点？"
                elif not target_time:
                    open_str = _format_open_slots(avail["slots"], period_hint)
                    cur_state["awaiting_slot"] = "time"
                    reply = f"{target_date}（{avail['service']}）可用时段有：{open_str}。请问您希望预约几点？"
                elif not cust_name or cust_name.strip().lower() in GENERIC_NAMES:
                    cur_state["awaiting_slot"] = "customer_name"
                    reply = f"好的，{target_date} {target_time} 有空档。请问怎么称呼您？"
                else:
                    if not service_name:
                        service_name, _ = resolve_service(settings, None)
                        slots["service"] = service_name
                    start_at = f"{target_date}T{target_time}"
                    try:
                        appt = book_appointment(
                            conn,
                            customer_name=cust_name,
                            phone=slots.get("phone", ""),
                            service=service_name,
                            start_at=start_at,
                            idempotency_key=f"{call_id}:book:{start_at}:{service_name}:{cust_name}",
                        )
                        slots["appointment_id"] = appt["id"]
                        tool_calls.append(
                            {
                                "tool": "book_appointment",
                                "args": {
                                    "customer_name": cust_name,
                                    "service": appt["service"],
                                    "start_at": appt["start_at"],
                                },
                                "result": appt,
                                "status": "ok",
                            }
                        )
                        reply = templates.get(
                            "booking_confirmed",
                            "已为{customer_name}预约{start_at}的{service}（时长{duration_min}分钟），预约号 {appointment_id}。",
                        ).format(appointment_id=appt["id"], **appt)
                        cur_state["completed"] = True
                    except APIError as exc:
                        tool_calls.append(
                            {
                                "tool": "book_appointment",
                                "args": {"start_at": start_at, "service": service_name},
                                "error": exc.message,
                                "status": "error",
                            }
                        )
                        if exc.code == "SLOT_CONFLICT":
                            open_str = _format_open_slots(avail["slots"], period_hint)
                            cur_state["awaiting_slot"] = "time"
                            slots.pop("time", None)
                            reply = f"抱歉，{start_at} 已被占用。当天其他空闲时段有：{open_str}，您想改约哪个时间？"
                        else:
                            cur_state["awaiting_slot"] = "time"
                            slots.pop("time", None)
                            reply = f"预约未能完成：{exc.message}。请重新选择营业时间内的时段。"

        else:
            reply = templates.get(
                "fallback",
                "抱歉我没完全听清。您可以说“预约明天下午三点剪头发”、“改期”、“取消预约”、“查工单 TK-1001”或“转人工”。",
            )

        return {
            "reply": reply,
            "intent": intent,
            "tool_calls": tool_calls,
            "state": cur_state,
            "should_end": should_end,
            "send_digits": send_digits,
            "play_url": play_url,
            "brain_mode": "rules" if not llm_hint else "llm",
        }
