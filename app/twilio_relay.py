"""Twilio ConversationRelay TwiML, WebSocket handler, and outbound call dispatch."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import os
import time
from typing import Any, Mapping, Optional
from xml.sax.saxutils import escape

import httpx
from fastapi import Request, WebSocket, WebSocketDisconnect
from fastapi.responses import Response

from app.brain import DialogueBrain
from app.config import AppConfig, mask_phone
from app.db import db_session, generate_id, load_settings, utc_now_iso
from app.models import APIError
from app.tools import mark_appointment_reminded, mark_appointment_reschedule_requested

logger = logging.getLogger("calldesk.twilio")

OUTCOME_BY_INTENT = {
    "book": "booked",
    "reschedule": "rescheduled",
    "cancel": "cancelled",
    "confirm": "confirmed",
    "waitlist": "waitlist_joined",
    "lookup_ticket": "ticket_lookup",
    "lookup_appointment": "appointment_lookup",
    "business_hours": "info",
    "escalate": "escalated",
}


class RelaySessionManager:
    """Tracks active ConversationRelay WebSocket sessions and SSE console subscribers."""

    def __init__(self) -> None:
        self._sessions: dict[str, dict[str, Any]] = {}
        self._subscribers: set[asyncio.Queue[dict[str, Any]]] = set()

    def register(
        self,
        call_id: str,
        websocket: WebSocket,
        caller_name: str = "语音来电",
        phone_masked: str = "****",
        mode: str = "local",
    ) -> None:
        self._sessions[call_id] = {
            "ws": websocket,
            "call_id": call_id,
            "caller_name": caller_name,
            "phone_masked": phone_masked,
            "mode": mode,
            "taken_over": False,
            "connected_at": utc_now_iso(),
        }

    def rename(self, old_call_id: str, new_call_id: str, caller_name: str, phone_masked: str) -> None:
        existing = self._sessions.pop(old_call_id, None)
        if existing:
            existing["call_id"] = new_call_id
            existing["caller_name"] = caller_name
            existing["phone_masked"] = phone_masked
            self._sessions[new_call_id] = existing

    def update_meta(self, call_id: str, caller_name: Optional[str] = None, phone_masked: Optional[str] = None) -> None:
        sess = self._sessions.get(call_id)
        if not sess:
            return
        if caller_name:
            sess["caller_name"] = caller_name
        if phone_masked:
            sess["phone_masked"] = phone_masked

    def unregister(self, call_id: str, websocket: WebSocket) -> None:
        sess = self._sessions.get(call_id)
        if sess and sess.get("ws") is websocket:
            self._sessions.pop(call_id, None)

    def set_taken_over(self, call_id: str, flag: bool) -> None:
        sess = self._sessions.get(call_id)
        if sess:
            sess["taken_over"] = flag

    def list_active(self) -> list[dict[str, Any]]:
        return [
            {
                "call_id": s["call_id"],
                "caller_name": s["caller_name"],
                "phone_masked": s["phone_masked"],
                "mode": s["mode"],
                "taken_over": bool(s["taken_over"]),
                "connected_at": s["connected_at"],
            }
            for s in self._sessions.values()
        ]

    async def send_live_text(self, call_id: str, text: str) -> bool:
        sess = self._sessions.get(call_id)
        if not sess:
            return False
        ws: WebSocket = sess["ws"]
        try:
            await ws.send_json({"type": "text", "token": text, "last": True})
            return True
        except Exception as exc:
            logger.warning("Failed live WS push call_id=%s err=%s", call_id, exc)
            return False

    def subscribe(self) -> asyncio.Queue[dict[str, Any]]:
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=100)
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[dict[str, Any]]) -> None:
        self._subscribers.discard(q)

    def publish_event(self, event: dict[str, Any]) -> None:
        for q in list(self._subscribers):
            if q.full():
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:
                pass


def ensure_call_record(
    conn: Any,
    call_id: str,
    caller_name: str,
    phone_masked: str,
    direction: str,
    mode: str,
    twilio_sid: str = "",
) -> dict[str, Any]:
    """Fetch existing call row or create a new one in SQLite."""
    row = conn.execute("SELECT * FROM calls WHERE id = ?", (call_id,)).fetchone()
    if row:
        return dict(row)
    now_iso = utc_now_iso()
    conn.execute(
        """
        INSERT INTO calls (
            id, twilio_sid, caller_name, phone_masked, direction, mode,
            outcome, intent_sequence, tool_calls_json, state_json, started_at, duration_ms
        ) VALUES (?, ?, ?, ?, ?, ?, 'in_progress', '[]', '[]', '{}', ?, 0)
        """,
        (call_id, twilio_sid, caller_name, phone_masked, direction, mode, now_iso),
    )
    row = conn.execute("SELECT * FROM calls WHERE id = ?", (call_id,)).fetchone()
    return dict(row)


def sanitize_phone_fields(obj: Any) -> Any:
    """Recursively mask any 'phone' fields in serialized tool calls or state payloads."""
    if isinstance(obj, list):
        return [sanitize_phone_fields(item) for item in obj]
    if isinstance(obj, dict):
        cleaned: dict[str, Any] = {}
        for k, v in obj.items():
            if k == "phone" and isinstance(v, str) and v:
                cleaned[k] = mask_phone(v)
            else:
                cleaned[k] = sanitize_phone_fields(v)
        return cleaned
    return obj


def record_brain_turn(
    conn: Any,
    call_id: str,
    utterance: str,
    turn_result: dict[str, Any],
    elapsed_ms: int,
) -> None:
    """Persist caller & agent turns and update call summary metadata."""
    row = conn.execute("SELECT * FROM calls WHERE id = ?", (call_id,)).fetchone()
    if not row:
        return
    now_iso = utc_now_iso()
    intent = turn_result["intent"]
    tool_calls = sanitize_phone_fields(turn_result["tool_calls"])
    state = turn_result["state"]

    conn.execute(
        """
        INSERT INTO call_turns (call_id, speaker, text, intent, tool_calls_json, ts)
        VALUES (?, 'caller', ?, ?, '[]', ?)
        """,
        (call_id, utterance, intent, now_iso),
    )
    if not turn_result.get("taken_over") and turn_result.get("reply"):
        conn.execute(
            """
            INSERT INTO call_turns (call_id, speaker, text, intent, tool_calls_json, ts)
            VALUES (?, 'agent', ?, ?, ?, ?)
            """,
            (call_id, turn_result["reply"], intent, json.dumps(tool_calls, ensure_ascii=False), now_iso),
        )

    intents = json.loads(row["intent_sequence"] or "[]")
    if intent and (not intents or intents[-1] != intent):
        intents.append(intent)

    all_tools = json.loads(row["tool_calls_json"] or "[]")
    all_tools.extend(tool_calls)

    new_outcome = row["outcome"]
    if not turn_result.get("taken_over"):
        if state.get("completed") and intent in OUTCOME_BY_INTENT:
            new_outcome = OUTCOME_BY_INTENT[intent]
        elif new_outcome == "in_progress" and intent == "fallback":
            new_outcome = "fallback"

    total_ms = int(row["duration_ms"] or 0) + max(1, elapsed_ms)
    persisted_state = json.loads(row["state_json"] or "{}")
    merged_state = dict(state)
    # Preserve authoritative takeover state written concurrently by /intervene or /resume
    if "taken_over" in persisted_state:
        merged_state["taken_over"] = bool(persisted_state["taken_over"])
    slots = merged_state.get("slots", {})
    caller_name = slots.get("customer_name") or row["caller_name"]
    phone_masked = mask_phone(slots.get("phone")) if slots.get("phone") else row["phone_masked"]

    conn.execute(
        """
        UPDATE calls
        SET caller_name = ?, phone_masked = ?, outcome = ?,
            intent_sequence = ?, tool_calls_json = ?, state_json = ?,
            duration_ms = ?, ended_at = ?
        WHERE id = ?
        """,
        (
            caller_name,
            phone_masked,
            new_outcome,
            json.dumps(intents, ensure_ascii=False),
            json.dumps(all_tools, ensure_ascii=False),
            json.dumps(merged_state, ensure_ascii=False),
            total_ms,
            now_iso,
            call_id,
        ),
    )


def build_ws_url(request: Request, config: AppConfig) -> str:
    """Resolve the ConversationRelay WebSocket URL pointing to wss://<host>/ws/relay."""
    if config.public_base_url:
        base = config.public_base_url
        if base.startswith("https://"):
            return "wss://" + base[len("https://") :] + "/ws/relay"
        if base.startswith("http://"):
            return "wss://" + base[len("http://") :] + "/ws/relay"
        if base.startswith("wss://") or base.startswith("ws://"):
            return base + "/ws/relay"
        return f"wss://{base}/ws/relay"

    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc or "localhost:8000"
    return f"wss://{host}/ws/relay"


