"""Business tool layer backed by SQLite with idempotency and conflict detection."""

from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime, time, timedelta
from typing import Any, Optional

from app.config import mask_phone
from app.db import generate_id, load_settings, local_now, utc_now_iso
from app.models import APIError

ACTIVE_STATUSES = ("booked", "rescheduled", "done")


def _parse_hhmm(value: str) -> time:
    try:
        parts = value.strip().split(":")
        return time(int(parts[0]), int(parts[1]))
    except Exception as exc:
        raise APIError("INVALID_TIME", f"无效时间格式: {value}", 400) from exc


def normalize_date_str(date_str: str) -> date:
    try:
        return datetime.strptime(date_str.strip()[:10], "%Y-%m-%d").date()
    except Exception as exc:
        raise APIError("INVALID_DATE", f"无效日期格式，请使用 YYYY-MM-DD: {date_str}", 400) from exc


def normalize_start_at(start_at: str) -> datetime:
    cleaned = start_at.strip().replace(" ", "T")
    for fmt in ("%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(cleaned[: len("2026-01-01T00:00:00")], fmt)
        except ValueError:
            continue
    raise APIError("INVALID_DATETIME", f"无效时间格式，请使用 YYYY-MM-DDTHH:MM: {start_at}", 400)


def normalize_phone_digits(phone: Optional[str]) -> str:
    """Extract digits from a phone string and normalize common CN/US country prefixes."""
    if not phone:
        return ""
    digits = "".join(ch for ch in str(phone) if ch.isdigit())
    if len(digits) == 13 and digits.startswith("86"):
        return digits[2:]
    if len(digits) == 11 and digits.startswith("1"):
        return digits[1:]
    return digits


def _phones_match(a: Optional[str], b: Optional[str]) -> bool:
    da = normalize_phone_digits(a)
    db = normalize_phone_digits(b)
    if not da or not db:
        return False
    if da == db:
        return True
    if len(da) >= 7 and len(db) >= 7:
        return da[-7:] == db[-7:]
    return False


def resolve_service(settings: dict[str, Any], service_name: Optional[str]) -> tuple[str, int]:
    """Resolve a single or '+'-joined combo service name or alias to (canonical_name, duration_min)."""
    services = settings.get("services") or []
    if not service_name:
        if services:
            first = services[0]
            return str(first["name"]), int(first.get("duration_min", 30))
        return "常规服务", 30

    if "+" in service_name:
        parts = [p.strip() for p in service_name.split("+") if p.strip()]
        if len(parts) >= 2:
            return resolve_combo_service(settings, parts)

    needle = service_name.strip().lower()
    for svc in services:
        name = str(svc["name"])
        aliases = [str(a).lower() for a in svc.get("aliases", [])]
        if needle == name.lower() or needle in aliases or name.lower() in needle:
            return name, int(svc.get("duration_min", 30))
        for alias in aliases:
            if alias and alias in needle:
                return name, int(svc.get("duration_min", 30))
    return service_name.strip(), 30


def resolve_combo_service(settings: dict[str, Any], service_names: list[str]) -> tuple[str, int]:
    """Resolve one or more services into a combined label and summed contiguous duration."""
    deduped: list[str] = []
    total_duration = 0
    for raw in service_names:
        if not raw or not raw.strip():
            continue
        canon, dur = resolve_service(settings, raw)
        if canon not in deduped:
            deduped.append(canon)
            total_duration += int(dur)
    if not deduped:
        return resolve_service(settings, None)
    if len(deduped) == 1:
        return deduped[0], total_duration
    return " + ".join(deduped), total_duration


def _get_idempotent_result(conn: sqlite3.Connection, tool_name: str, key: Optional[str]) -> Optional[dict[str, Any]]:
    if not key:
        return None
    row = conn.execute(
        "SELECT tool_name, result_json FROM idempotency_keys WHERE key = ?",
        (key,),
    ).fetchone()
    if not row:
        return None
    if row["tool_name"] != tool_name:
        raise APIError("IDEMPOTENCY_CONFLICT", f"幂等键 {key} 已被其他工具占用", 409)
    cached = json.loads(row["result_json"])
    if isinstance(cached, dict):
        cached["idempotent_replay"] = True
    return cached


def _save_idempotent_result(conn: sqlite3.Connection, tool_name: str, key: Optional[str], result: dict[str, Any]) -> None:
    if not key:
        return
    conn.execute(
        """
        INSERT OR IGNORE INTO idempotency_keys (key, tool_name, result_json, created_at)
        VALUES (?, ?, ?, ?)
        """,
        (key, tool_name, json.dumps(result, ensure_ascii=False), utc_now_iso()),
    )


def _fetch_day_appointments(
    conn: sqlite3.Connection, day_str: str, exclude_id: Optional[str] = None
) -> list[tuple[datetime, datetime, str]]:
    rows = conn.execute(
        """
        SELECT id, start_at, duration_min
        FROM appointments
        WHERE start_at LIKE ? AND status IN ('booked', 'rescheduled', 'done')
        """,
        (f"{day_str}%",),
    ).fetchall()
    intervals: list[tuple[datetime, datetime, str]] = []
    for row in rows:
        if exclude_id and row["id"] == exclude_id:
            continue
        start_dt = normalize_start_at(row["start_at"])
        end_dt = start_dt + timedelta(minutes=int(row["duration_min"]))
        intervals.append((start_dt, end_dt, row["id"]))
    return intervals


def _has_conflict(
    intervals: list[tuple[datetime, datetime, str]], start_dt: datetime, duration_min: int
) -> Optional[str]:
    end_dt = start_dt + timedelta(minutes=duration_min)
    for existing_start, existing_end, existing_id in intervals:
        if start_dt < existing_end and existing_start < end_dt:
            return existing_id
    return None


def _service_matches_scope(service_name: str, scope: str) -> bool:
    """Return True if a blackout service_scope applies to the requested single or combo service."""
    clean_scope = (scope or "").strip().lower()
    if not clean_scope:
        return True
    parts = [p.strip().lower() for p in (service_name or "").split("+") if p.strip()]
    if not parts:
        return True
    return clean_scope in parts or clean_scope == (service_name or "").strip().lower()


def _fetch_day_blackouts(conn: sqlite3.Connection, day_str: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT id, block_date, start_time, end_time, reason, service_scope, created_at
        FROM blackouts
        WHERE block_date = ?
        ORDER BY start_time ASC, created_at ASC
        """,
        (day_str,),
    ).fetchall()
    result: list[dict[str, Any]] = []
    for row in rows:
        d = normalize_date_str(row["block_date"])
        s_t = _parse_hhmm(row["start_time"])
        e_t = _parse_hhmm(row["end_time"])
        result.append(
            {
                "id": row["id"],
                "block_date": row["block_date"],
                "start_time": row["start_time"],
                "end_time": row["end_time"],
                "start_dt": datetime.combine(d, s_t),
                "end_dt": datetime.combine(d, e_t),
                "reason": row["reason"],
                "service_scope": row["service_scope"],
                "created_at": row["created_at"],
            }
        )
    return result


def _find_blackout_conflict(
    blackouts: list[dict[str, Any]],
    start_dt: datetime,
    duration_min: int,
    service_name: str,
) -> Optional[dict[str, Any]]:
    end_dt = start_dt + timedelta(minutes=duration_min)
    for blk in blackouts:
        if not _service_matches_scope(service_name, blk["service_scope"]):
            continue
        if start_dt < blk["end_dt"] and blk["start_dt"] < end_dt:
            return blk
    return None


def _row_to_blackout(row: sqlite3.Row, impacted_count: int = 0) -> dict[str, Any]:
    return {
        "id": row["id"],
        "block_date": row["block_date"],
        "start_time": row["start_time"],
        "end_time": row["end_time"],
        "reason": row["reason"],
        "service_scope": row["service_scope"],
        "impacted_count": impacted_count,
        "created_at": row["created_at"],
    }


def _find_impacted_appointment_rows(
    conn: sqlite3.Connection,
    block_date: str,
    start_time: str,
    end_time: str,
    service_scope: str = "",
) -> list[sqlite3.Row]:
    d = normalize_date_str(block_date)
    blk_start = datetime.combine(d, _parse_hhmm(start_time))
    blk_end = datetime.combine(d, _parse_hhmm(end_time))
    rows = conn.execute(
        """
        SELECT * FROM appointments
        WHERE start_at LIKE ? AND status IN ('booked', 'rescheduled')
        ORDER BY start_at ASC
        """,
        (f"{d.isoformat()}%",),
    ).fetchall()
    impacted: list[sqlite3.Row] = []
    for r in rows:
        if not _service_matches_scope(r["service"], service_scope):
            continue
        st = normalize_start_at(r["start_at"])
        et = st + timedelta(minutes=int(r["duration_min"]))
        if st < blk_end and blk_start < et:
            impacted.append(r)
    return impacted


def find_impacted_appointments(
    conn: sqlite3.Connection,
    block_date: str,
    start_time: str,
    end_time: str,
    service_scope: str = "",
) -> list[dict[str, Any]]:
    """Return privacy-safe (masked phone) active appointments overlapped by a blackout window."""
    rows = _find_impacted_appointment_rows(conn, block_date, start_time, end_time, service_scope)
    return [
        {
            "id": r["id"],
            "customer_name": r["customer_name"],
            "phone_masked": mask_phone(r["phone"]),
            "has_phone": bool(str(r["phone"] or "").strip()),
            "service": r["service"],
            "start_at": r["start_at"],
            "duration_min": int(r["duration_min"]),
            "status": r["status"],
        }
        for r in rows
    ]


def create_blackout(
    conn: sqlite3.Connection,
    block_date: str,
    start_time: str,
    end_time: str,
    reason: str = "临时停接",
    service_scope: str = "",
    idempotency_key: Optional[str] = None,
) -> dict[str, Any]:
    """Create a temporary shop/service blackout window and report any impacted active bookings."""
    cached = _get_idempotent_result(conn, "create_blackout", idempotency_key)
    if cached is not None:
        return cached

    target_date = normalize_date_str(block_date)
    if target_date < local_now().date():
        raise APIError("OUTSIDE_LEAD_TIME", "不能封锁过去的日期", 400)

    s_t = _parse_hhmm(start_time)
    e_t = _parse_hhmm(end_time)
    if s_t >= e_t:
        raise APIError("INVALID_BLACKOUT_WINDOW", "停接开始时间必须早于结束时间", 400)

    start_norm = f"{s_t.hour:02d}:{s_t.minute:02d}"
    end_norm = f"{e_t.hour:02d}:{e_t.minute:02d}"
    clean_reason = (reason or "临时停接").strip()

    clean_scope = ""
    if service_scope and service_scope.strip():
        settings = load_settings(conn)
        clean_scope, _ = resolve_service(settings, service_scope.strip())

    dup = conn.execute(
        """
        SELECT id FROM blackouts
        WHERE block_date = ? AND start_time = ? AND end_time = ? AND service_scope = ?
        """,
        (target_date.isoformat(), start_norm, end_norm, clean_scope),
    ).fetchone()
    if dup:
        raise APIError("BLACKOUT_DUPLICATE", f"该停接时段已存在（单号 {dup['id']}）", 409)

    blackout_id = generate_id("BLK")
    now_iso = utc_now_iso()
    conn.execute(
        """
        INSERT INTO blackouts (id, block_date, start_time, end_time, reason, service_scope, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (blackout_id, target_date.isoformat(), start_norm, end_norm, clean_reason, clean_scope, now_iso),
    )
    impacted = find_impacted_appointments(conn, target_date.isoformat(), start_norm, end_norm, clean_scope)
    row = conn.execute("SELECT * FROM blackouts WHERE id = ?", (blackout_id,)).fetchone()
    result = _row_to_blackout(row, impacted_count=len(impacted))
    result["impacted_appointments"] = impacted
    _save_idempotent_result(conn, "create_blackout", idempotency_key, result)
    return result


def list_blackouts(
    conn: sqlite3.Connection,
    block_date: Optional[str] = None,
    from_date: Optional[str] = None,
) -> list[dict[str, Any]]:
    """List blackout windows with live impacted appointment counts."""
    where: list[str] = []
    params: list[Any] = []
    if block_date and block_date.strip():
        where.append("block_date = ?")
        params.append(block_date.strip()[:10])
    elif from_date and from_date.strip():
        where.append("block_date >= ?")
        params.append(from_date.strip()[:10])
    clause = f"WHERE {' AND '.join(where)}" if where else ""
    rows = conn.execute(
        f"SELECT * FROM blackouts {clause} ORDER BY block_date ASC, start_time ASC, created_at ASC",
        params,
    ).fetchall()
    items: list[dict[str, Any]] = []
    for row in rows:
        impacted = _find_impacted_appointment_rows(
            conn, row["block_date"], row["start_time"], row["end_time"], row["service_scope"]
        )
        items.append(_row_to_blackout(row, impacted_count=len(impacted)))
    return items


def delete_blackout(conn: sqlite3.Connection, blackout_id: str) -> dict[str, Any]:
    """Delete a blackout window so overlapping slots become bookable again."""
    row = conn.execute("SELECT * FROM blackouts WHERE UPPER(id) = UPPER(?)", (blackout_id.strip(),)).fetchone()
    if not row:
        raise APIError("BLACKOUT_NOT_FOUND", f"未找到停接时段 {blackout_id}", 404)
    conn.execute("DELETE FROM blackouts WHERE id = ?", (row["id"],))
    res = _row_to_blackout(row, impacted_count=0)
    res["deleted"] = True
    return res


def probe_slot_status(
    conn: sqlite3.Connection,
    start_at: str,
    service: Optional[str] = None,
    duration_min: Optional[int] = None,
) -> dict[str, Any]:
    """Check whether an exact start_at + service/duration can be booked right now without mutating DB."""
    settings = load_settings(conn)
    canonical_service, default_dur = resolve_service(settings, service)
    actual_duration = int(duration_min) if duration_min else default_dur
    start_dt = normalize_start_at(start_at)
    end_dt = start_dt + timedelta(minutes=actual_duration)
    now_dt = local_now()
    lead_min = max(0, int(settings.get("lead_time_min", 30)))

    if start_dt.date() < now_dt.date():
        return {"available": False, "code": "OUTSIDE_LEAD_TIME", "message": "不能预约过去的日期"}
    if start_dt < now_dt + timedelta(minutes=lead_min):
        return {"available": False, "code": "OUTSIDE_LEAD_TIME", "message": f"预约需至少提前 {lead_min} 分钟"}

    work_days = [int(d) for d in settings.get("work_days", [1, 2, 3, 4, 5, 6, 7])]
    if start_dt.isoweekday() not in work_days:
        return {"available": False, "code": "OUTSIDE_BUSINESS_HOURS", "message": f"{start_dt.date().isoformat()} 非营业日"}

    open_t = _parse_hhmm(settings.get("open_time", "09:00"))
    close_t = _parse_hhmm(settings.get("close_time", "18:00"))
    if start_dt < datetime.combine(start_dt.date(), open_t) or end_dt > datetime.combine(start_dt.date(), close_t):
        return {
            "available": False,
            "code": "OUTSIDE_BUSINESS_HOURS",
            "message": f"所选时段超出营业时间（{settings.get('open_time')} - {settings.get('close_time')}）",
        }

    day_str = start_dt.date().isoformat()
    blk = _find_blackout_conflict(_fetch_day_blackouts(conn, day_str), start_dt, actual_duration, canonical_service)
    if blk:
        return {
            "available": False,
            "code": "SLOT_BLACKED_OUT",
            "blackout_reason": blk["reason"],
            "blackout_id": blk["id"],
            "message": f"时段 {start_dt.strftime('%Y-%m-%dT%H:%M')} 暂停接单（原因：{blk['reason']}）",
        }

    conflict_id = _has_conflict(_fetch_day_appointments(conn, day_str), start_dt, actual_duration)
    if conflict_id:
        return {
            "available": False,
            "code": "SLOT_CONFLICT",
            "conflict_id": conflict_id,
            "message": f"时段 {start_dt.strftime('%Y-%m-%dT%H:%M')} 已被预约（冲突单号 {conflict_id}）",
        }

    return {"available": True, "service": canonical_service, "duration_min": actual_duration}


def _row_to_appointment(row: sqlite3.Row) -> dict[str, Any]:
    keys = row.keys()
    return {
        "id": row["id"],
        "customer_name": row["customer_name"],
        "phone": row["phone"],
        "phone_masked": mask_phone(row["phone"]),
        "has_phone": bool(str(row["phone"] or "").strip()),
        "service": row["service"],
        "start_at": row["start_at"],
        "duration_min": int(row["duration_min"]),
        "status": row["status"],
        "confirmation_status": row["confirmation_status"] if "confirmation_status" in keys else "unconfirmed",
        "reminded_at": row["reminded_at"] if "reminded_at" in keys else "",
        "confirmed_at": row["confirmed_at"] if "confirmed_at" in keys else "",
        "notes": row["notes"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _compute_day_availability(
    conn: sqlite3.Connection,
    target_date: date,
    settings: dict[str, Any],
    canonical_service: str,
    duration_min: int,
) -> dict[str, Any]:
    work_days = [int(d) for d in settings.get("work_days", [1, 2, 3, 4, 5, 6, 7])]
    if target_date.isoweekday() not in work_days:
        return {
            "date": target_date.isoformat(),
            "service": canonical_service,
            "duration_min": duration_min,
            "slots": [],
            "closed": True,
        }

    open_t = _parse_hhmm(settings.get("open_time", "09:00"))
    close_t = _parse_hhmm(settings.get("close_time", "18:00"))
    step_min = max(5, int(settings.get("slot_step_min", 30)))
    lead_min = max(0, int(settings.get("lead_time_min", 30)))

    day_start = datetime.combine(target_date, open_t)
    day_end = datetime.combine(target_date, close_t)
    now_dt = local_now()
    earliest_allowed = now_dt + timedelta(minutes=lead_min)
    intervals = _fetch_day_appointments(conn, target_date.isoformat())
    day_blackouts = _fetch_day_blackouts(conn, target_date.isoformat())

    slots: list[dict[str, Any]] = []
    cursor = day_start
    while cursor + timedelta(minutes=duration_min) <= day_end:
        conflict_id = _has_conflict(intervals, cursor, duration_min)
        blk = _find_blackout_conflict(day_blackouts, cursor, duration_min, canonical_service)
        available = conflict_id is None and blk is None
        reason = None
        blackout_reason = None
        if conflict_id is not None:
            reason = "booked"
        elif blk is not None:
            reason = "blackout"
            blackout_reason = blk["reason"]
        elif target_date < now_dt.date():
            available = False
            reason = "past_date"
        elif target_date == now_dt.date() and cursor < earliest_allowed:
            available = False
            reason = "lead_time"

        slot_item: dict[str, Any] = {
            "start_at": cursor.strftime("%Y-%m-%dT%H:%M"),
            "available": available,
        }
        if reason:
            slot_item["reason"] = reason
        if blackout_reason:
            slot_item["blackout_reason"] = blackout_reason
        slots.append(slot_item)
        cursor += timedelta(minutes=step_min)

    return {
        "date": target_date.isoformat(),
        "service": canonical_service,
        "duration_min": duration_min,
        "slots": slots,
        "blackouts": [
            {
                "id": b["id"],
                "start_time": b["start_time"],
                "end_time": b["end_time"],
                "reason": b["reason"],
                "service_scope": b["service_scope"],
            }
            for b in day_blackouts
        ],
        "closed": False,
    }


def check_availability(
    conn: sqlite3.Connection,
    date_str: str,
    service: Optional[str] = None,
    duration_min: Optional[int] = None,
    idempotency_key: Optional[str] = None,
) -> dict[str, Any]:
    """Calculate open and busy slots for a given date and optional service/combo duration."""
    cached = _get_idempotent_result(conn, "check_availability", idempotency_key)
    if cached is not None:
        return cached

    target_date = normalize_date_str(date_str)
    settings = load_settings(conn)
    canonical_service, default_dur = resolve_service(settings, service)
    effective_dur = int(duration_min) if duration_min else default_dur

    result = _compute_day_availability(conn, target_date, settings, canonical_service, effective_dur)
    has_open = any(s.get("available") for s in result["slots"])
    if not has_open:
        search_start = max(target_date, local_now().date())
        for offset in range(1, 8):
            cand_date = search_start + timedelta(days=offset)
            if cand_date == target_date:
                continue
            cand = _compute_day_availability(conn, cand_date, settings, canonical_service, effective_dur)
            open_times = [s["start_at"].split("T")[1] for s in cand["slots"] if s.get("available")]
            if open_times:
                result["next_available"] = {
                    "date": cand["date"],
                    "open_slots": open_times[:6],
                }
                break

    _save_idempotent_result(conn, "check_availability", idempotency_key, result)
    return result


def book_appointment(
    conn: sqlite3.Connection,
    customer_name: str,
    phone: str,
    service: str,
    start_at: str,
    duration_min: Optional[int] = None,
    notes: str = "",
    idempotency_key: Optional[str] = None,
) -> dict[str, Any]:
    """Book an appointment after checking business rules, conflicts, and idempotency."""
    cached = _get_idempotent_result(conn, "book_appointment", idempotency_key)
    if cached is not None:
        return cached

    if not customer_name or not customer_name.strip():
        raise APIError("INVALID_CUSTOMER", "预约人姓名不能为空", 400)

    settings = load_settings(conn)
    canonical_service, default_dur = resolve_service(settings, service)
    actual_duration = int(duration_min) if duration_min else default_dur

    start_dt = normalize_start_at(start_at)
    end_dt = start_dt + timedelta(minutes=actual_duration)
    now_dt = local_now()
    lead_min = max(0, int(settings.get("lead_time_min", 30)))
    if start_dt.date() < now_dt.date():
        raise APIError("OUTSIDE_LEAD_TIME", "不能预约过去的日期", 400)
    if start_dt < now_dt + timedelta(minutes=lead_min):
        raise APIError("OUTSIDE_LEAD_TIME", f"预约需至少提前 {lead_min} 分钟", 400)

    work_days = [int(d) for d in settings.get("work_days", [1, 2, 3, 4, 5, 6, 7])]
    if start_dt.isoweekday() not in work_days:
        raise APIError("OUTSIDE_BUSINESS_HOURS", f"{start_dt.date().isoformat()} 非营业日", 400)

    open_t = _parse_hhmm(settings.get("open_time", "09:00"))
    close_t = _parse_hhmm(settings.get("close_time", "18:00"))
    day_open = datetime.combine(start_dt.date(), open_t)
    day_close = datetime.combine(start_dt.date(), close_t)
    if start_dt < day_open or end_dt > day_close:
        raise APIError(
            "OUTSIDE_BUSINESS_HOURS",
            f"所选时段超出营业时间（{settings.get('open_time')} - {settings.get('close_time')}）",
            400,
        )

    day_str = start_dt.date().isoformat()
    blk = _find_blackout_conflict(_fetch_day_blackouts(conn, day_str), start_dt, actual_duration, canonical_service)
    if blk:
        raise APIError(
            "SLOT_BLACKED_OUT",
            f"时段 {start_dt.strftime('%Y-%m-%dT%H:%M')} 暂停接单（原因：{blk['reason']}）",
            409,
        )

    intervals = _fetch_day_appointments(conn, day_str)
    conflict_id = _has_conflict(intervals, start_dt, actual_duration)
    if conflict_id:
        raise APIError(
            "SLOT_CONFLICT",
            f"时段 {start_dt.strftime('%Y-%m-%dT%H:%M')} 已被预约（冲突单号 {conflict_id}）",
            409,
        )

    appt_id = generate_id("APT")
    now_iso = utc_now_iso()
    normalized_start = start_dt.strftime("%Y-%m-%dT%H:%M")
    conn.execute(
        """
        INSERT INTO appointments (
            id, customer_name, phone, service, start_at, duration_min, status, notes, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, 'booked', ?, ?, ?)
        """,
        (
            appt_id,
            customer_name.strip(),
            (phone or "").strip(),
            canonical_service,
            normalized_start,
            actual_duration,
            (notes or "").strip(),
            now_iso,
            now_iso,
        ),
    )
    row = conn.execute("SELECT * FROM appointments WHERE id = ?", (appt_id,)).fetchone()
    result = _row_to_appointment(row)
    _save_idempotent_result(conn, "book_appointment", idempotency_key, result)
    return result


def lookup_appointments(
    conn: sqlite3.Connection,
    appointment_id: Optional[str] = None,
    customer_name: Optional[str] = None,
    phone: Optional[str] = None,
    date_hint: Optional[str] = None,
    service_hint: Optional[str] = None,
    include_cancelled: bool = False,
    idempotency_key: Optional[str] = None,
) -> list[dict[str, Any]]:
    """Find matching appointments by ID, normalized phone, or customer name."""
    cached = _get_idempotent_result(conn, "lookup_appointments", idempotency_key)
    if cached is not None:
        return list(cached.get("items", []))

    if appointment_id and appointment_id.strip():
        row = conn.execute(
            "SELECT * FROM appointments WHERE UPPER(id) = UPPER(?)",
            (appointment_id.strip(),),
        ).fetchone()
        if not row:
            raise APIError("APPOINTMENT_NOT_FOUND", f"未找到预约单号 {appointment_id}", 404)
        items = [_row_to_appointment(row)]
        _save_idempotent_result(conn, "lookup_appointments", idempotency_key, {"items": items})
        return items

    statuses = ("booked", "rescheduled", "done", "cancelled") if include_cancelled else ("booked", "rescheduled")
    placeholders = ",".join("?" for _ in statuses)
    rows = conn.execute(
        f"SELECT * FROM appointments WHERE status IN ({placeholders}) ORDER BY start_at ASC",
        statuses,
    ).fetchall()

    candidates: list[sqlite3.Row] = []
    if phone and normalize_phone_digits(phone):
        candidates = [r for r in rows if _phones_match(r["phone"], phone)]
    if not candidates and customer_name and customer_name.strip():
        needle = customer_name.strip().lower()
        candidates = [r for r in rows if str(r["customer_name"]).strip().lower() == needle]

    if date_hint and len(candidates) > 1:
        by_date = [r for r in candidates if str(r["start_at"]).startswith(date_hint)]
        if by_date:
            candidates = by_date
    if service_hint and len(candidates) > 1:
        settings = load_settings(conn)
        canon_svc, _ = resolve_service(settings, service_hint)
        by_svc = [r for r in candidates if r["service"] == canon_svc]
        if by_svc:
            candidates = by_svc

    if not candidates:
        raise APIError("APPOINTMENT_NOT_FOUND", "未找到有效的预约记录", 404)

    items = [_row_to_appointment(r) for r in candidates]
    _save_idempotent_result(conn, "lookup_appointments", idempotency_key, {"items": items})
    return items


def get_caller_context(
    conn: sqlite3.Connection,
    customer_name: Optional[str] = None,
    phone: Optional[str] = None,
) -> dict[str, Any]:
    """Return privacy-safe caller context (active appointments & open tickets) for Call Desk display."""
    active_appts: list[dict[str, Any]] = []
    open_tickets: list[dict[str, Any]] = []

    has_phone = bool(phone and normalize_phone_digits(phone))
    has_name = bool(customer_name and customer_name.strip() and customer_name.strip() not in ("访客", "匿名来电", "语音来电"))
    if not has_phone and not has_name:
        return {"appointments": [], "tickets": [], "is_repeat_caller": False}

    appt_rows = conn.execute(
        "SELECT * FROM appointments WHERE status IN ('booked', 'rescheduled') ORDER BY start_at ASC"
    ).fetchall()
    for r in appt_rows:
        matched = (has_phone and _phones_match(r["phone"], phone)) or (
            has_name and str(r["customer_name"]).strip().lower() == str(customer_name).strip().lower()
        )
        if matched:
            active_appts.append(
                {
                    "id": r["id"],
                    "customer_name": r["customer_name"],
                    "phone_masked": mask_phone(r["phone"]),
                    "service": r["service"],
                    "start_at": r["start_at"],
                    "duration_min": int(r["duration_min"]),
                    "status": r["status"],
                }
            )

    ticket_rows = conn.execute(
        "SELECT * FROM tickets WHERE status != 'resolved' ORDER BY created_at DESC LIMIT 10"
    ).fetchall()
    masked_target = mask_phone(phone) if has_phone else ""
    for t in ticket_rows:
        matched = (has_phone and masked_target != "****" and t["phone_masked"] == masked_target) or (
            has_name and str(t["customer_name"]).strip().lower() == str(customer_name).strip().lower()
        )
        if matched:
            open_tickets.append(
                {
                    "id": t["id"],
                    "issue": t["issue"],
                    "status": t["status"],
                    "eta": t["eta"],
                }
            )

    return {
        "appointments": active_appts[:5],
        "tickets": open_tickets[:5],
        "is_repeat_caller": bool(active_appts or open_tickets),
    }


def _find_target_appointment(
    conn: sqlite3.Connection,
    appointment_id: Optional[str] = None,
    customer_name: Optional[str] = None,
    phone: Optional[str] = None,
    date_hint: Optional[str] = None,
    service_hint: Optional[str] = None,
    disambiguate: bool = False,
) -> sqlite3.Row:
    if appointment_id:
        row = conn.execute(
            "SELECT * FROM appointments WHERE UPPER(id) = UPPER(?)",
            (appointment_id.strip(),),
        ).fetchone()
        if not row:
            raise APIError("APPOINTMENT_NOT_FOUND", f"未找到预约单号 {appointment_id}", 404)
        return row

    active_rows = conn.execute(
        """
        SELECT * FROM appointments
        WHERE status IN ('booked', 'rescheduled')
        ORDER BY start_at ASC
        """
    ).fetchall()

    candidates: list[sqlite3.Row] = []
    if phone and normalize_phone_digits(phone):
        candidates = [r for r in active_rows if _phones_match(r["phone"], phone)]

    if not candidates and customer_name and customer_name.strip():
        needle = customer_name.strip().lower()
        candidates = [r for r in active_rows if str(r["customer_name"]).strip().lower() == needle]

    if not candidates:
        raise APIError("APPOINTMENT_NOT_FOUND", "未找到可操作的有效预约记录", 404)

    if len(candidates) > 1:
        narrowed = candidates
        if date_hint:
            by_date = [r for r in narrowed if str(r["start_at"]).startswith(date_hint)]
            if by_date:
                narrowed = by_date
        if service_hint and len(narrowed) > 1:
            settings = load_settings(conn)
            canon_svc, _ = resolve_service(settings, service_hint)
            by_svc = [r for r in narrowed if r["service"] == canon_svc]
            if by_svc:
                narrowed = by_svc
        candidates = narrowed

    if disambiguate and len(candidates) > 1:
        summary = "、".join(f"{r['id']}({r['start_at']} {r['service']})" for r in candidates[:4])
        raise APIError(
            "AMBIGUOUS_APPOINTMENT",
            f"您名下有多个有效预约：{summary}，请说明要操作哪一个单号或服务项目",
            409,
        )

    return candidates[-1]


def _row_to_waitlist(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "customer_name": row["customer_name"],
        "phone_masked": row["phone_masked"],
        "service": row["service"],
        "desired_date": row["desired_date"],
        "preferred_time": row["preferred_time"],
        "duration_min": int(row["duration_min"]),
        "status": row["status"],
        "notified_by_appt_id": row["notified_by_appt_id"],
        "notes": row["notes"],
        "call_id": row["call_id"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def add_to_waitlist(
    conn: sqlite3.Connection,
    customer_name: str,
    phone: str,
    service: str,
    desired_date: str,
    preferred_time: Optional[str] = None,
    duration_min: Optional[int] = None,
    notes: str = "",
    call_id: str = "",
    idempotency_key: Optional[str] = None,
) -> dict[str, Any]:
    """Register a caller on the slot-release callback waitlist with idempotency."""
    cached = _get_idempotent_result(conn, "add_to_waitlist", idempotency_key)
    if cached is not None:
        return cached

    if not customer_name or not customer_name.strip():
        raise APIError("INVALID_CUSTOMER", "候补客户姓名不能为空", 400)

    target_date = normalize_date_str(desired_date)
    if target_date < local_now().date():
        raise APIError("OUTSIDE_LEAD_TIME", "不能登记过去日期的候补", 400)

    pref_clean = ""
    if preferred_time and preferred_time.strip():
        parsed_t = _parse_hhmm(preferred_time)
        pref_clean = f"{parsed_t.hour:02d}:{parsed_t.minute:02d}"

    settings = load_settings(conn)
    canonical_service, default_dur = resolve_service(settings, service)
    actual_dur = int(duration_min) if duration_min else default_dur

    waitlist_id = generate_id("WL")
    now_iso = utc_now_iso()
    masked = mask_phone(phone)
    conn.execute(
        """
        INSERT INTO waitlist (
            id, customer_name, phone, phone_masked, service, desired_date,
            preferred_time, duration_min, status, notified_by_appt_id, notes, call_id,
            created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'waiting', '', ?, ?, ?, ?)
        """,
        (
            waitlist_id,
            customer_name.strip(),
            (phone or "").strip(),
            masked,
            canonical_service,
            target_date.isoformat(),
            pref_clean,
            actual_dur,
            (notes or "").strip(),
            (call_id or "").strip(),
            now_iso,
            now_iso,
        ),
    )
    row = conn.execute("SELECT * FROM waitlist WHERE id = ?", (waitlist_id,)).fetchone()
    result = _row_to_waitlist(row)
    _save_idempotent_result(conn, "add_to_waitlist", idempotency_key, result)
    return result


def list_waitlist(
    conn: sqlite3.Connection,
    desired_date: Optional[str] = None,
    status: Optional[str] = None,
) -> list[dict[str, Any]]:
    where: list[str] = []
    params: list[Any] = []
    if desired_date and desired_date.strip():
        where.append("desired_date = ?")
        params.append(desired_date.strip()[:10])
    if status and status.strip():
        where.append("status = ?")
        params.append(status.strip())
    clause = f"WHERE {' AND '.join(where)}" if where else ""
    rows = conn.execute(
        f"SELECT * FROM waitlist {clause} ORDER BY desired_date ASC, preferred_time ASC, created_at ASC",
        params,
    ).fetchall()
    return [_row_to_waitlist(r) for r in rows]


def _services_compatible(waitlist_service: str, released_service: str) -> bool:
    wl = (waitlist_service or "").strip().lower()
    rel = (released_service or "").strip().lower()
    if not wl or wl == rel:
        return True
    rel_parts = {p.strip() for p in rel.split("+") if p.strip()}
    wl_parts = {p.strip() for p in wl.split("+") if p.strip()}
    return bool(wl_parts & rel_parts)


def notify_waitlist_for_released_slot(
    conn: sqlite3.Connection,
    released_appt_id: str,
    released_start_at: str,
    released_duration_min: int,
    released_service: str,
) -> list[dict[str, Any]]:
    """Find matching waiting entries whose desired slot just opened and mark them 'notified'."""
    rel_dt = normalize_start_at(released_start_at)
    rel_end = rel_dt + timedelta(minutes=int(released_duration_min))
    day_str = rel_dt.date().isoformat()
    remaining_intervals = _fetch_day_appointments(conn, day_str, exclude_id=released_appt_id)
    day_blackouts = _fetch_day_blackouts(conn, day_str)

    waiting_rows = conn.execute(
        "SELECT * FROM waitlist WHERE desired_date = ? AND status = 'waiting' ORDER BY created_at ASC",
        (day_str,),
    ).fetchall()
    if not waiting_rows:
        return []

    settings = load_settings(conn)
    open_t = _parse_hhmm(settings.get("open_time", "09:00"))
    close_t = _parse_hhmm(settings.get("close_time", "18:00"))
    day_open = datetime.combine(rel_dt.date(), open_t)
    day_close = datetime.combine(rel_dt.date(), close_t)

    matches: list[dict[str, Any]] = []
    now_iso = utc_now_iso()
    for row in waiting_rows:
        wl_dur = int(row["duration_min"])
        pref_time = str(row["preferred_time"] or "").strip()
        if pref_time:
            pref_dt = normalize_start_at(f"{day_str}T{pref_time}")
            pref_end = pref_dt + timedelta(minutes=wl_dur)
            overlaps_released = pref_dt < rel_end and rel_dt < pref_end
            if not overlaps_released:
                continue
            if pref_dt < day_open or pref_end > day_close:
                continue
            if _has_conflict(remaining_intervals, pref_dt, wl_dur) is not None:
                continue
            if _find_blackout_conflict(day_blackouts, pref_dt, wl_dur, row["service"]) is not None:
                continue
        else:
            # Flexible time request: require compatible service and enough room in the released window
            if not _services_compatible(row["service"], released_service):
                continue
            if wl_dur > int(released_duration_min):
                continue
            if _has_conflict(remaining_intervals, rel_dt, wl_dur) is not None:
                continue
            if _find_blackout_conflict(day_blackouts, rel_dt, wl_dur, row["service"]) is not None:
                continue

        conn.execute(
            "UPDATE waitlist SET status = 'notified', notified_by_appt_id = ?, updated_at = ? WHERE id = ?",
            (released_appt_id, now_iso, row["id"]),
        )
        updated = conn.execute("SELECT * FROM waitlist WHERE id = ?", (row["id"],)).fetchone()
        matches.append(_row_to_waitlist(updated))
    return matches


def promote_waitlist_entry(
    conn: sqlite3.Connection,
    waitlist_id: str,
    start_at: Optional[str] = None,
    idempotency_key: Optional[str] = None,
) -> dict[str, Any]:
    """Convert a waiting/notified waitlist entry into a real booked appointment."""
    cached = _get_idempotent_result(conn, "promote_waitlist_entry", idempotency_key)
    if cached is not None:
        return cached

    row = conn.execute("SELECT * FROM waitlist WHERE UPPER(id) = UPPER(?)", (waitlist_id.strip(),)).fetchone()
    if not row:
        raise APIError("WAITLIST_NOT_FOUND", f"未找到候补记录 {waitlist_id}", 404)
    if row["status"] == "cancelled":
        raise APIError("WAITLIST_CANCELLED", f"候补记录 {row['id']} 已取消，无法转预约", 409)
    if row["status"] == "booked":
        raise APIError("WAITLIST_ALREADY_BOOKED", f"候补记录 {row['id']} 已转为正式预约", 409)

    chosen_start = (start_at or "").strip()
    if not chosen_start:
        pref = str(row["preferred_time"] or "").strip()
        if pref:
            chosen_start = f"{row['desired_date']}T{pref}"
        else:
            avail = check_availability(conn, row["desired_date"], row["service"], duration_min=int(row["duration_min"]))
            first_open = next((s["start_at"] for s in avail["slots"] if s.get("available")), None)
            if not first_open:
                raise APIError("SLOT_CONFLICT", f"{row['desired_date']} 暂无可容纳候补的空档", 409)
            chosen_start = first_open

    appt = book_appointment(
        conn,
        customer_name=row["customer_name"],
        phone=row["phone"],
        service=row["service"],
        start_at=chosen_start,
        duration_min=int(row["duration_min"]),
        notes=f"由候补 {row['id']} 转正" + (f" · {row['notes']}" if row["notes"] else ""),
        idempotency_key=f"{idempotency_key}:book" if idempotency_key else None,
    )
    now_iso = utc_now_iso()
    conn.execute(
        "UPDATE waitlist SET status = 'booked', updated_at = ? WHERE id = ?",
        (now_iso, row["id"]),
    )
    updated_wl = conn.execute("SELECT * FROM waitlist WHERE id = ?", (row["id"],)).fetchone()
    result = {"waitlist": _row_to_waitlist(updated_wl), "appointment": appt}
    _save_idempotent_result(conn, "promote_waitlist_entry", idempotency_key, result)
    return result


def cancel_waitlist_entry(conn: sqlite3.Connection, waitlist_id: str) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM waitlist WHERE UPPER(id) = UPPER(?)", (waitlist_id.strip(),)).fetchone()
    if not row:
        raise APIError("WAITLIST_NOT_FOUND", f"未找到候补记录 {waitlist_id}", 404)
    now_iso = utc_now_iso()
    conn.execute("UPDATE waitlist SET status = 'cancelled', updated_at = ? WHERE id = ?", (now_iso, row["id"]))
    updated = conn.execute("SELECT * FROM waitlist WHERE id = ?", (row["id"],)).fetchone()
    return _row_to_waitlist(updated)


def reschedule_appointment(
    conn: sqlite3.Connection,
    new_start_at: str,
    appointment_id: Optional[str] = None,
    customer_name: Optional[str] = None,
    phone: Optional[str] = None,
    new_service: Optional[str] = None,
    date_hint: Optional[str] = None,
    service_hint: Optional[str] = None,
    disambiguate: bool = False,
    idempotency_key: Optional[str] = None,
) -> dict[str, Any]:
    """Reschedule an existing active appointment to a new non-conflicting start time."""
    cached = _get_idempotent_result(conn, "reschedule_appointment", idempotency_key)
    if cached is not None:
        return cached

    row = _find_target_appointment(
        conn,
        appointment_id=appointment_id,
        customer_name=customer_name,
        phone=phone,
        date_hint=date_hint,
        service_hint=service_hint,
        disambiguate=disambiguate,
    )
    if row["status"] == "cancelled":
        raise APIError("APPOINTMENT_CANCELLED", f"预约 {row['id']} 已取消，无法改期", 409)

    settings = load_settings(conn)
    new_dt = normalize_start_at(new_start_at)
    target_service = row["service"]
    duration_min = int(row["duration_min"])
    if new_service:
        target_service, duration_min = resolve_service(settings, new_service)
    end_dt = new_dt + timedelta(minutes=duration_min)

    now_dt = local_now()
    lead_min = max(0, int(settings.get("lead_time_min", 30)))
    if new_dt.date() < now_dt.date():
        raise APIError("OUTSIDE_LEAD_TIME", "不能改期到过去的日期", 400)
    if new_dt < now_dt + timedelta(minutes=lead_min):
        raise APIError("OUTSIDE_LEAD_TIME", f"改期时间需至少提前 {lead_min} 分钟", 400)

    work_days = [int(d) for d in settings.get("work_days", [1, 2, 3, 4, 5, 6, 7])]
    if new_dt.isoweekday() not in work_days:
        raise APIError("OUTSIDE_BUSINESS_HOURS", f"{new_dt.date().isoformat()} 非营业日", 400)

    open_t = _parse_hhmm(settings.get("open_time", "09:00"))
    close_t = _parse_hhmm(settings.get("close_time", "18:00"))
    if new_dt < datetime.combine(new_dt.date(), open_t) or end_dt > datetime.combine(new_dt.date(), close_t):
        raise APIError(
            "OUTSIDE_BUSINESS_HOURS",
            f"改期时间超出营业时间（{settings.get('open_time')} - {settings.get('close_time')}）",
            400,
        )

    day_str = new_dt.date().isoformat()
    blk = _find_blackout_conflict(_fetch_day_blackouts(conn, day_str), new_dt, duration_min, target_service)
    if blk:
        raise APIError(
            "SLOT_BLACKED_OUT",
            f"改期目标时段 {new_dt.strftime('%Y-%m-%dT%H:%M')} 暂停接单（原因：{blk['reason']}）",
            409,
        )

    intervals = _fetch_day_appointments(conn, day_str, exclude_id=row["id"])
    conflict_id = _has_conflict(intervals, new_dt, duration_min)
    if conflict_id:
        raise APIError(
            "SLOT_CONFLICT",
            f"改期目标时段 {new_dt.strftime('%Y-%m-%dT%H:%M')} 已被预约（冲突单号 {conflict_id}）",
            409,
        )

    old_start_at = row["start_at"]
    old_duration = int(row["duration_min"])
    old_service = row["service"]

    now_iso = utc_now_iso()
    normalized = new_dt.strftime("%Y-%m-%dT%H:%M")
    time_changed = old_start_at != normalized
    if time_changed:
        conn.execute(
            """
            UPDATE appointments
            SET start_at = ?, service = ?, duration_min = ?, status = 'rescheduled',
                confirmation_status = 'unconfirmed', reminded_at = '', confirmed_at = '', updated_at = ?
            WHERE id = ?
            """,
            (normalized, target_service, duration_min, now_iso, row["id"]),
        )
    else:
        conn.execute(
            """
            UPDATE appointments
            SET start_at = ?, service = ?, duration_min = ?, status = 'rescheduled', updated_at = ?
            WHERE id = ?
            """,
            (normalized, target_service, duration_min, now_iso, row["id"]),
        )
    updated = conn.execute("SELECT * FROM appointments WHERE id = ?", (row["id"],)).fetchone()
    result = _row_to_appointment(updated)
    if time_changed:
        matches = notify_waitlist_for_released_slot(conn, row["id"], old_start_at, old_duration, old_service)
        if matches:
            result["waitlist_matches"] = matches
    _save_idempotent_result(conn, "reschedule_appointment", idempotency_key, result)
    return result


def cancel_appointment(
    conn: sqlite3.Connection,
    appointment_id: Optional[str] = None,
    customer_name: Optional[str] = None,
    phone: Optional[str] = None,
    date_hint: Optional[str] = None,
    service_hint: Optional[str] = None,
    disambiguate: bool = False,
    idempotency_key: Optional[str] = None,
) -> dict[str, Any]:
    """Cancel an appointment, freeing its slot and notifying compatible waitlist entries."""
    cached = _get_idempotent_result(conn, "cancel_appointment", idempotency_key)
    if cached is not None:
        return cached

    row = _find_target_appointment(
        conn,
        appointment_id=appointment_id,
        customer_name=customer_name,
        phone=phone,
        date_hint=date_hint,
        service_hint=service_hint,
        disambiguate=disambiguate,
    )
    now_iso = utc_now_iso()
    conn.execute(
        """
        UPDATE appointments
        SET status = 'cancelled', confirmation_status = 'unconfirmed', confirmed_at = '', updated_at = ?
        WHERE id = ?
        """,
        (now_iso, row["id"]),
    )
    updated = conn.execute("SELECT * FROM appointments WHERE id = ?", (row["id"],)).fetchone()
    result = _row_to_appointment(updated)
    matches = notify_waitlist_for_released_slot(
        conn,
        released_appt_id=row["id"],
        released_start_at=row["start_at"],
        released_duration_min=int(row["duration_min"]),
        released_service=row["service"],
    )
    if matches:
        result["waitlist_matches"] = matches
    _save_idempotent_result(conn, "cancel_appointment", idempotency_key, result)
    return result


VALID_CONFIRMATION_STATUSES = ("unconfirmed", "reminded", "confirmed", "reschedule_requested")


def confirm_appointment(
    conn: sqlite3.Connection,
    appointment_id: Optional[str] = None,
    customer_name: Optional[str] = None,
    phone: Optional[str] = None,
    date_hint: Optional[str] = None,
    service_hint: Optional[str] = None,
    disambiguate: bool = False,
    idempotency_key: Optional[str] = None,
) -> dict[str, Any]:
    """Confirm attendance for an existing active appointment (idempotent, disambiguates multiples)."""
    cached = _get_idempotent_result(conn, "confirm_appointment", idempotency_key)
    if cached is not None:
        return cached

    row = _find_target_appointment(
        conn,
        appointment_id=appointment_id,
        customer_name=customer_name,
        phone=phone,
        date_hint=date_hint,
        service_hint=service_hint,
        disambiguate=disambiguate,
    )
    if row["status"] == "cancelled":
        raise APIError("APPOINTMENT_CANCELLED", f"预约 {row['id']} 已取消，无法确认到店", 409)
    if row["status"] == "done":
        raise APIError("APPOINTMENT_DONE", f"预约 {row['id']} 已完成，无需重复确认", 409)

    now_iso = utc_now_iso()
    existing_confirmed_at = str(row["confirmed_at"] or "").strip() if "confirmed_at" in row.keys() else ""
    conn.execute(
        """
        UPDATE appointments
        SET confirmation_status = 'confirmed',
            confirmed_at = ?,
            updated_at = ?
        WHERE id = ?
        """,
        (existing_confirmed_at or now_iso, now_iso, row["id"]),
    )
    updated = conn.execute("SELECT * FROM appointments WHERE id = ?", (row["id"],)).fetchone()
    result = _row_to_appointment(updated)
    _save_idempotent_result(conn, "confirm_appointment", idempotency_key, result)
    return result


def mark_appointment_reminded(conn: sqlite3.Connection, appointment_id: str) -> Optional[dict[str, Any]]:
    """Record that an outbound reminder was triggered without downgrading already-confirmed bookings."""
    row = conn.execute("SELECT * FROM appointments WHERE UPPER(id) = UPPER(?)", (appointment_id.strip(),)).fetchone()
    if not row or row["status"] not in ("booked", "rescheduled"):
        return None
    now_iso = utc_now_iso()
    current = row["confirmation_status"] if "confirmation_status" in row.keys() else "unconfirmed"
    next_status = current if current == "confirmed" else "reminded"
    conn.execute(
        """
        UPDATE appointments
        SET confirmation_status = ?, reminded_at = ?, updated_at = ?
        WHERE id = ?
        """,
        (next_status, now_iso, now_iso, row["id"]),
    )
    updated = conn.execute("SELECT * FROM appointments WHERE id = ?", (row["id"],)).fetchone()
    return _row_to_appointment(updated)


def mark_appointment_reschedule_requested(conn: sqlite3.Connection, appointment_id: str) -> Optional[dict[str, Any]]:
    """Flag an active appointment when a caller signals reschedule intent during a reminder call."""
    row = conn.execute("SELECT * FROM appointments WHERE UPPER(id) = UPPER(?)", (appointment_id.strip(),)).fetchone()
    if not row or row["status"] not in ("booked", "rescheduled"):
        return None
    now_iso = utc_now_iso()
    conn.execute(
        """
        UPDATE appointments
        SET confirmation_status = 'reschedule_requested', confirmed_at = '', updated_at = ?
        WHERE id = ?
        """,
        (now_iso, row["id"]),
    )
    updated = conn.execute("SELECT * FROM appointments WHERE id = ?", (row["id"],)).fetchone()
    return _row_to_appointment(updated)


def get_confirmation_summary(conn: sqlite3.Connection, target_date: str) -> dict[str, Any]:
    """Return confirmation funnel counts for active appointments on a given date."""
    d = normalize_date_str(target_date).isoformat()
    day_blackouts = _fetch_day_blackouts(conn, d)
    rows = conn.execute(
        """
        SELECT * FROM appointments
        WHERE start_at LIKE ? AND status IN ('booked', 'rescheduled')
        ORDER BY start_at ASC
        """,
        (f"{d}%",),
    ).fetchall()

    counts = {
        "date": d,
        "total_active": len(rows),
        "unconfirmed": 0,
        "reminded": 0,
        "confirmed": 0,
        "reschedule_requested": 0,
        "blackout_impacted": 0,
        "missing_phone": 0,
    }
    for r in rows:
        cs = r["confirmation_status"] if "confirmation_status" in r.keys() else "unconfirmed"
        if cs in ("unconfirmed", "reminded", "confirmed", "reschedule_requested"):
            counts[cs] += 1
        else:
            counts["unconfirmed"] += 1
        if not str(r["phone"] or "").strip():
            counts["missing_phone"] += 1
        st = normalize_start_at(r["start_at"])
        if _find_blackout_conflict(day_blackouts, st, int(r["duration_min"]), r["service"]):
            counts["blackout_impacted"] += 1
    return counts


def list_unconfirmed_for_reminder(
    conn: sqlite3.Connection,
    target_date: str,
    include_reminded: bool = False,
) -> dict[str, Any]:
    """Plan outbound reminders for active appointments on a date, separating skipped cases cleanly."""
    d = normalize_date_str(target_date).isoformat()
    day_blackouts = _fetch_day_blackouts(conn, d)
    rows = conn.execute(
        """
        SELECT * FROM appointments
        WHERE start_at LIKE ? AND status IN ('booked', 'rescheduled')
        ORDER BY start_at ASC
        """,
        (f"{d}%",),
    ).fetchall()

    eligible: list[dict[str, Any]] = []
    skipped_confirmed = 0
    skipped_already_reminded = 0
    skipped_no_phone = 0
    skipped_blackout = 0
    blackout_items: list[dict[str, Any]] = []

    for r in rows:
        cs = r["confirmation_status"] if "confirmation_status" in r.keys() else "unconfirmed"
        if cs == "confirmed":
            skipped_confirmed += 1
            continue
        if cs == "reminded" and not include_reminded:
            skipped_already_reminded += 1
            continue
        st = normalize_start_at(r["start_at"])
        blk = _find_blackout_conflict(day_blackouts, st, int(r["duration_min"]), r["service"])
        if blk:
            skipped_blackout += 1
            blackout_items.append(
                {
                    "id": r["id"],
                    "customer_name": r["customer_name"],
                    "phone_masked": mask_phone(r["phone"]),
                    "start_at": r["start_at"],
                    "reason": blk["reason"],
                }
            )
            continue
        phone = str(r["phone"] or "").strip()
        if not phone:
            skipped_no_phone += 1
            continue
        eligible.append(
            {
                "id": r["id"],
                "customer_name": r["customer_name"],
                "phone": phone,
                "phone_masked": mask_phone(phone),
                "service": r["service"],
                "start_at": r["start_at"],
                "duration_min": int(r["duration_min"]),
            }
        )

    return {
        "date": d,
        "eligible": eligible,
        "skipped_confirmed": skipped_confirmed,
        "skipped_already_reminded": skipped_already_reminded,
        "skipped_no_phone": skipped_no_phone,
        "skipped_blackout": skipped_blackout,
        "blackout_items": blackout_items,
    }


def lookup_ticket(
    conn: sqlite3.Connection,
    ticket_id: Optional[str] = None,
    customer_name: Optional[str] = None,
    phone: Optional[str] = None,
    idempotency_key: Optional[str] = None,
) -> dict[str, Any]:
    """Look up a support/service ticket by ticket ID, phone, or customer name."""
    cached = _get_idempotent_result(conn, "lookup_ticket", idempotency_key)
    if cached is not None:
        return cached

    row = None
    if ticket_id and ticket_id.strip():
        row = conn.execute(
            "SELECT * FROM tickets WHERE UPPER(id) = UPPER(?)",
            (ticket_id.strip(),),
        ).fetchone()
    elif phone and normalize_phone_digits(phone):
        masked = mask_phone(phone)
        row = conn.execute(
            "SELECT * FROM tickets WHERE phone_masked = ? ORDER BY created_at DESC LIMIT 1",
            (masked,),
        ).fetchone()
    elif customer_name and customer_name.strip():
        row = conn.execute(
            "SELECT * FROM tickets WHERE LOWER(customer_name) = LOWER(?) ORDER BY created_at DESC LIMIT 1",
            (customer_name.strip(),),
        ).fetchone()

    if not row:
        raise APIError("TICKET_NOT_FOUND", f"未找到工单 {ticket_id or ''}".strip(), 404)

    result = {
        "id": row["id"],
        "customer_name": row["customer_name"],
        "phone_masked": row["phone_masked"],
        "issue": row["issue"],
        "status": row["status"],
        "eta": row["eta"],
        "note": row["note"],
        "call_id": row["call_id"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }
    _save_idempotent_result(conn, "lookup_ticket", idempotency_key, result)
    return result


def escalate_to_human(
    conn: sqlite3.Connection,
    call_id: Optional[str] = None,
    caller_name: Optional[str] = None,
    phone: Optional[str] = None,
    reason: str = "来电者请求人工协助",
    idempotency_key: Optional[str] = None,
) -> dict[str, Any]:
    """Create an escalated human follow-up ticket and record the reason."""
    cached = _get_idempotent_result(conn, "escalate_to_human", idempotency_key)
    if cached is not None:
        return cached

    ticket_id = generate_id("TK")
    now_iso = utc_now_iso()
    clean_reason = (reason or "来电者请求人工协助").strip()
    masked = mask_phone(phone)
    conn.execute(
        """
        INSERT INTO tickets (
            id, customer_name, phone_masked, issue, status, eta, note, call_id, created_at, updated_at
        ) VALUES (?, ?, ?, ?, 'escalated', '15分钟内', ?, ?, ?, ?)
        """,
        (
            ticket_id,
            (caller_name or "匿名来电").strip(),
            masked,
            "语音通话转人工",
            clean_reason,
            (call_id or "").strip(),
            now_iso,
            now_iso,
        ),
    )
    if call_id:
        conn.execute(
            "UPDATE calls SET outcome = 'escalated' WHERE id = ?",
            (call_id,),
        )
    result = {
        "ticket_id": ticket_id,
        "status": "escalated",
        "eta": "15分钟内",
        "reason": clean_reason,
        "note": clean_reason,
    }
    _save_idempotent_result(conn, "escalate_to_human", idempotency_key, result)
    return result
