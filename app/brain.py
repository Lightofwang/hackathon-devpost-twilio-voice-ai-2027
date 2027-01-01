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
    add_to_waitlist,
    book_appointment,
    cancel_appointment,
    check_availability,
    confirm_appointment,
    escalate_to_human,
    get_caller_context,
    lookup_appointments,
    lookup_ticket,
    probe_slot_status,
    reschedule_appointment,
    resolve_combo_service,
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

GENERIC_NAMES = {"", "访客", "匿名来电", "匿名", "来电者", "语音来电", "caller", "guest"}


def _is_generic_name(name: Optional[str]) -> bool:
    if not name:
        return True
    cleaned = name.strip()
    return cleaned.lower() in GENERIC_NAMES or cleaned.startswith("来电 ")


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


EN_WEEKDAY_MAP = {
    "monday": 0,
    "mon": 0,
    "tuesday": 1,
    "tue": 1,
    "wednesday": 2,
    "wed": 2,
    "thursday": 3,
    "thu": 3,
    "friday": 4,
    "fri": 4,
    "saturday": 5,
    "sat": 5,
    "sunday": 6,
    "sun": 6,
}


def extract_date(
    text: str,
    today: Optional[date] = None,
    work_days: Optional[list[int]] = None,
) -> Optional[str]:
    """Extract YYYY-MM-DD date from Chinese or English expressions."""
    base = today or local_now().date()
    lower = text.lower()
    allowed_isoweekdays = set(int(d) for d in (work_days or [1, 2, 3, 4, 5, 6, 7]))

    # Extract negated weekdays (e.g. "除了周三以外") so they are excluded rather than matched
    excluded_py_wd: set[int] = set()
    neg_pattern = re.compile(r"(?:除了|不要|避开|别约|不约)(?:下)?(?:周|星期)([一二三四五六日天])(?:以外|之外)?")
    for m_neg in neg_pattern.finditer(text):
        excluded_py_wd.add(WEEKDAY_MAP[m_neg.group(1)])
    cleaned_text = neg_pattern.sub(" ", text)
    cleaned_lower = cleaned_text.lower()

    m_iso = re.search(r"(?<!\d)(20\d{2})[-/](\d{1,2})[-/](\d{1,2})(?!\d)", cleaned_text)
    if m_iso:
        try:
            d = date(int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3)))
            return d.isoformat()
        except ValueError:
            pass

    m_cn = re.search(r"(\d{1,2})月(\d{1,2})[日号]?", cleaned_text)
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

    if "大后天" in cleaned_text:
        return (base + timedelta(days=3)).isoformat()
    if "后天" in cleaned_text or "day after tomorrow" in cleaned_lower:
        return (base + timedelta(days=2)).isoformat()
    if any(k in cleaned_text for k in ("明天", "明日", "明早", "明晚")) or "tomorrow" in cleaned_lower:
        return (base + timedelta(days=1)).isoformat()
    if any(k in cleaned_text for k in ("今天", "今日", "今早", "今晚")) or "today" in cleaned_lower:
        return base.isoformat()

    m_wk = re.search(r"(下|本|这)?(?:周|星期)([一二三四五六日天])", cleaned_text)
    if m_wk:
        modifier = m_wk.group(1)
        target_wd = WEEKDAY_MAP[m_wk.group(2)]
        delta = (target_wd - base.weekday()) % 7
        if delta == 0 and modifier != "本" and modifier != "这":
            delta = 7
        if modifier == "下" and delta < 7:
            delta += 7
        return (base + timedelta(days=delta)).isoformat()

    m_en_wk = re.search(
        r"\b(?:(next|this)\s+)?(monday|mon|tuesday|tue|wednesday|wed|thursday|thu|friday|fri|saturday|sat|sunday|sun)\b",
        cleaned_lower,
    )
    if m_en_wk:
        modifier = m_en_wk.group(1)
        target_wd = EN_WEEKDAY_MAP[m_en_wk.group(2)]
        delta = (target_wd - base.weekday()) % 7
        if delta == 0 and modifier != "this":
            delta = 7
        if modifier == "next" and delta < 7:
            delta += 7
        return (base + timedelta(days=delta)).isoformat()

    if "工作日" in cleaned_text or "weekday" in cleaned_lower:
        for offset in range(1, 15):
            cand = base + timedelta(days=offset)
            if cand.weekday() < 5 and cand.isoweekday() in allowed_isoweekdays and cand.weekday() not in excluded_py_wd:
                return cand.isoformat()

    if "周末" in cleaned_text or "weekend" in cleaned_lower:
        for offset in range(1, 15):
            cand = base + timedelta(days=offset)
            if cand.weekday() >= 5 and cand.isoweekday() in allowed_isoweekdays and cand.weekday() not in excluded_py_wd:
                return cand.isoformat()

    return None