def compute_twilio_signature(url: str, params: Mapping[str, Any], auth_token: str) -> str:
    """Compute Twilio X-Twilio-Signature (HMAC-SHA1 base64 of URL + sorted params)."""
    payload = url + "".join(f"{k}{params[k]}" for k in sorted(params.keys()))
    digest = hmac.new(auth_token.encode("utf-8"), payload.encode("utf-8"), hashlib.sha1).digest()
    return base64.b64encode(digest).decode("ascii")


def verify_twilio_signature(url: str, params: Mapping[str, Any], signature: str, auth_token: str) -> bool:
    """Constant-time verification of Twilio X-Twilio-Signature."""
    if not signature or not auth_token:
        return False
    expected = compute_twilio_signature(url, params, auth_token)
    return hmac.compare_digest(expected, signature.strip())


async def handle_twilio_voice_webhook(request: Request, config: AppConfig) -> Response:
    """Handle POST /twilio/voice form webhook and return ConversationRelay TwiML."""
    form = await request.form()
    sig_header = request.headers.get("x-twilio-signature", "")
    enforce_sig = os.environ.get("TWILIO_VALIDATE_SIGNATURE", "").strip().lower() in ("1", "true", "yes")
    if config.twilio_configured and (sig_header or enforce_sig):
        req_url = (
            f"{config.public_base_url}{request.url.path}"
            if config.public_base_url
            else str(request.url)
        )
        if not verify_twilio_signature(req_url, dict(form), sig_header, config.twilio_auth_token):
            raise APIError("INVALID_TWILIO_SIGNATURE", "Twilio 请求签名校验失败", 403)

    call_sid = str(form.get("CallSid") or generate_id("CA"))
    caller_from = str(form.get("From") or "")
    masked = mask_phone(caller_from)
    ws_url = build_ws_url(request, config)

    with db_session(config.db_path) as conn:
        settings = load_settings(conn)
        greeting = settings.get("templates", {}).get(
            "greeting",
            "您好，欢迎致电 CallDesk！请问有什么可以帮您？",
        ).format(business_name=settings.get("business_name", "CallDesk"))
        ensure_call_record(
            conn,
            call_id=f"CALL-{call_sid}",
            caller_name=f"来电 {masked}",
            phone_masked=masked,
            direction="inbound",
            mode=config.mode,
            twilio_sid=call_sid,
        )

    logger.info("TwiML voice webhook CallSid=%s From=%s -> %s", call_sid, masked, ws_url)
    twiml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        "<Response>\n"
        "  <Connect>\n"
        f'    <ConversationRelay url="{escape(ws_url)}" '
        f'welcomeGreeting="{escape(greeting)}" '
        'language="zh-CN" interruptible="true" />\n'
        "  </Connect>\n"
        "</Response>"
    )
    return Response(content=twiml, media_type="application/xml")


