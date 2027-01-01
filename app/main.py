"""FastAPI application entrypoint and REST/WebSocket API routes for CallDesk."""

from __future__ import annotations

import asyncio
import json
import re
import time
from pathlib import Path
from typing import Any, Optional

from fastapi import FastAPI, HTTPException, Query, Request, WebSocket
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from app.brain import DialogueBrain
from app.config import STATIC_DIR, AppConfig, configure_logging, load_config, mask_phone
from app.db import db_session, generate_id, init_db, load_settings, local_now, save_settings, utc_now_iso
from app.models import (
    APIError,
    AppointmentCreateRequest,
    AppointmentPatchRequest,
    AppointmentRemindBatchRequest,
    BlackoutCreateRequest,
    InterveneRequest,
    OutboundCallRequest,
    SettingsUpdateRequest,
    SimulateCallRequest,
    WaitlistCreateRequest,
    WaitlistPromoteRequest,
    error_payload,
)
from app.tools import (
    _fetch_day_appointments,
    _fetch_day_blackouts,
    _find_blackout_conflict,
    _find_impacted_appointment_rows,
    _has_conflict,
    _parse_hhmm,
    _row_to_appointment,
    VALID_CONFIRMATION_STATUSES,
    add_to_waitlist,
    book_appointment,
    cancel_appointment,
    cancel_waitlist_entry,
    check_availability,
    confirm_appointment,
    create_blackout,
    delete_blackout,
    get_caller_context,
    get_confirmation_summary,
    list_blackouts,
    list_unconfirmed_for_reminder,
    list_waitlist,
    lookup_ticket,
    normalize_start_at,
    notify_waitlist_for_released_slot,
    promote_waitlist_entry,
    resolve_service,
)
from app.twilio_relay import (
    RelaySessionManager,
    dispatch_outbound_call,
    ensure_call_record,
    handle_relay_websocket,
    handle_twilio_voice_webhook,
    record_brain_turn,
    sanitize_phone_fields,
)

logger = configure_logging()

_RESOURCE_ID_PATTERNS: dict[str, re.Pattern[str]] = {
    "call": re.compile(r"^(CALL-[A-Z0-9_-]+|CA[0-9a-fA-F]{6,})$"),
    "appointment": re.compile(r"^APT-[A-Z0-9_-]+$", re.IGNORECASE),
    "ticket": re.compile(r"^TK-[A-Z0-9_-]+$", re.IGNORECASE),
    "waitlist": re.compile(r"^WL-[A-Z0-9_-]+$", re.IGNORECASE),
    "blackout": re.compile(r"^BLK-[A-Z0-9_-]+$", re.IGNORECASE),
}


def _is_valid_resource_id(kind: str, value: str) -> bool:
    """Check whether a path ID matches CallDesk's resource ID format."""
    cleaned = (value or "").strip()
    pattern = _RESOURCE_ID_PATTERNS.get(kind)
    return bool(cleaned and pattern and pattern.fullmatch(cleaned))