def extract_time(text: str) -> tuple[Optional[str], Optional[str]]:
    """Extract (HH:MM, period_hint) from natural text."""
    lower = text.lower()
    period_hint: Optional[str] = None
    if any(k in text for k in ("上午", "早上", "早间", "清晨", "明早", "今早")) or "morning" in lower:
        period_hint = "morning"
    elif any(k in text for k in ("中午", "午间", "午休")) or "noon" in lower:
        period_hint = "noon"
    elif any(k in text for k in ("下午", "午后")) or "afternoon" in lower:
        period_hint = "afternoon"
    elif any(k in text for k in ("晚上", "傍晚", "晚间", "明晚", "今晚")) or "evening" in lower:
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

    # Match English "half past X" / "X o'clock" / "3pm"
    m_half = re.search(r"\bhalf past\s+(\d{1,2})\b", lower)
    if m_half:
        hour = int(m_half.group(1))
        if period_hint in ("afternoon", "evening") or (not period_hint and 1 <= hour <= 7):
            if hour < 12:
                hour += 12
        if 0 <= hour <= 23:
            return f"{hour:02d}:30", period_hint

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

    m_oclock = re.search(r"\b(\d{1,2})\s*o'?clock\b", lower)
    if m_oclock:
        hour = int(m_oclock.group(1))
        if period_hint in ("afternoon", "evening") and 1 <= hour <= 11:
            hour += 12
        if 0 <= hour <= 23:
            return f"{hour:02d}:00", period_hint

    # Match Chinese X点 / X点半 / X点一刻 / X点三刻 / X点Y分 / X时
    m_cn = re.search(
        r"(上午|早上|中午|下午|晚上|傍晚)?\s*([零〇一二两三四五六七八九十\d]{1,3})\s*[点时](半|一刻|三刻|([零〇一二两三四五六七八九十\d]{1,3})分?)?",
        text,
    )
    if m_cn:
        local_period = m_cn.group(1)
        hour = _cn_to_int(m_cn.group(2))
        tail = m_cn.group(3)
        if hour is not None:
            if tail == "半":
                minute = 30
            elif tail == "一刻":
                minute = 15
            elif tail == "三刻":
                minute = 45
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

    if re.search(r"\bnoon\b", lower):
        return "12:00", "noon"

    return None, period_hint


def extract_time_preference(text: str) -> Optional[str]:
    """Detect relative slot preference such as earliest or latest open slot."""
    lower = text.lower()
    if any(k in text for k in ("最早", "第一班", "尽早")) or any(
        k in lower for k in ("earliest", "first available")
    ):
        return "earliest"
    if any(k in text for k in ("最晚", "最后一班", "晚一点的最后")) or any(
        k in lower for k in ("latest", "last available")
    ):
        return "latest"
    return None


_NEGATED_SERVICE_PREFIXES = ("别约", "不要", "不约", "不想", "排除", "除了", "别选", "不选", "不用", "not ", "no ", "without ", "except ")


def _scan_service_mentions(text: str, settings: dict[str, Any]) -> tuple[list[str], list[str]]:
    """Return (requested_services, negated_services) in order of appearance, deduplicated."""
    lower = text.lower()
    patterns: list[tuple[str, str]] = []
    for svc in settings.get("services", []):
        name = str(svc["name"])
        patterns.append((name.lower(), name))
        for alias in svc.get("aliases", []):
            a = str(alias).strip().lower()
            if a:
                patterns.append((a, name))
    # Longest phrases first so specific names win over shorter aliases
    patterns.sort(key=lambda pair: -len(pair[0]))

    occupied: list[tuple[int, int]] = []
    hits: list[tuple[int, str, bool]] = []
    for needle, canon in patterns:
        start = 0
        while True:
            idx = lower.find(needle, start)
            if idx == -1:
                break
            end = idx + len(needle)
            if any(not (end <= s or idx >= e) for s, e in occupied):
                start = end
                continue
            occupied.append((idx, end))
            prefix = lower[max(0, idx - 8) : idx]
            # Check closest clause/negation cue directly preceding the service term
            neg_window = prefix[-4:] if len(prefix) >= 4 else prefix
            is_negated = any(cue in prefix for cue in ("not ", "no ", "without ", "except ")) or any(
                cue in neg_window for cue in ("别约", "不要", "不约", "不想", "排除", "除了", "别选", "不选", "不用")
            )
            hits.append((idx, canon, is_negated))
            start = end

    hits.sort(key=lambda item: item[0])
    requested: list[str] = []
    negated: list[str] = []
    for _, canon, is_neg in hits:
        target = negated if is_neg else requested
        if canon not in target:
            target.append(canon)
    requested = [s for s in requested if s not in negated]
    return requested, negated


def extract_services(text: str, settings: dict[str, Any]) -> list[str]:
    """Match all non-negated services/aliases in order of appearance."""
    requested, _ = _scan_service_mentions(text, settings)
    return requested


def extract_negated_services(text: str, settings: dict[str, Any]) -> list[str]:
    """Match services explicitly excluded via negation words."""
    _, negated = _scan_service_mentions(text, settings)
    return negated


def extract_service(text: str, settings: dict[str, Any]) -> Optional[str]:
    """Match first non-negated service name or alias from settings."""
    requested = extract_services(text, settings)
    return requested[0] if requested else None