async def _emit_relay_responses(websocket: WebSocket, call_id: str, res: dict[str, Any]) -> None:
    """Emit ConversationRelay text, optional play/sendDigits, and optional end commands."""
    if res.get("taken_over"):
        return
    await websocket.send_json({"type": "text", "token": res["reply"], "last": True})
    if res.get("play_url"):
        await websocket.send_json(
            {
                "type": "play",
                "source": res["play_url"],
                "loop": 1,
                "interruptible": True,
            }
        )
    if res.get("send_digits"):
        await websocket.send_json({"type": "sendDigits", "digits": res["send_digits"]})
    if res.get("should_end"):
        await websocket.send_json(
            {
                "type": "end",
                "handoffData": json.dumps(
                    {"call_id": call_id, "intent": res["intent"], "tool_calls": res["tool_calls"]},
                    ensure_ascii=False,
                ),
            }
        )


def _publish_turn_event(
    hub: Optional[RelaySessionManager],
    call_id: str,
    utterance: str,
    res: dict[str, Any],
    caller_name: str,
    phone_masked: str,
) -> None:
    if not hub:
        return
    hub.publish_event(
        {
            "type": "turn",
            "call_id": call_id,
            "caller_name": caller_name,
            "phone_masked": phone_masked,
            "utterance": utterance,
            "reply": res.get("reply", ""),
            "intent": res.get("intent", ""),
            "tool_calls": sanitize_phone_fields(res.get("tool_calls", [])),
            "state": sanitize_phone_fields(res.get("state", {})),
            "caller_context": sanitize_phone_fields(res.get("caller_context", {})),
            "should_end": bool(res.get("should_end")),
            "taken_over": bool(res.get("taken_over")),
            "ts": utc_now_iso(),
        }
    )