def create_app(config: Optional[AppConfig] = None) -> FastAPI:
    """Create and configure the CallDesk FastAPI application."""
    cfg = config or load_config()
    init_db(cfg.db_path, seed=True)
    brain = DialogueBrain(cfg)
    hub = RelaySessionManager()

    application = FastAPI(
        title="CallDesk — Voice AI Agent & Dispatch Console",
        version="1.0.0",
    )
    application.state.config = cfg
    application.state.brain = brain
    application.state.relay_hub = hub

    STATIC_DIR.mkdir(parents=True, exist_ok=True)
    application.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @application.exception_handler(APIError)
    async def api_error_handler(_: Request, exc: APIError) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content=error_payload(exc.code, exc.message))

    @application.exception_handler(HTTPException)
    async def http_error_handler(_: Request, exc: HTTPException) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content=error_payload(f"HTTP_{exc.status_code}", str(exc.detail)),
        )

    @application.exception_handler(RequestValidationError)
    async def validation_error_handler(_: Request, exc: RequestValidationError) -> JSONResponse:
        messages = "; ".join(
            f"{'.'.join(str(loc) for loc in err['loc'])}: {err['msg']}" for err in exc.errors()
        )
        return JSONResponse(
            status_code=422,
            content=error_payload("VALIDATION_ERROR", messages or "请求参数校验失败"),
        )

    @application.get("/", include_in_schema=False)
    async def serve_index() -> Response:
        index_path = Path(STATIC_DIR) / "index.html"
        if not index_path.exists():
            return JSONResponse(content={"message": "CallDesk API is running. Frontend pending."})
        return FileResponse(str(index_path))

    @application.get("/api/health")
    async def health() -> dict[str, str]:
        return {
            "status": "ok",
            "mode": cfg.mode,
            "brain": cfg.brain_mode,
        }

    @application.post("/twilio/voice")
    async def twilio_voice(request: Request) -> Response:
        return await handle_twilio_voice_webhook(request, cfg)

    @application.websocket("/ws/relay")
    async def ws_relay(websocket: WebSocket) -> None:
        await handle_relay_websocket(websocket, cfg, brain, hub=hub)

    @application.post("/api/calls/simulate")
    async def simulate_call(payload: SimulateCallRequest) -> dict[str, Any]:
        call_id = (payload.call_id or "").strip() or generate_id("CALL")
        masked = mask_phone(payload.caller_phone)
        t0 = time.monotonic()

        with db_session(cfg.db_path) as conn:
            ensure_call_record(
                conn,
                call_id=call_id,
                caller_name=payload.caller_name.strip() or "访客",
                phone_masked=masked,
                direction="inbound",
                mode=cfg.mode,
            )
            row = conn.execute("SELECT state_json FROM calls WHERE id = ?", (call_id,)).fetchone()
            state = json.loads(row["state_json"]) if row and row["state_json"] else {}
            turn_count = conn.execute(
                "SELECT COUNT(*) FROM call_turns WHERE call_id = ? AND speaker = 'caller'",
                (call_id,),
            ).fetchone()[0]

            res = brain.process_turn(
                conn,
                call_id=call_id,
                utterance=payload.utterance.strip(),
                state=state,
                caller_name=payload.caller_name,
                caller_phone=payload.caller_phone,
                turn_index=turn_count + 1,
            )
            elapsed_ms = int((time.monotonic() - t0) * 1000)
            record_brain_turn(conn, call_id, payload.utterance.strip(), res, elapsed_ms)

        clean_tools = sanitize_phone_fields(res["tool_calls"])
        clean_state = sanitize_phone_fields(res["state"])
        clean_ctx = sanitize_phone_fields(res.get("caller_context", {}))
        hub.publish_event(
            {
                "type": "turn",
                "call_id": call_id,
                "caller_name": payload.caller_name.strip() or "访客",
                "phone_masked": masked,
                "utterance": payload.utterance.strip(),
                "reply": res["reply"],
                "intent": res["intent"],
                "tool_calls": clean_tools,
                "state": clean_state,
                "caller_context": clean_ctx,
                "should_end": res["should_end"],
                "taken_over": bool(res.get("taken_over")),
                "ts": utc_now_iso(),
            }
        )
        return {
            "call_id": call_id,
            "reply": res["reply"],
            "intent": res["intent"],
            "tool_calls": clean_tools,
            "state": clean_state,
            "caller_context": clean_ctx,
            "should_end": res["should_end"],
            "taken_over": bool(res.get("taken_over")),
            "mode": cfg.mode,
        }

    @application.get("/api/calls/active")
    async def list_active_calls() -> dict[str, Any]:
        items = hub.list_active()
        return {"items": items, "total": len(items)}

    @application.get("/api/calls/events")
    async def stream_call_events(request: Request) -> StreamingResponse:
        async def event_stream():
            q = hub.subscribe()
            try:
                hello = {"type": "hello", "active_calls": hub.list_active(), "ts": utc_now_iso()}
                yield f"data: {json.dumps(hello, ensure_ascii=False)}\n\n"
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        evt = await asyncio.wait_for(q.get(), timeout=15.0)
                        yield f"data: {json.dumps(evt, ensure_ascii=False)}\n\n"
                    except asyncio.TimeoutError:
                        yield ": keep-alive\n\n"
            finally:
                hub.unsubscribe(q)

        return StreamingResponse(
            event_stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @application.post("/api/calls/outbound")
    async def outbound_call(payload: OutboundCallRequest) -> dict[str, Any]:
        return await dispatch_outbound_call(
            cfg,
            to_number=payload.to,
            purpose=payload.purpose,
            appointment_id=payload.appointment_id,
            custom_message=payload.message,
        )

    @application.post("/api/calls/{call_id}/intervene")
    async def intervene_call(call_id: str, payload: InterveneRequest) -> dict[str, Any]:
        spoken = payload.message.strip()
        with db_session(cfg.db_path) as conn:
            row = conn.execute("SELECT * FROM calls WHERE id = ?", (call_id,)).fetchone()
            if not row:
                if not _is_valid_resource_id("call", call_id):
                    raise APIError("INVALID_CALL_ID", f"通话 ID 格式无效: {call_id}", 400)
                raise APIError("CALL_NOT_FOUND", f"未找到通话记录 {call_id}", 404)
            now_iso = utc_now_iso()
            text = f"[{payload.agent_name} 人工接管] {spoken}"
            conn.execute(
                """
                INSERT INTO call_turns (call_id, speaker, text, intent, tool_calls_json, ts)
                VALUES (?, 'agent', ?, 'manual_takeover', '[]', ?)
                """,
                (call_id, text, now_iso),
            )
            state = json.loads(row["state_json"] or "{}")
            state["taken_over"] = bool(payload.hold_ai)
            new_outcome = payload.outcome or "escalated"
            conn.execute(
                "UPDATE calls SET outcome = ?, state_json = ?, ended_at = ? WHERE id = ?",
                (new_outcome, json.dumps(state, ensure_ascii=False), now_iso, call_id),
            )

        hub.set_taken_over(call_id, bool(payload.hold_ai))
        delivered_live = await hub.send_live_text(call_id, spoken)
        hub.publish_event(
            {
                "type": "intervene",
                "call_id": call_id,
                "message": text,
                "spoken": spoken,
                "delivered_live": delivered_live,
                "taken_over": bool(payload.hold_ai),
                "outcome": new_outcome,
                "ts": utc_now_iso(),
            }
        )
        return {
            "call_id": call_id,
            "status": "intervened",
            "outcome": new_outcome,
            "message": text,
            "delivered_live": delivered_live,
            "taken_over": bool(payload.hold_ai),
        }

    @application.post("/api/calls/{call_id}/resume")
    async def resume_call_ai(call_id: str) -> dict[str, Any]:
        with db_session(cfg.db_path) as conn:
            row = conn.execute("SELECT * FROM calls WHERE id = ?", (call_id,)).fetchone()
            if not row:
                if not _is_valid_resource_id("call", call_id):
                    raise APIError("INVALID_CALL_ID", f"通话 ID 格式无效: {call_id}", 400)
                raise APIError("CALL_NOT_FOUND", f"未找到通话记录 {call_id}", 404)
            now_iso = utc_now_iso()
            state = json.loads(row["state_json"] or "{}")
            state["taken_over"] = False
            conn.execute(
                "UPDATE calls SET state_json = ?, ended_at = NULL, outcome = CASE WHEN outcome = 'escalated' THEN 'in_progress' ELSE outcome END WHERE id = ?",
                (json.dumps(state, ensure_ascii=False), call_id),
            )
            conn.execute(
                """
                INSERT INTO call_turns (call_id, speaker, text, intent, tool_calls_json, ts)
                VALUES (?, 'system', '[恢复 AI 自动托管]', 'resume_ai', '[]', ?)
                """,
                (call_id, now_iso),
            )
        hub.set_taken_over(call_id, False)
        hub.publish_event({"type": "resumed", "call_id": call_id, "taken_over": False, "ts": utc_now_iso()})
        return {"call_id": call_id, "status": "resumed", "taken_over": False}

    @application.get("/api/calls")
    async def list_calls(
        date: Optional[str] = Query(default=None),
        outcome: Optional[str] = Query(default=None),
        page: int = Query(default=1, ge=1),
        page_size: int = Query(default=20, ge=1, le=100),
    ) -> dict[str, Any]:
        where: list[str] = []
        params: list[Any] = []
        if date and date.strip():
            where.append("started_at LIKE ?")
            params.append(f"{date.strip()}%")
        if outcome and outcome.strip():
            where.append("outcome = ?")
            params.append(outcome.strip())
        clause = f"WHERE {' AND '.join(where)}" if where else ""

        with db_session(cfg.db_path) as conn:
            total = conn.execute(f"SELECT COUNT(*) FROM calls {clause}", params).fetchone()[0]
            offset = (page - 1) * page_size
            rows = conn.execute(
                f"SELECT * FROM calls {clause} ORDER BY started_at DESC LIMIT ? OFFSET ?",
                [*params, page_size, offset],
            ).fetchall()

            items = []
            for r in rows:
                items.append(
                    {
                        "id": r["id"],
                        "twilio_sid": r["twilio_sid"],
                        "caller_name": r["caller_name"],
                        "phone_masked": r["phone_masked"],
                        "direction": r["direction"],
                        "mode": r["mode"],
                        "outcome": r["outcome"],
                        "intent_sequence": json.loads(r["intent_sequence"] or "[]"),
                        "tool_calls": sanitize_phone_fields(json.loads(r["tool_calls_json"] or "[]")),
                        "started_at": r["started_at"],
                        "ended_at": r["ended_at"],
                        "duration_ms": int(r["duration_ms"] or 0),
                    }
                )
        return {"items": items, "total": total, "page": page, "page_size": page_size}

    @application.get("/api/calls/{call_id}")
    async def get_call_detail(call_id: str) -> dict[str, Any]:
        with db_session(cfg.db_path) as conn:
            row = conn.execute("SELECT * FROM calls WHERE id = ?", (call_id,)).fetchone()
            if not row:
                if not _is_valid_resource_id("call", call_id):
                    raise APIError("INVALID_CALL_ID", f"通话 ID 格式无效: {call_id}", 400)
                raise APIError("CALL_NOT_FOUND", f"未找到通话记录 {call_id}", 404)
            turn_rows = conn.execute(
                "SELECT speaker, text, intent, tool_calls_json, ts FROM call_turns WHERE call_id = ? ORDER BY id ASC",
                (call_id,),
            ).fetchall()
            raw_state = json.loads(row["state_json"] or "{}")
            raw_slots = raw_state.get("slots") if isinstance(raw_state.get("slots"), dict) else {}
            caller_ctx = get_caller_context(
                conn,
                customer_name=raw_slots.get("customer_name") or row["caller_name"],
                phone=raw_slots.get("phone"),
            )
            parsed_state = sanitize_phone_fields(raw_state)

        turns = [
            {
                "speaker": t["speaker"],
                "text": t["text"],
                "intent": t["intent"],
                "tool_calls": sanitize_phone_fields(json.loads(t["tool_calls_json"] or "[]")),
                "ts": t["ts"],
            }
            for t in turn_rows
        ]
        return {
            "id": row["id"],
            "twilio_sid": row["twilio_sid"],
            "caller_name": row["caller_name"],
            "phone_masked": row["phone_masked"],
            "direction": row["direction"],
            "mode": row["mode"],
            "outcome": row["outcome"],
            "intent_sequence": json.loads(row["intent_sequence"] or "[]"),
            "tool_calls": sanitize_phone_fields(json.loads(row["tool_calls_json"] or "[]")),
            "state": parsed_state,
            "caller_context": caller_ctx,
            "started_at": row["started_at"],
            "ended_at": row["ended_at"],
            "duration_ms": int(row["duration_ms"] or 0),
            "turns": turns,
        }

    @application.get("/api/availability")
    async def availability(
        date: str = Query(..., description="YYYY-MM-DD"),
        service: Optional[str] = Query(default=None),
        duration_min: Optional[int] = Query(default=None, ge=5, le=480),
    ) -> dict[str, Any]:
        with db_session(cfg.db_path) as conn:
            return check_availability(conn, date_str=date, service=service, duration_min=duration_min)

    @application.get("/api/appointments/confirmation-summary")
    async def appointment_confirmation_summary(date: str = Query(..., description="YYYY-MM-DD")) -> dict[str, Any]:
        with db_session(cfg.db_path) as conn:
            return get_confirmation_summary(conn, target_date=date)

    @application.post("/api/appointments/remind-unconfirmed")
    async def remind_unconfirmed_appointments(payload: AppointmentRemindBatchRequest) -> dict[str, Any]:
        with db_session(cfg.db_path) as conn:
            plan = list_unconfirmed_for_reminder(
                conn,
                target_date=payload.date,
                include_reminded=payload.include_reminded,
            )
        calls: list[dict[str, Any]] = []
        for target in plan["eligible"]:
            out = await dispatch_outbound_call(
                cfg,
                to_number=target["phone"],
                purpose="appointment_reminder",
                appointment_id=target["id"],
            )
            calls.append(
                {
                    "appointment_id": target["id"],
                    "customer_name": target["customer_name"],
                    "call_id": out["call_id"],
                    "status": out["status"],
                    "to_masked": out["to_masked"],
                    "confirmation_status": out.get("confirmation_status", "reminded"),
                }
            )
        if calls:
            hub.publish_event(
                {
                    "type": "appointment_reminded",
                    "date": plan["date"],
                    "count": len(calls),
                    "ts": utc_now_iso(),
                }
            )
        return {
            "date": plan["date"],
            "sent_count": len(calls),
            "skipped_confirmed": plan["skipped_confirmed"],
            "skipped_already_reminded": plan["skipped_already_reminded"],
            "skipped_no_phone": plan["skipped_no_phone"],
            "skipped_blackout": plan["skipped_blackout"],
            "blackout_items": plan["blackout_items"],
            "calls": calls,
        }

    @application.post("/api/appointments/{appointment_id}/confirm")
    async def confirm_single_appointment(appointment_id: str) -> dict[str, Any]:
        with db_session(cfg.db_path) as conn:
            try:
                confirmed = confirm_appointment(conn, appointment_id=appointment_id)
            except APIError as exc:
                if exc.code == "APPOINTMENT_NOT_FOUND" and not _is_valid_resource_id("appointment", appointment_id):
                    raise APIError("INVALID_APPOINTMENT_ID", f"预约单号格式无效: {appointment_id}", 400) from exc
                raise
        hub.publish_event(
            {
                "type": "appointment_confirmed",
                "appointment_id": confirmed["id"],
                "ts": utc_now_iso(),
            }
        )
        return confirmed

    @application.post("/api/appointments/{appointment_id}/remind")
    async def remind_single_appointment(appointment_id: str) -> dict[str, Any]:
        with db_session(cfg.db_path) as conn:
            row = conn.execute(
                "SELECT * FROM appointments WHERE UPPER(id) = UPPER(?)",
                (appointment_id.strip(),),
            ).fetchone()
            if not row:
                if not _is_valid_resource_id("appointment", appointment_id):
                    raise APIError("INVALID_APPOINTMENT_ID", f"预约单号格式无效: {appointment_id}", 400)
                raise APIError("APPOINTMENT_NOT_FOUND", f"未找到预约 {appointment_id}", 404)
            if row["status"] == "cancelled":
                raise APIError("APPOINTMENT_CANCELLED", f"预约 {row['id']} 已取消，无法发送提醒", 409)
            if row["status"] == "done":
                raise APIError("APPOINTMENT_DONE", f"预约 {row['id']} 已完成，无需发送提醒", 409)
            target_phone = str(row["phone"] or "").strip()
            if not target_phone:
                raise APIError("MISSING_PHONE", f"预约 {row['id']} 未留联系电话，无法发起提醒外呼", 400)
            st = normalize_start_at(row["start_at"])
            blk = _find_blackout_conflict(
                _fetch_day_blackouts(conn, st.date().isoformat()),
                st,
                int(row["duration_min"]),
                row["service"],
            )
            if blk:
                raise APIError(
                    "SLOT_BLACKED_OUT",
                    f"该预约与停接窗口「{blk['reason']}」重叠，请先通知客户改期而非发送常规到店提醒",
                    409,
                )
            appt_id_canon = row["id"]
        out = await dispatch_outbound_call(
            cfg,
            to_number=target_phone,
            purpose="appointment_reminder",
            appointment_id=appt_id_canon,
        )
        hub.publish_event(
            {
                "type": "appointment_reminded",
                "appointment_id": appt_id_canon,
                "count": 1,
                "ts": utc_now_iso(),
            }
        )
        return out

    @application.get("/api/appointments")
    async def list_appointments(
        date: Optional[str] = Query(default=None),
        status: Optional[str] = Query(default=None),
        confirmation_status: Optional[str] = Query(default=None),
    ) -> dict[str, Any]:
        where: list[str] = []
        params: list[Any] = []
        if date and date.strip():
            where.append("start_at LIKE ?")
            params.append(f"{date.strip()}%")
        if status and status.strip():
            where.append("status = ?")
            params.append(status.strip())
        if confirmation_status and confirmation_status.strip():
            where.append("confirmation_status = ?")
            params.append(confirmation_status.strip())
        clause = f"WHERE {' AND '.join(where)}" if where else ""

        with db_session(cfg.db_path) as conn:
            rows = conn.execute(
                f"SELECT * FROM appointments {clause} ORDER BY start_at ASC",
                params,
            ).fetchall()
            items = [_row_to_appointment(r) for r in rows]
        return {"items": items, "total": len(items)}

    @application.post("/api/appointments", status_code=201)
    async def create_appointment(payload: AppointmentCreateRequest) -> dict[str, Any]:
        with db_session(cfg.db_path) as conn:
            return book_appointment(
                conn,
                customer_name=payload.customer_name,
                phone=payload.phone,
                service=payload.service,
                start_at=payload.start_at,
                duration_min=payload.duration_min,
                notes=payload.notes,
                idempotency_key=payload.idempotency_key,
            )

    @application.patch("/api/appointments/{appointment_id}")
    async def update_appointment(appointment_id: str, payload: AppointmentPatchRequest) -> dict[str, Any]:
        valid_statuses = {"booked", "rescheduled", "cancelled", "done"}
        if payload.status is not None and payload.status not in valid_statuses:
            raise APIError("INVALID_STATUS", f"不支持的状态: {payload.status}", 400)
        if payload.confirmation_status is not None and payload.confirmation_status not in VALID_CONFIRMATION_STATUSES:
            raise APIError("INVALID_CONFIRMATION_STATUS", f"不支持的确认状态: {payload.confirmation_status}", 400)

        with db_session(cfg.db_path) as conn:
            row = conn.execute("SELECT * FROM appointments WHERE id = ?", (appointment_id,)).fetchone()
            if not row:
                if not _is_valid_resource_id("appointment", appointment_id):
                    raise APIError("INVALID_APPOINTMENT_ID", f"预约单号格式无效: {appointment_id}", 400)
                raise APIError("APPOINTMENT_NOT_FOUND", f"未找到预约 {appointment_id}", 404)

            settings = load_settings(conn)
            new_service = row["service"]
            new_duration = int(row["duration_min"])
            if payload.service is not None:
                new_service, resolved_dur = resolve_service(settings, payload.service)
                if payload.duration_min is None:
                    new_duration = resolved_dur
            if payload.duration_min is not None:
                new_duration = payload.duration_min

            new_start_str = row["start_at"]
            new_status = payload.status or row["status"]
            if payload.start_at is not None:
                new_dt = normalize_start_at(payload.start_at)
                new_start_str = new_dt.strftime("%Y-%m-%dT%H:%M")
                if payload.status is None and new_status == "booked":
                    new_status = "rescheduled"

            duration_changed = new_duration != int(row["duration_min"])
            if new_status != "cancelled" and (
                payload.start_at is not None or payload.duration_min is not None or duration_changed
            ):
                dt = normalize_start_at(new_start_str)
                from datetime import datetime, timedelta

                if payload.start_at is not None:
                    now_dt = local_now()
                    lead_min = max(0, int(settings.get("lead_time_min", 30)))
                    if dt.date() < now_dt.date():
                        raise APIError("OUTSIDE_LEAD_TIME", "不能改期到过去的日期", 400)
                    if dt < now_dt + timedelta(minutes=lead_min):
                        raise APIError("OUTSIDE_LEAD_TIME", f"预约需至少提前 {lead_min} 分钟", 400)

                work_days = [int(d) for d in settings.get("work_days", [1, 2, 3, 4, 5, 6, 7])]
                if dt.isoweekday() not in work_days:
                    raise APIError("OUTSIDE_BUSINESS_HOURS", f"{dt.date().isoformat()} 非营业日", 400)

                open_t = _parse_hhmm(settings.get("open_time", "09:00"))
                close_t = _parse_hhmm(settings.get("close_time", "18:00"))

                if dt < datetime.combine(dt.date(), open_t) or (dt + timedelta(minutes=new_duration)) > datetime.combine(
                    dt.date(), close_t
                ):
                    raise APIError("OUTSIDE_BUSINESS_HOURS", "预约时间超出营业时间", 400)
                day_iso = dt.date().isoformat()
                blk = _find_blackout_conflict(_fetch_day_blackouts(conn, day_iso), dt, new_duration, new_service)
                if blk:
                    raise APIError(
                        "SLOT_BLACKED_OUT",
                        f"时段 {new_start_str} 暂停接单（原因：{blk['reason']}）",
                        409,
                    )
                intervals = _fetch_day_appointments(conn, day_iso, exclude_id=appointment_id)
                conflict_id = _has_conflict(intervals, dt, new_duration)
                if conflict_id:
                    raise APIError("SLOT_CONFLICT", f"时段冲突，已被 {conflict_id} 占用", 409)

            now_iso = utc_now_iso()
            existing_conf = row["confirmation_status"] if "confirmation_status" in row.keys() else "unconfirmed"
            existing_reminded = row["reminded_at"] if "reminded_at" in row.keys() else ""
            existing_confirmed = row["confirmed_at"] if "confirmed_at" in row.keys() else ""

            time_moved = row["start_at"] != new_start_str
            if payload.confirmation_status is not None:
                new_conf_status = payload.confirmation_status
                new_reminded_at = existing_reminded or (now_iso if new_conf_status == "reminded" else "")
                new_confirmed_at = existing_confirmed or (now_iso if new_conf_status == "confirmed" else "")
                if new_conf_status != "confirmed":
                    new_confirmed_at = ""
            elif new_status == "cancelled":
                new_conf_status = "unconfirmed"
                new_reminded_at = existing_reminded
                new_confirmed_at = ""
            elif time_moved:
                new_conf_status = "unconfirmed"
                new_reminded_at = ""
                new_confirmed_at = ""
            else:
                new_conf_status = existing_conf
                new_reminded_at = existing_reminded
                new_confirmed_at = existing_confirmed

            conn.execute(
                """
                UPDATE appointments
                SET customer_name = ?, phone = ?, service = ?, start_at = ?,
                    duration_min = ?, status = ?, confirmation_status = ?,
                    reminded_at = ?, confirmed_at = ?, notes = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    payload.customer_name.strip() if payload.customer_name else row["customer_name"],
                    payload.phone.strip() if payload.phone is not None else row["phone"],
                    new_service,
                    new_start_str,
                    new_duration,
                    new_status,
                    new_conf_status,
                    new_reminded_at,
                    new_confirmed_at,
                    payload.notes.strip() if payload.notes is not None else row["notes"],
                    now_iso,
                    appointment_id,
                ),
            )
            updated = conn.execute("SELECT * FROM appointments WHERE id = ?", (appointment_id,)).fetchone()
            result = _row_to_appointment(updated)
            matches: list[dict[str, Any]] = []
            if row["status"] != "cancelled" and new_status == "cancelled":
                matches = notify_waitlist_for_released_slot(
                    conn,
                    released_appt_id=appointment_id,
                    released_start_at=row["start_at"],
                    released_duration_min=int(row["duration_min"]),
                    released_service=row["service"],
                )
            elif row["start_at"] != new_start_str and new_status != "cancelled":
                matches = notify_waitlist_for_released_slot(
                    conn,
                    released_appt_id=appointment_id,
                    released_start_at=row["start_at"],
                    released_duration_min=int(row["duration_min"]),
                    released_service=row["service"],
                )
            if matches:
                result["waitlist_matches"] = matches
        if matches:
            hub.publish_event(
                {
                    "type": "waitlist_notified",
                    "appointment_id": appointment_id,
                    "matches": matches,
                    "ts": utc_now_iso(),
                }
            )
        return result

    @application.delete("/api/appointments/{appointment_id}")
    async def delete_appointment(appointment_id: str) -> dict[str, Any]:
        with db_session(cfg.db_path) as conn:
            try:
                cancelled = cancel_appointment(conn, appointment_id=appointment_id)
            except APIError as exc:
                if exc.code == "APPOINTMENT_NOT_FOUND" and not _is_valid_resource_id("appointment", appointment_id):
                    raise APIError("INVALID_APPOINTMENT_ID", f"预约单号格式无效: {appointment_id}", 400) from exc
                raise
            cancelled["deleted"] = True
        matches = cancelled.get("waitlist_matches") or []
        if matches:
            hub.publish_event(
                {
                    "type": "waitlist_notified",
                    "appointment_id": appointment_id,
                    "matches": matches,
                    "ts": utc_now_iso(),
                }
            )
        return cancelled

    @application.get("/api/waitlist")
    async def get_waitlist(
        date: Optional[str] = Query(default=None),
        status: Optional[str] = Query(default=None),
    ) -> dict[str, Any]:
        with db_session(cfg.db_path) as conn:
            items = list_waitlist(conn, desired_date=date, status=status)
        return {"items": items, "total": len(items)}

    @application.post("/api/waitlist", status_code=201)
    async def create_waitlist(payload: WaitlistCreateRequest) -> dict[str, Any]:
        with db_session(cfg.db_path) as conn:
            entry = add_to_waitlist(
                conn,
                customer_name=payload.customer_name,
                phone=payload.phone,
                service=payload.service,
                desired_date=payload.desired_date,
                preferred_time=payload.preferred_time,
                duration_min=payload.duration_min,
                notes=payload.notes,
                idempotency_key=payload.idempotency_key,
            )
        hub.publish_event({"type": "waitlist_joined", "entry": entry, "ts": utc_now_iso()})
        return entry

    @application.post("/api/waitlist/{waitlist_id}/promote")
    async def promote_waitlist(waitlist_id: str, payload: Optional[WaitlistPromoteRequest] = None) -> dict[str, Any]:
        req = payload or WaitlistPromoteRequest()
        with db_session(cfg.db_path) as conn:
            try:
                res = promote_waitlist_entry(
                    conn,
                    waitlist_id=waitlist_id,
                    start_at=req.start_at,
                    idempotency_key=req.idempotency_key,
                )
            except APIError as exc:
                if exc.code == "WAITLIST_NOT_FOUND" and not _is_valid_resource_id("waitlist", waitlist_id):
                    raise APIError("INVALID_WAITLIST_ID", f"候补单号格式无效: {waitlist_id}", 400) from exc
                raise
        hub.publish_event(
            {
                "type": "waitlist_promoted",
                "waitlist": res["waitlist"],
                "appointment_id": res["appointment"]["id"],
                "ts": utc_now_iso(),
            }
        )
        return res

    @application.post("/api/waitlist/{waitlist_id}/notify")
    async def notify_waitlist_outbound(waitlist_id: str) -> dict[str, Any]:
        with db_session(cfg.db_path) as conn:
            row = conn.execute("SELECT * FROM waitlist WHERE UPPER(id) = UPPER(?)", (waitlist_id.strip(),)).fetchone()
            if not row:
                if not _is_valid_resource_id("waitlist", waitlist_id):
                    raise APIError("INVALID_WAITLIST_ID", f"候补单号格式无效: {waitlist_id}", 400)
                raise APIError("WAITLIST_NOT_FOUND", f"未找到候补记录 {waitlist_id}", 404)
            target_phone = str(row["phone"] or "").strip()
            if not target_phone:
                raise APIError("MISSING_PHONE", f"候补记录 {row['id']} 未留联系电话，无法发起外呼提醒", 400)
            time_part = f" {row['preferred_time']}" if row["preferred_time"] else ""
            msg = (
                f"您好 {row['customer_name']}，这里是 CallDesk 候补空位通知："
                f"您在 {row['desired_date']}{time_part} 候补的 {row['service']} 现已释放空档，请及时联系门店确认保留。"
            )
        return await dispatch_outbound_call(
            cfg,
            to_number=target_phone,
            purpose="waitlist_slot_open",
            custom_message=msg,
        )

    @application.delete("/api/waitlist/{waitlist_id}")
    async def delete_waitlist(waitlist_id: str) -> dict[str, Any]:
        with db_session(cfg.db_path) as conn:
            try:
                cancelled = cancel_waitlist_entry(conn, waitlist_id=waitlist_id)
            except APIError as exc:
                if exc.code == "WAITLIST_NOT_FOUND" and not _is_valid_resource_id("waitlist", waitlist_id):
                    raise APIError("INVALID_WAITLIST_ID", f"候补单号格式无效: {waitlist_id}", 400) from exc
                raise
            cancelled["deleted"] = True
            return cancelled

    @application.get("/api/blackouts")
    async def get_blackouts(
        date: Optional[str] = Query(default=None),
        from_date: Optional[str] = Query(default=None),
    ) -> dict[str, Any]:
        with db_session(cfg.db_path) as conn:
            items = list_blackouts(conn, block_date=date, from_date=from_date)
        return {"items": items, "total": len(items)}

    @application.post("/api/blackouts", status_code=201)
    async def post_blackout(payload: BlackoutCreateRequest) -> dict[str, Any]:
        with db_session(cfg.db_path) as conn:
            blk = create_blackout(
                conn,
                block_date=payload.block_date,
                start_time=payload.start_time,
                end_time=payload.end_time,
                reason=payload.reason,
                service_scope=payload.service_scope,
                idempotency_key=payload.idempotency_key,
            )
        hub.publish_event({"type": "blackout_created", "blackout": blk, "ts": utc_now_iso()})
        return blk

    @application.delete("/api/blackouts/{blackout_id}")
    async def remove_blackout(blackout_id: str) -> dict[str, Any]:
        with db_session(cfg.db_path) as conn:
            try:
                deleted = delete_blackout(conn, blackout_id=blackout_id)
            except APIError as exc:
                if exc.code == "BLACKOUT_NOT_FOUND" and not _is_valid_resource_id("blackout", blackout_id):
                    raise APIError("INVALID_BLACKOUT_ID", f"停接单号格式无效: {blackout_id}", 400) from exc
                raise
        hub.publish_event({"type": "blackout_deleted", "blackout_id": deleted["id"], "ts": utc_now_iso()})
        return deleted

    @application.post("/api/blackouts/{blackout_id}/notify-impacted")
    async def notify_blackout_impacted(blackout_id: str) -> dict[str, Any]:
        with db_session(cfg.db_path) as conn:
            row = conn.execute("SELECT * FROM blackouts WHERE UPPER(id) = UPPER(?)", (blackout_id.strip(),)).fetchone()
            if not row:
                if not _is_valid_resource_id("blackout", blackout_id):
                    raise APIError("INVALID_BLACKOUT_ID", f"停接单号格式无效: {blackout_id}", 400)
                raise APIError("BLACKOUT_NOT_FOUND", f"未找到停接时段 {blackout_id}", 404)
            impacted_rows = _find_impacted_appointment_rows(
                conn, row["block_date"], row["start_time"], row["end_time"], row["service_scope"]
            )
            targets = [
                {
                    "id": r["id"],
                    "customer_name": r["customer_name"],
                    "phone": str(r["phone"] or "").strip(),
                    "service": r["service"],
                    "start_at": r["start_at"],
                }
                for r in impacted_rows
            ]
            reason = row["reason"]
            blk_id = row["id"]

        calls: list[dict[str, Any]] = []
        skipped_no_phone = 0
        for t in targets:
            if not t["phone"]:
                skipped_no_phone += 1
                continue
            msg = (
                f"您好 {t['customer_name']}，这里是 CallDesk 门店停接改期通知："
                f"您预约在 {t['start_at']} 的 {t['service']}（单号 {t['id']}）因「{reason}」需调整时间，请回拨门店改期。"
            )
            out = await dispatch_outbound_call(
                cfg,
                to_number=t["phone"],
                purpose="blackout_reschedule_notice",
                appointment_id=t["id"],
                custom_message=msg,
            )
            calls.append(
                {
                    "appointment_id": t["id"],
                    "call_id": out["call_id"],
                    "status": out["status"],
                    "to_masked": out["to_masked"],
                }
            )
        return {
            "blackout_id": blk_id,
            "reason": reason,
            "impacted_count": len(targets),
            "notified_count": len(calls),
            "skipped_no_phone": skipped_no_phone,
            "calls": calls,
        }

    @application.get("/api/tickets")
    async def list_tickets() -> dict[str, Any]:
        with db_session(cfg.db_path) as conn:
            rows = conn.execute("SELECT * FROM tickets ORDER BY created_at DESC").fetchall()
            items = [
                {
                    "id": r["id"],
                    "customer_name": r["customer_name"],
                    "phone_masked": r["phone_masked"],
                    "issue": r["issue"],
                    "status": r["status"],
                    "eta": r["eta"],
                    "note": r["note"],
                    "call_id": r["call_id"],
                    "created_at": r["created_at"],
                    "updated_at": r["updated_at"],
                }
                for r in rows
            ]
        return {"items": items, "total": len(items)}

    @application.get("/api/tickets/{ticket_id}")
    async def get_ticket(ticket_id: str) -> dict[str, Any]:
        with db_session(cfg.db_path) as conn:
            try:
                return lookup_ticket(conn, ticket_id=ticket_id)
            except APIError as exc:
                if exc.code == "TICKET_NOT_FOUND" and not _is_valid_resource_id("ticket", ticket_id):
                    raise APIError("INVALID_TICKET_ID", f"工单号格式无效: {ticket_id}", 400) from exc
                raise

    @application.get("/api/settings")
    async def get_settings() -> dict[str, Any]:
        with db_session(cfg.db_path) as conn:
            return load_settings(conn)

    @application.put("/api/settings")
    async def update_settings(payload: SettingsUpdateRequest) -> dict[str, Any]:
        data = payload.model_dump(exclude_none=True)
        if "services" in data:
            data["services"] = [s if isinstance(s, dict) else s.model_dump() for s in data["services"]]
        with db_session(cfg.db_path) as conn:
            current = load_settings(conn)
            open_str = data.get("open_time", current.get("open_time", "09:00"))
            close_str = data.get("close_time", current.get("close_time", "18:00"))
            if _parse_hhmm(open_str) >= _parse_hhmm(close_str):
                raise APIError("INVALID_BUSINESS_HOURS", "营业开始时间必须早于结束时间", 400)
            return save_settings(conn, data)

    return application


app = create_app()