def extract_ids_and_phone(text: str) -> dict[str, Optional[str]]:
    """Extract ticket_id, appointment_id, and phone number if present."""
    ticket_match = re.search(r"(?<![A-Za-z0-9])(TK-[A-Z0-9]+)(?![A-Za-z0-9])", text, re.IGNORECASE)
    appt_match = re.search(r"(?<![A-Za-z0-9])(APT-[A-Z0-9]+)(?![A-Za-z0-9])", text, re.IGNORECASE)

    # Strip dates and IDs before scanning for phone digits
    cleaned = re.sub(r"20\d{2}[-/]\d{1,2}[-/]\d{1,2}", " ", text)
    cleaned = re.sub(r"(?<![A-Za-z0-9])(?:TK|APT)-[A-Z0-9]+(?![A-Za-z0-9])", " ", cleaned, flags=re.IGNORECASE)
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


def detect_intent(
    text: str,
    current_intent: Optional[str] = None,
    current_completed: bool = False,
) -> str:
    """Classify user utterance into one of the supported intents or fallback."""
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

    if any(
        k in text
        for k in (
            "候补",
            "排队",
            "排个队",
            "等位",
            "有空位通知",
            "有空档通知",
            "空出来通知",
            "释放通知",
            "登记候补",
        )
    ) or any(k in lower for k in ("waitlist", "waiting list", "notify me")):
        return "waitlist"

    has_apt_id = bool(re.search(r"(?<![A-Za-z0-9])APT-[A-Z0-9]+", text, re.IGNORECASE))
    # Mid-booking self-correction (e.g. "不对，改到后天" / "换成深度洗护") stays in book until completed
    if current_intent == "book" and not current_completed and not has_apt_id:
        if any(k in text for k in ("改到", "换成", "改成", "不对", "我说的是", "算了还是")):
            return "book"

    if any(k in text for k in ("改期", "改约", "改到", "换个时间", "换时间", "推迟", "提前")) or "reschedule" in lower:
        return "reschedule"

    if any(k in text for k in ("换成", "改成")) and (current_completed or current_intent in ("reschedule", None)):
        return "reschedule"

    if (
        re.search(r"(?:查(?:一下|下|询)?|确认(?:一下)?|看看)(?:我|名下)?(?:的)?预约(?:是几点|时间|是什么时候|详情)", text)
        or re.search(r"(?:查(?:一下|下|询)?|看看)(?:我|名下)?(?:的)?预约", text)
        or any(k in text for k in ("我约的是几点", "我预约的是几点", "我约了几点", "预约了什么时候", "预约的是什么时候", "我有预约吗", "名下预约"))
        or any(k in lower for k in ("check my appointment", "when is my appointment", "lookup appointment", "find my appointment"))
    ):
        return "lookup_appointment"

    is_explicit_confirm = (
        any(
            k in text
            for k in (
                "确认我的预约",
                "确认预约",
                "确认到店",
                "确认准时",
                "准时到",
                "按时到",
                "我会到",
                "一定到",
                "确认明天",
                "确认后天",
                "确认今天",
                "确认参加",
                "收到提醒",
            )
        )
        or bool(re.search(r"^(?:我)?确认(?:了|下|一下)?$", text.strip(" ，。,.!！")))
        or bool(re.search(r"(?:APT-[A-Z0-9]+).{0,6}确认|确认.{0,6}(?:APT-[A-Z0-9]+)", text, re.IGNORECASE))
        or any(k in lower for k in ("confirm my appointment", "i confirm", "confirm appointment", "i'll be there", "will be there", "yes confirm"))
    )
    if is_explicit_confirm and not any(k in text for k in ("几点", "什么时候", "改期", "改到", "取消")):
        return "confirm"

    if has_apt_id and not any(k in text for k in ("预约", "约", "改", "取消", "确认")) and "book" not in lower and "confirm" not in lower:
        return "lookup_appointment"

    if any(
        k in text
        for k in (
            "营业时间",
            "几点开门",
            "几点关门",
            "周几营业",
            "有哪些服务",
            "服务项目",
            "怎么收费",
            "价格",
            "多少钱",
            "收费",
            "价位",
            "要多久",
            "多长时间",
            "几分钟",
        )
    ) or any(k in lower for k in ("business hours", "opening hours", "what services", "price", "how much", "how long")):
        return "business_hours"

    if (
        any(k in text for k in ("预约", "预订", "约个", "约一下", "想约", "订位", "挂号", "空档", "有空吗", "有空"))
        or re.search(r"(?<!改)(?<!大)约(?:今天|明天|后天|大后天|明早|明晚|下?周|星期|\d)", text)
        or any(k in lower for k in ("book", "appointment", "availability", "available slots"))
    ):
        return "book"

    if current_intent in ("book", "reschedule", "cancel", "confirm", "waitlist", "lookup_ticket", "lookup_appointment"):
        return current_intent

    return "fallback"


def _split_compound_clauses(text: str) -> list[str]:
    """Split a compound utterance into sequential clauses only when each clause has an explicit intent."""
    parts = re.split(r"(?:再顺便|顺便|然后再|然后|接着|，再|再(?=约|查|取消|改|转))", text)
    clauses = [p.strip(" ，,。;；") for p in parts if p and p.strip(" ，,。;；")]
    if len(clauses) < 2:
        return [text]
    detected = [detect_intent(c, current_intent=None) for c in clauses]
    if all(i != "fallback" for i in detected) and len(set(detected)) >= 2:
        return clauses
    return [text]


def _hhmm_to_minutes(hhmm: str) -> int:
    parts = hhmm.split(":")
    return int(parts[0]) * 60 + int(parts[1])