async def handle_relay_websocket(
    websocket: WebSocket,
    config: AppConfig,
    brain: DialogueBrain,
    hub: Optional[RelaySessionManager] = None,
) -> None:
    """Handle Twilio ConversationRelay WebSocket lifecycle and JSON events."""
    await websocket.accept()
    call_id = generate_id("CALL")
    turn_index = 0
    caller_phone = ""
    prompt_buffer = ""

    with db_session(config.db_path) as conn:
        ensure_call_record(
            conn,
            call_id=call_id,
            caller_name="语音来电",
            phone_masked="****",
            direction="inbound",
            mode=config.mode,
        )
    if hub:
        hub.register(call_id, websocket, caller_name="语音来电", phone_masked="****", mode=config.mode)
        hub.publish_event({"type": "call_started", "call_id": call_id, "caller_name": "语音来电", "phone_masked": "****", "ts": utc_now_iso()})

    try:
        while True:
            raw = await websocket.receive_text()
            try:
                event = json.loads(raw)
            except json.JSONDecodeError:
                await websocket.send_json({"type": "text", "token": "请求格式无法解析，请重说一次。", "last": True})
                continue

            event_type = event.get("type")

            if event_type == "setup":
                call_sid = str(event.get("callSid") or "")
                caller_phone = str(event.get("from") or "")
                custom_params = event.get("customParameters") if isinstance(event.get("customParameters"), dict) else {}
                param_name = str(custom_params.get("callerName") or "").strip()
                param_purpose = str(custom_params.get("purpose") or "").strip()
                param_appt_id = str(custom_params.get("appointmentId") or "").strip().upper()
                masked = mask_phone(caller_phone)
                display_name = param_name or f"来电 {masked}"
                old_call_id = call_id
                with db_session(config.db_path) as conn:
                    if call_sid:
                        candidate_id = f"CALL-{call_sid}"
                        existing = conn.execute("SELECT id FROM calls WHERE id = ?", (candidate_id,)).fetchone()
                        if existing:
                            call_id = candidate_id
                            if param_name:
                                conn.execute("UPDATE calls SET caller_name = ? WHERE id = ?", (param_name, call_id))
                        else:
                            conn.execute(
                                "UPDATE calls SET twilio_sid = ?, phone_masked = ?, caller_name = ? WHERE id = ?",
                                (call_sid, masked, display_name, call_id),
                            )
                    if param_purpose or param_appt_id:
                        st_row = conn.execute("SELECT state_json FROM calls WHERE id = ?", (call_id,)).fetchone()
                        st = json.loads(st_row["state_json"]) if st_row and st_row["state_json"] else {}
                        if param_purpose:
                            st["call_purpose"] = param_purpose
                        if param_appt_id:
                            st.setdefault("slots", {})["appointment_id"] = param_appt_id
                            st["awaiting_slot"] = "confirm_choice" if param_purpose == "appointment_reminder" else st.get("awaiting_slot")
                        conn.execute(
                            "UPDATE calls SET state_json = ? WHERE id = ?",
                            (json.dumps(st, ensure_ascii=False), call_id),
                        )
                if hub:
                    if call_id != old_call_id:
                        hub.rename(old_call_id, call_id, display_name, masked)
                    else:
                        hub.update_meta(call_id, display_name, masked)
                    hub.publish_event(
                        {
                            "type": "call_started",
                            "call_id": call_id,
                            "caller_name": display_name,
                            "phone_masked": masked,
                            "ts": utc_now_iso(),
                        }
                    )
                logger.info("WS setup call_id=%s phone=%s", call_id, masked)

            elif event_type == "interrupt":
                interrupted_text = str(event.get("utteranceUntilInterrupt") or "")
                prompt_buffer = ""
                logger.info("WS interrupt call_id=%s snippet_len=%d", call_id, len(interrupted_text))
                with db_session(config.db_path) as conn:
                    conn.execute(
                        "INSERT INTO call_turns (call_id, speaker, text, intent, tool_calls_json, ts) VALUES (?, 'system', ?, 'interrupt', '[]', ?)",
                        (call_id, f"[barge-in interrupt] {interrupted_text}".strip(), utc_now_iso()),
                    )
                if hub:
                    hub.publish_event(
                        {"type": "interrupt", "call_id": call_id, "text": interrupted_text, "ts": utc_now_iso()}
                    )

            elif event_type == "dtmf":
                digit = str(event.get("digit") or "")
                dtmf_utterances = {
                    "1": "我想预约",
                    "2": "我想查询工单",
                    "3": "请问你们营业时间是什么",
                    "4": "我要取消预约",
                    "5": "我想改期",
                    "0": "我要转人工",
                }
                if digit in ("#", "*"):
                    await websocket.send_json({"type": "sendDigits", "digits": digit})
                    continue
                turn_index += 1
                t0 = time.monotonic()
                with db_session(config.db_path) as conn:
                    row = conn.execute("SELECT state_json, caller_name, phone_masked FROM calls WHERE id = ?", (call_id,)).fetchone()
                    state = json.loads(row["state_json"]) if row and row["state_json"] else {}
                    c_name = row["caller_name"] if row else "语音来电"
                    reminder_appt = (state.get("slots") or {}).get("appointment_id")
                    if state.get("call_purpose") == "appointment_reminder" and reminder_appt:
                        reminder_dtmf = {
                            "1": f"确认我的预约 {reminder_appt}",
                            "2": f"我想改期 {reminder_appt}",
                            "3": f"取消我的预约 {reminder_appt}",
                            "0": "我要转人工",
                        }
                        if digit == "2":
                            mark_appointment_reschedule_requested(conn, reminder_appt)
                        mapped = reminder_dtmf.get(digit, dtmf_utterances.get(digit, f"按键 {digit}"))
                    else:
                        mapped = dtmf_utterances.get(digit, f"按键 {digit}")
                    res = brain.process_turn(
                        conn,
                        call_id=call_id,
                        utterance=mapped,
                        state=state,
                        caller_name=c_name,
                        caller_phone=caller_phone,
                        turn_index=turn_index,
                    )
                    elapsed_ms = int((time.monotonic() - t0) * 1000)
                    record_brain_turn(conn, call_id, f"[DTMF:{digit}] {mapped}", res, elapsed_ms)
                    p_mask = row["phone_masked"] if row else mask_phone(caller_phone)

                _publish_turn_event(hub, call_id, f"[DTMF:{digit}] {mapped}", res, c_name, p_mask)
                await _emit_relay_responses(websocket, call_id, res)

            elif event_type == "prompt":
                chunk = str(event.get("voicePrompt") or "")
                is_last = event.get("last", True)
                prompt_buffer = f"{prompt_buffer} {chunk}".strip() if prompt_buffer else chunk
                if not is_last:
                    continue

                utterance = prompt_buffer.strip()
                prompt_buffer = ""
                if not utterance:
                    continue

                turn_index += 1
                t0 = time.monotonic()
                with db_session(config.db_path) as conn:
                    row = conn.execute("SELECT state_json, caller_name, phone_masked FROM calls WHERE id = ?", (call_id,)).fetchone()
                    state = json.loads(row["state_json"]) if row and row["state_json"] else {}
                    caller_name = row["caller_name"] if row else None
                    res = brain.process_turn(
                        conn,
                        call_id=call_id,
                        utterance=utterance,
                        state=state,
                        caller_name=caller_name,
                        caller_phone=caller_phone,
                        turn_index=turn_index,
                    )
                    elapsed_ms = int((time.monotonic() - t0) * 1000)
                    record_brain_turn(conn, call_id, utterance, res, elapsed_ms)
                    p_mask = row["phone_masked"] if row else mask_phone(caller_phone)

                if hub:
                    hub.update_meta(call_id, res.get("state", {}).get("slots", {}).get("customer_name") or caller_name, p_mask)
                _publish_turn_event(hub, call_id, utterance, res, caller_name or "语音来电", p_mask)
                await _emit_relay_responses(websocket, call_id, res)

            elif event_type == "error":
                logger.warning("WS client error call_id=%s desc=%s", call_id, event.get("description"))

    except WebSocketDisconnect:
        logger.info("WS disconnected call_id=%s", call_id)
        with db_session(config.db_path) as conn:
            conn.execute(
                "UPDATE calls SET ended_at = COALESCE(ended_at, ?) WHERE id = ?",
                (utc_now_iso(), call_id),
            )
    finally:
        if hub:
            hub.unregister(call_id, websocket)
            hub.publish_event({"type": "call_ended", "call_id": call_id, "ts": utc_now_iso()})


async def dispatch_outbound_call(
    config: AppConfig,
    to_number: str,
    purpose: str = "appointment_reminder",
    appointment_id: Optional[str] = None,
    custom_message: Optional[str] = None,
) -> dict[str, Any]:
    """Trigger an outbound call via Twilio REST API when configured, else simulate locally."""
    to_clean = to_number.strip()
    if not to_clean:
        raise APIError("INVALID_PHONE", "目标号码不能为空", 400)

    masked = mask_phone(to_clean)
    call_id = generate_id("CALL")

    with db_session(config.db_path) as conn:
        appt_info = ""
        customer_name = "客户"
        if appointment_id and appointment_id.strip():
            appt = conn.execute(
                "SELECT * FROM appointments WHERE UPPER(id) = UPPER(?)",
                (appointment_id.strip(),),
            ).fetchone()
            if not appt:
                raise APIError("APPOINTMENT_NOT_FOUND", f"未找到预约单号 {appointment_id}", 404)
            customer_name = appt["customer_name"]
            appt_info = f"您在 {appt['start_at']} 预约的 {appt['service']}（单号 {appt['id']}）"

        reminder_text = custom_message or (
            f"您好 {customer_name}，这里是 CallDesk 智能语音回访：{appt_info or '提醒您留意近期预约安排'}。"
            "按 1 或回复「确认」表示准时到店，按 2 改期，按 3 取消预约。"
        )
        updated_conf_status: Optional[str] = None
        if purpose == "appointment_reminder" and appointment_id and appointment_id.strip():
            reminded_row = mark_appointment_reminded(conn, appointment_id.strip())
            if reminded_row:
                updated_conf_status = reminded_row["confirmation_status"]

        if config.twilio_configured:
            twiml_payload = (
                f'<Response><Say language="zh-CN">{escape(reminder_text)}</Say></Response>'
            )
            url = f"https://api.twilio.com/2010-04-01/Accounts/{config.twilio_account_sid}/Calls.json"
            try:
                async with httpx.AsyncClient(timeout=12.0) as client:
                    resp = await client.post(
                        url,
                        auth=(config.twilio_account_sid, config.twilio_auth_token),
                        data={
                            "To": to_clean,
                            "From": config.twilio_phone_number,
                            "Twiml": twiml_payload,
                        },
                    )
                    resp.raise_for_status()
                    data = resp.json()
                    twilio_sid = data.get("sid", "")
            except Exception as exc:
                logger.error("Twilio outbound call failed to=%s error=%s", masked, exc)
                raise APIError("TWILIO_OUTBOUND_FAILED", f"Twilio 外呼调用失败: {exc}", 502) from exc

            now_iso = utc_now_iso()
            conn.execute(
                """
                INSERT INTO calls (
                    id, twilio_sid, caller_name, phone_masked, direction, mode, outcome,
                    intent_sequence, tool_calls_json, state_json, started_at, ended_at, duration_ms
                ) VALUES (?, ?, ?, ?, 'outbound', 'twilio', 'outbound_queued', ?, '[]', '{}', ?, ?, 120)
                """,
                (call_id, twilio_sid, customer_name, masked, json.dumps([purpose]), now_iso, now_iso),
            )
            conn.execute(
                """
                INSERT INTO call_turns (call_id, speaker, text, intent, tool_calls_json, ts)
                VALUES (?, 'agent', ?, ?, '[]', ?)
                """,
                (call_id, reminder_text, purpose, now_iso),
            )
            return {
                "call_id": call_id,
                "status": "queued",
                "mode": "twilio",
                "twilio_sid": twilio_sid,
                "to_masked": masked,
                "purpose": purpose,
                "message": reminder_text,
                **({"confirmation_status": updated_conf_status} if updated_conf_status else {}),
            }

        # Zero-key local simulation mode
        now_iso = utc_now_iso()
        conn.execute(
            """
            INSERT INTO calls (
                id, twilio_sid, caller_name, phone_masked, direction, mode, outcome,
                intent_sequence, tool_calls_json, state_json, started_at, ended_at, duration_ms
            ) VALUES (?, '', ?, ?, 'outbound', 'local', 'outbound_simulated', ?, '[]', '{}', ?, ?, 85)
            """,
            (call_id, customer_name, masked, json.dumps([purpose]), now_iso, now_iso),
        )
        conn.execute(
            """
            INSERT INTO call_turns (call_id, speaker, text, intent, tool_calls_json, ts)
            VALUES (?, 'agent', ?, ?, '[]', ?)
            """,
            (call_id, reminder_text, purpose, now_iso),
        )
        logger.info("Simulated outbound call_id=%s to=%s purpose=%s", call_id, masked, purpose)
        return {
            "call_id": call_id,
            "status": "simulated",
            "mode": "local",
            "to_masked": masked,
            "purpose": purpose,
            "message": reminder_text,
            **({"confirmation_status": updated_conf_status} if updated_conf_status else {}),
        }