def _pick_preferred_slot(
    slots: list[dict[str, Any]],
    preference: str,
    period_hint: Optional[str] = None,
) -> Optional[str]:
    open_times = [item["start_at"].split("T")[1] for item in slots if item.get("available")]
    if not open_times:
        return None
    filtered: list[str] = []
    for hhmm in open_times:
        hour = int(hhmm.split(":")[0])
        if period_hint == "morning" and hour >= 12:
            continue
        if period_hint == "noon" and not (11 <= hour <= 13):
            continue
        if period_hint == "afternoon" and hour < 12:
            continue
        if period_hint == "evening" and hour < 16:
            continue
        filtered.append(hhmm)
    pool = filtered if filtered else open_times
    return pool[0] if preference == "earliest" else pool[-1]


def _format_open_slots(
    slots: list[dict[str, Any]],
    period_hint: Optional[str] = None,
    target_time: Optional[str] = None,
    limit: int = 5,
) -> str:
    open_times = [item["start_at"].split("T")[1] for item in slots if item.get("available")]
    if not open_times:
        return "暂无可约时段"

    if target_time:
        target_min = _hhmm_to_minutes(target_time)
        ranked = sorted(open_times, key=lambda t: (abs(_hhmm_to_minutes(t) - target_min), t))
        return "、".join(ranked[:limit])

    filtered: list[str] = []
    for hhmm in open_times:
        hour = int(hhmm.split(":")[0])
        if period_hint == "morning" and hour >= 12:
            continue
        if period_hint == "noon" and not (11 <= hour <= 13):
            continue
        if period_hint == "afternoon" and hour < 12:
            continue
        if period_hint == "evening" and hour < 16:
            continue
        filtered.append(hhmm)
    chosen = filtered if filtered else open_times
    return "、".join(chosen[:limit])


def _format_unavailable_day_hint(avail: dict[str, Any], target_date: str) -> str:
    nxt = avail.get("next_available")
    if nxt and nxt.get("open_slots"):
        open_str = "、".join(nxt["open_slots"][:5])
        reason = "非营业日" if avail.get("closed") else "已约满"
        return f"{target_date} {reason}，最近可约日期为 {nxt['date']}：{open_str}。请问您要改约这一天吗？"
    return f"{target_date} 暂无可约时段，请更换日期或说“转人工”由客服协助。"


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
        """Process a single caller turn (including sequential compound clauses) and return updated state."""
        if state and state.get("taken_over"):
            slots = state.get("slots") if isinstance(state.get("slots"), dict) else {}
            caller_ctx = get_caller_context(
                conn,
                customer_name=slots.get("customer_name") or caller_name,
                phone=slots.get("phone") or caller_phone,
            )
            return {
                "reply": "",
                "intent": "manual_takeover",
                "tool_calls": [],
                "state": state,
                "caller_context": caller_ctx,
                "should_end": False,
                "send_digits": None,
                "play_url": None,
                "brain_mode": "manual",
                "taken_over": True,
            }

        clauses = _split_compound_clauses(utterance)
        if len(clauses) == 1:
            return self._process_single_clause(
                conn,
                call_id=call_id,
                utterance=utterance,
                state=state,
                caller_name=caller_name,
                caller_phone=caller_phone,
                turn_index=turn_index,
            )

        cur_state = state or {}
        combined_tools: list[dict[str, Any]] = []
        replies: list[str] = []
        last_res: dict[str, Any] = {}
        for idx, clause in enumerate(clauses):
            res = self._process_single_clause(
                conn,
                call_id=call_id,
                utterance=clause,
                state=cur_state,
                caller_name=caller_name,
                caller_phone=caller_phone,
                turn_index=turn_index * 10 + idx,
            )
            cur_state = res["state"]
            combined_tools.extend(res["tool_calls"])
            if res["reply"]:
                replies.append(res["reply"])
            last_res = res
            if res["should_end"]:
                break

        last_res["reply"] = "；".join(replies)
        last_res["tool_calls"] = combined_tools
        return last_res

    def _process_single_clause(
        self,
        conn: sqlite3.Connection,
        call_id: str,
        utterance: str,
        state: Optional[dict[str, Any]] = None,
        caller_name: Optional[str] = None,
        caller_phone: Optional[str] = None,
        turn_index: int = 1,
    ) -> dict[str, Any]:
        """Process a single intent clause, execute tools, and return updated state and reply."""
        settings = load_settings(conn)
        templates = settings.get("templates", {})
        cur_state: dict[str, Any] = json.loads(json.dumps(state or {}))
        slots: dict[str, Any] = cur_state.setdefault("slots", {})
        tool_calls: list[dict[str, Any]] = []

        # Seed caller identity if provided externally
        if caller_name and not _is_generic_name(caller_name):
            slots.setdefault("customer_name", caller_name.strip())
        if caller_phone and caller_phone.strip():
            slots.setdefault("phone", caller_phone.strip())

        # Optional LLM NLU extraction (falls back transparently if unavailable)
        llm_hint = _maybe_llm_extract(self.config, utterance, settings, cur_state)
        prev_intent = cur_state.get("intent")
        prev_completed = bool(cur_state.get("completed"))
        active_intent = None if prev_completed else prev_intent
        intent = detect_intent(utterance, active_intent, current_completed=prev_completed)
        if llm_hint and isinstance(llm_hint.get("intent"), str) and intent == "fallback":
            candidate = llm_hint["intent"]
            if candidate in (
                "book",
                "reschedule",
                "cancel",
                "confirm",
                "lookup_ticket",
                "lookup_appointment",
                "waitlist",
                "business_hours",
                "escalate",
            ):
                intent = candidate

        # Extract slots from utterance
        work_days = settings.get("work_days", [1, 2, 3, 4, 5, 6, 7])
        found_date = extract_date(utterance, work_days=work_days)
        found_time, period_hint = extract_time(utterance)
        time_pref = extract_time_preference(utterance)
        found_services = extract_services(utterance, settings)
        negated_services = extract_negated_services(utterance, settings)
        found_service = found_services[0] if found_services else None
        ids_phone = extract_ids_and_phone(utterance)
        found_name = extract_name(utterance)

        is_group_or_cond = any(
            cond in utterance for cond in ("如果", "假如", "要是", "两位", "两个人", "俩人", "两名", "两位师傅")
        )
        if (
            intent == "fallback"
            and (found_service or negated_services)
            and (found_date or found_time)
            and not is_group_or_cond
        ):
            intent = "book"

        found_combo_duration: Optional[int] = None
        if len(found_services) >= 2 and intent in ("book", "waitlist"):
            found_service, found_combo_duration = resolve_combo_service(settings, found_services)

        # Accept bare confirmation after a reminder or lookup prompt
        awaiting = cur_state.get("awaiting_slot")
        if awaiting == "confirm_choice" and intent == "fallback":
            bare = utterance.strip(" ，。,.!！").lower()
            if bare in ("好的", "好", "确认", "没问题", "好的确认", "准时到", "ok", "yes", "confirm"):
                intent = "confirm"

        # If we specifically asked for customer_name or appointment_id on the prior turn, accept short bare-name answer
        if (
            awaiting in ("customer_name", "appointment_id")
            and intent == prev_intent
            and not found_name
            and not ids_phone["appointment_id"]
            and not found_date
            and not found_time
            and not found_service
            and not time_pref
        ):
            cleaned = utterance.strip(" ，。,.!！")
            if (
                1 < len(cleaned) <= 16
                and not any(ch.isdigit() for ch in cleaned)
                and not any(
                    kw in cleaned
                    for kw in (
                        "预约",
                        "改期",
                        "改到",
                        "改成",
                        "换成",
                        "不对",
                        "我说的是",
                        "算了",
                        "取消",
                        "工单",
                        "人工",
                        "营业",
                        "查询",
                        "查一下",
                        "候补",
                        "排队",
                    )
                )
            ):
                found_name = cleaned

        # Merge optional LLM-extracted slots when regex extractors found nothing
        if llm_hint:
            if not found_date and isinstance(llm_hint.get("date"), str):
                found_date = extract_date(llm_hint["date"], work_days=work_days) or (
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

        # Clear transient slots BEFORE applying newly extracted ones when starting a fresh booking
        if intent != active_intent:
            cur_state["completed"] = False
            if intent == "book" and (active_intent in ("reschedule", "cancel") or prev_intent in ("reschedule", "cancel")):
                slots.pop("date", None)
                slots.pop("time", None)
                slots.pop("appointment_id", None)
                slots.pop("duration_min", None)
            if intent == "waitlist":
                if not found_date and not slots.get("date") and cur_state.get("last_conflict_date"):
                    slots["date"] = cur_state["last_conflict_date"]
                if not found_time and not slots.get("time") and cur_state.get("last_conflict_time"):
                    slots["time"] = cur_state["last_conflict_time"]
                if not found_service and not slots.get("service") and cur_state.get("last_conflict_service"):
                    slots["service"] = cur_state["last_conflict_service"]
                if not found_combo_duration and not slots.get("duration_min") and cur_state.get("last_conflict_duration"):
                    slots["duration_min"] = cur_state["last_conflict_duration"]

        if found_date:
            slots["date"] = found_date
        if found_time:
            slots["time"] = found_time
        if found_service:
            slots["service"] = found_service
            if found_combo_duration is not None:
                slots["duration_min"] = found_combo_duration
            else:
                slots.pop("duration_min", None)
        if ids_phone["ticket_id"]:
            slots["ticket_id"] = ids_phone["ticket_id"]
        if ids_phone["appointment_id"]:
            slots["appointment_id"] = ids_phone["appointment_id"]
        if ids_phone["phone"]:
            slots["phone"] = ids_phone["phone"]
        if found_name:
            slots["customer_name"] = found_name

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
            services = settings.get("services", [])
            asks_all = any(k in utterance for k in ("有哪些服务", "服务项目", "全部服务")) or "what services" in utterance.lower()
            matched_svc = next((s for s in services if s["name"] == found_service), None) if found_service else None
            if matched_svc and not asks_all:
                reply = (
                    f"{matched_svc['name']}时长 {matched_svc['duration_min']} 分钟，参考收费 {matched_svc.get('price', 0)} 元。"
                    f"{settings.get('business_name', 'CallDesk')} 营业时间为每日 "
                    f"{settings.get('open_time', '09:00')} - {settings.get('close_time', '18:00')}，如需预约请直接告诉我日期和时间。"
                )
            else:
                svc_desc = "、".join(
                    f"{s['name']}({s['duration_min']}分钟/{s.get('price', 0)}元)"
                    for s in services
                )
                reply = (
                    f"{settings.get('business_name', 'CallDesk')} 营业时间为每日 "
                    f"{settings.get('open_time', '09:00')} - {settings.get('close_time', '18:00')}。"
                    f"目前支持的服务项目有：{svc_desc}。如需预约请告诉我您想预约的日期与时间。"
                )
            cur_state["completed"] = True

        elif intent == "lookup_appointment":
            has_lookup_key = bool(
                slots.get("appointment_id")
                or slots.get("phone")
                or (slots.get("customer_name") and not _is_generic_name(slots.get("customer_name")))
            )
            if not has_lookup_key:
                cur_state["awaiting_slot"] = "appointment_id"
                reply = "请问您的预约单号（如 APT-XXXX）、姓名或手机号是多少？"
            else:
                try:
                    appts = lookup_appointments(
                        conn,
                        appointment_id=slots.get("appointment_id"),
                        customer_name=slots.get("customer_name"),
                        phone=slots.get("phone"),
                        date_hint=found_date,
                        service_hint=found_service,
                    )
                    tool_calls.append(
                        {
                            "tool": "lookup_appointments",
                            "args": {
                                "appointment_id": slots.get("appointment_id"),
                                "customer_name": slots.get("customer_name"),
                            },
                            "result": {"count": len(appts), "appointments": appts[:3]},
                            "status": "ok",
                        }
                    )
                    if len(appts) == 1:
                        a = appts[0]
                        slots["appointment_id"] = a["id"]
                        slots["service"] = a["service"]
                        slots["date"] = a["start_at"][:10]
                        slots["time"] = a["start_at"][11:16]
                        reply = (
                            f"为您查到预约 {a['id']}：{a['start_at']} 的{a['service']}（时长{a['duration_min']}分钟，"
                            f"状态：{a['status']}）。如需确认到店、改期或取消请直接告诉我。"
                        )
                        if a.get("confirmation_status") != "confirmed" and a.get("status") in ("booked", "rescheduled"):
                            cur_state["awaiting_slot"] = "confirm_choice"
                    else:
                        summary = "；".join(f"{a['id']}({a['start_at']} {a['service']})" for a in appts[:3])
                        reply = f"为您查到 {len(appts)} 条有效预约：{summary}。如需改期或取消，请说明具体单号或服务项目。"
                    cur_state["completed"] = True
                except APIError as exc:
                    tool_calls.append(
                        {
                            "tool": "lookup_appointments",
                            "args": {"appointment_id": slots.get("appointment_id")},
                            "error": exc.message,
                            "status": "error",
                        }
                    )
                    cur_state["awaiting_slot"] = "appointment_id"
                    reply = f"未查到有效预约（{exc.message}），请提供预约单号（如 APT-XXXX）或预约人姓名。"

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

        elif intent == "confirm":
            try:
                confirmed = confirm_appointment(
                    conn,
                    appointment_id=slots.get("appointment_id"),
                    customer_name=slots.get("customer_name"),
                    phone=slots.get("phone"),
                    date_hint=found_date,
                    service_hint=found_service,
                    disambiguate=True,
                    idempotency_key=f"{call_id}:turn:{turn_index}:confirm",
                )
                slots["appointment_id"] = confirmed["id"]
                slots["service"] = confirmed["service"]
                slots["date"] = confirmed["start_at"][:10]
                slots["time"] = confirmed["start_at"][11:16]
                tool_calls.append(
                    {
                        "tool": "confirm_appointment",
                        "args": {"appointment_id": confirmed["id"]},
                        "result": confirmed,
                        "status": "ok",
                    }
                )
                reply = templates.get(
                    "confirm_confirmed",
                    "好的，已为您确认预约 {appointment_id}：{start_at} 的{service}（时长{duration_min}分钟）。我们届时准时为您保留时段，期待您的光临！",
                ).format(appointment_id=confirmed["id"], **confirmed)
                cur_state["completed"] = True
            except APIError as exc:
                tool_calls.append(
                    {"tool": "confirm_appointment", "args": {}, "error": exc.message, "status": "error"}
                )
                if exc.code == "AMBIGUOUS_APPOINTMENT":
                    cur_state["awaiting_slot"] = "appointment_id"
                    reply = exc.message
                elif exc.code in ("APPOINTMENT_CANCELLED", "APPOINTMENT_DONE"):
                    cur_state["awaiting_slot"] = None
                    reply = f"{exc.message} 如需重新预约，请告诉我日期、时间与服务项目。"
                else:
                    cur_state["awaiting_slot"] = "appointment_id"
                    reply = "未找到待确认的有效预约，请提供预约单号（如 APT-XXXX）、姓名或手机号。"

        elif intent == "cancel":
            try:
                cancelled = cancel_appointment(
                    conn,
                    appointment_id=slots.get("appointment_id"),
                    customer_name=slots.get("customer_name"),
                    phone=slots.get("phone"),
                    date_hint=found_date,
                    service_hint=found_service,
                    disambiguate=True,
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
                wl_matches = cancelled.get("waitlist_matches") or []
                if wl_matches:
                    reply += f"（后台已将 {len(wl_matches)} 条同档候补标记为待回电通知）"
                slots.pop("appointment_id", None)
                cur_state["completed"] = True
            except APIError as exc:
                tool_calls.append(
                    {"tool": "cancel_appointment", "args": {}, "error": exc.message, "status": "error"}
                )
                cur_state["awaiting_slot"] = "appointment_id"
                if exc.code == "AMBIGUOUS_APPOINTMENT":
                    reply = exc.message
                else:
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
                    if not any(s.get("available") for s in avail["slots"]):
                        cur_state["awaiting_slot"] = "date"
                        slots.pop("date", None)
                        reply = _format_unavailable_day_hint(avail, target_date)
                    else:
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
                        new_service=found_service,
                        date_hint=found_date if not found_service else None,
                        service_hint=found_service,
                        disambiguate=True,
                        idempotency_key=f"{call_id}:turn:{turn_index}:reschedule:{new_start_at}:{found_service or ''}",
                    )
                    slots["appointment_id"] = updated["id"]
                    slots["service"] = updated["service"]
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
                    wl_matches = updated.get("waitlist_matches") or []
                    if wl_matches:
                        reply += f"（后台已将 {len(wl_matches)} 条同档候补标记为待回电通知）"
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
                    if exc.code in ("SLOT_CONFLICT", "SLOT_BLACKED_OUT"):
                        avail = check_availability(conn, target_date, slots.get("service"))
                        open_str = _format_open_slots(avail["slots"], period_hint, target_time=target_time)
                        cur_state["awaiting_slot"] = "time"
                        slots.pop("time", None)
                        reply = f"{exc.message}。{target_date} 临近空闲时段：{open_str}，您看换到几点合适？"
                    elif exc.code == "AMBIGUOUS_APPOINTMENT":
                        cur_state["awaiting_slot"] = "appointment_id"
                        reply = exc.message
                    else:
                        cur_state["awaiting_slot"] = "appointment_id"
                        reply = f"{exc.message}。请提供您的预约单号（如 APT-XXXX）或姓名。"

        elif intent == "waitlist":
            target_date = slots.get("date") or cur_state.get("last_conflict_date")
            target_time = slots.get("time") or cur_state.get("last_conflict_time") or ""
            service_name = slots.get("service") or cur_state.get("last_conflict_service")
            cust_name = slots.get("customer_name")
            if not target_date:
                cur_state["awaiting_slot"] = "date"
                reply = "好的，请问您想登记哪一天的候补？例如“候补明天下午两点”。"
            elif not cust_name or _is_generic_name(cust_name):
                cur_state["awaiting_slot"] = "customer_name"
                reply = f"好的，可为您登记 {target_date} 的候补队列。请问怎么称呼您？"
            else:
                if not service_name:
                    service_name, _ = resolve_service(settings, None)
                    slots["service"] = service_name
                try:
                    wl = add_to_waitlist(
                        conn,
                        customer_name=cust_name,
                        phone=slots.get("phone", ""),
                        service=service_name,
                        desired_date=target_date,
                        preferred_time=target_time,
                        duration_min=slots.get("duration_min"),
                        notes="语音通话自动候补登记",
                        call_id=call_id,
                        idempotency_key=f"{call_id}:waitlist:{target_date}:{target_time}:{service_name}:{cust_name}",
                    )
                    tool_calls.append(
                        {
                            "tool": "add_to_waitlist",
                            "args": {
                                "customer_name": cust_name,
                                "desired_date": target_date,
                                "preferred_time": target_time,
                                "service": wl["service"],
                            },
                            "result": wl,
                            "status": "ok",
                        }
                    )
                    time_label = f" {wl['preferred_time']}" if wl.get("preferred_time") else "（任意空闲时段）"
                    reply = templates.get(
                        "waitlist_confirmed",
                        "已为您登记候补（{waitlist_id}），日期 {desired_date}{time_label}，项目 {service}。一旦有空位释放，系统会第一时间提醒门店回电。",
                    ).format(waitlist_id=wl["id"], time_label=time_label, **wl)
                    cur_state["waitlist_id"] = wl["id"]
                    cur_state["completed"] = True
                except APIError as exc:
                    tool_calls.append(
                        {"tool": "add_to_waitlist", "args": {"desired_date": target_date}, "error": exc.message, "status": "error"}
                    )
                    cur_state["awaiting_slot"] = "date"
                    reply = f"候补登记未成功：{exc.message}。请提供今天或之后的日期。"

        elif intent == "book":
            target_date = slots.get("date")
            target_time = slots.get("time")
            service_name = slots.get("service")
            target_duration = slots.get("duration_min")
            cust_name = slots.get("customer_name")

            if negated_services and not found_service and not slots.get("service"):
                allowed = [s["name"] for s in settings.get("services", []) if s["name"] not in negated_services]
                cur_state["awaiting_slot"] = "service"
                allowed_str = "、".join(allowed) if allowed else "暂无其他项目"
                reply = f"已排除{'、'.join(negated_services)}。目前可选服务有：{allowed_str}，请问您想预约哪一项？"
            elif not target_date:
                cur_state["awaiting_slot"] = "date"
                reply = "好的，请问您想预约哪一天？例如“明天”或“后天”。"
            else:
                avail = check_availability(conn, target_date, service_name, duration_min=target_duration)
                open_count = sum(1 for s in avail["slots"] if s["available"])
                tool_calls.append(
                    {
                        "tool": "check_availability",
                        "args": {"date": target_date, "service": avail["service"], "duration_min": avail["duration_min"]},
                        "result": {
                            "date": avail["date"],
                            "open_count": open_count,
                            **({"next_available": avail["next_available"]} if avail.get("next_available") else {}),
                        },
                        "status": "ok",
                    }
                )
                if open_count == 0:
                    cur_state["awaiting_slot"] = "date"
                    cur_state["last_conflict_date"] = target_date
                    cur_state["last_conflict_time"] = target_time or ""
                    cur_state["last_conflict_service"] = avail["service"]
                    cur_state["last_conflict_duration"] = avail["duration_min"]
                    slots.pop("date", None)
                    blks = avail.get("blackouts") or []
                    blk_hint = ""
                    if blks and not avail.get("closed"):
                        reasons = "、".join(dict.fromkeys(b["reason"] for b in blks if b.get("reason")))
                        if reasons:
                            blk_hint = f"（停接原因：{reasons}）"
                    reply = (
                        _format_unavailable_day_hint(avail, target_date)
                        + blk_hint
                        + " 或者回复“登记候补”，有空位时提醒门店联系您。"
                    )
                else:
                    if not target_time and time_pref:
                        picked = _pick_preferred_slot(avail["slots"], time_pref, period_hint)
                        if picked:
                            target_time = picked
                            slots["time"] = picked
                    if not service_name and not target_time:
                        svc_list = "、".join(s["name"] for s in settings.get("services", []))
                        open_str = _format_open_slots(avail["slots"], period_hint)
                        cur_state["awaiting_slot"] = "time"
                        reply = f"{target_date} 可预约时段包括：{open_str}。请问您想预约哪项服务（{svc_list}）以及具体几点？"
                    elif not target_time:
                        open_str = _format_open_slots(avail["slots"], period_hint)
                        cur_state["awaiting_slot"] = "time"
                        reply = f"{target_date}（{avail['service']}）可用时段有：{open_str}。请问您希望预约几点？"
                    elif not cust_name or _is_generic_name(cust_name):
                        probe = probe_slot_status(
                            conn,
                            start_at=f"{target_date}T{target_time}",
                            service=service_name,
                            duration_min=target_duration,
                        )
                        if not probe["available"]:
                            open_str = _format_open_slots(avail["slots"], period_hint, target_time=target_time)
                            cur_state["awaiting_slot"] = "time"
                            slots.pop("time", None)
                            if probe["code"] in ("SLOT_CONFLICT", "SLOT_BLACKED_OUT"):
                                cur_state["last_conflict_date"] = target_date
                                cur_state["last_conflict_time"] = target_time
                                cur_state["last_conflict_service"] = avail["service"]
                                cur_state["last_conflict_duration"] = avail["duration_min"]
                                lead_label = (
                                    f"暂停接单（原因：{probe['blackout_reason']}）"
                                    if probe["code"] == "SLOT_BLACKED_OUT"
                                    else "已被占用"
                                )
                                reply = (
                                    f"抱歉，{target_date}T{target_time} {lead_label}。当天临近空闲时段有：{open_str}，"
                                    "您想改约哪个时间，或回复“登记候补”有空位时通知您？"
                                )
                            else:
                                reply = f"抱歉，{probe['message']}。当天可用时段有：{open_str}，请重新选择。"
                        else:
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
                                duration_min=target_duration,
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
                                        "duration_min": appt["duration_min"],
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
                            if exc.code in ("SLOT_CONFLICT", "SLOT_BLACKED_OUT"):
                                open_str = _format_open_slots(avail["slots"], period_hint, target_time=target_time)
                                cur_state["awaiting_slot"] = "time"
                                cur_state["last_conflict_date"] = target_date
                                cur_state["last_conflict_time"] = target_time
                                cur_state["last_conflict_service"] = avail["service"]
                                cur_state["last_conflict_duration"] = avail["duration_min"]
                                slots.pop("time", None)
                                reason_text = exc.message if exc.code == "SLOT_BLACKED_OUT" else f"抱歉，{start_at} 已被占用"
                                reply = (
                                    f"{reason_text}。当天临近空闲时段有：{open_str}，"
                                    "您想改约哪个时间，或回复“登记候补”有空位时通知您？"
                                )
                            else:
                                cur_state["awaiting_slot"] = "time"
                                slots.pop("time", None)
                                reply = f"预约未能完成：{exc.message}。请重新选择营业时间内的时段。"

        else:
            reply = templates.get(
                "fallback",
                "抱歉我没完全听清。您可以说“预约明天下午三点剪头发”、“改期”、“取消预约”、“查工单 TK-1001”或“转人工”。",
            )

        caller_context = get_caller_context(
            conn,
            customer_name=slots.get("customer_name") or caller_name,
            phone=slots.get("phone") or caller_phone,
        )

        return {
            "reply": reply,
            "intent": intent,
            "tool_calls": tool_calls,
            "state": cur_state,
            "caller_context": caller_context,
            "should_end": should_end,
            "send_digits": send_digits,
            "play_url": play_url,
            "brain_mode": "rules" if not llm_hint else "llm",
        }
