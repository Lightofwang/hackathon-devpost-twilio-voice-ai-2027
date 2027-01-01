# Judges Quickstart & Verification Guide (`JUDGES.md`)

## 1. Zero-Install / Zero-Key Experience

- **No Twilio account or paid LLM API key is required.** CallDesk ships with a built-in rule + FSM dialogue engine (`DialogueBrain`), a local SQLite database seeded with sample appointments/tickets/calls, and an in-browser **Call Desk Simulator** (`通话台`) so you can test the entire voice agent loop locally in 30 seconds.
- *(There is no public hosted URL configured for this repository; the one-command local run below launches both the FastAPI backend and the zero-build SPA web console.)*

## 2. One-Command Local Run

```bash
pip install -r requirements.txt && python3 -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Then open **http://127.0.0.1:8000** in your browser:
1. Verify the green badge **本地模拟（零密钥）** in the top-right header (`GET /api/health` returns `{"status":"ok","mode":"local","brain":"rules"}`).
2. In **通话台**, click quick chips (e.g. `我想预约明天` → `下午四点剪头发`, `冲突测试(明日10:30)` → `登记候补(冲突后)`, `确认到店`, `连做(剪发+洗护)`, or `复合指令(取消+新约)`) to watch real-time intent detection, slot filling, and SQLite tool calls (`check_availability` → `book_appointment` / `confirm_appointment` / `add_to_waitlist`).
3. Switch to **预约日历** to use the **到店确认进度与批量提醒** funnel (`待提醒` / `已提醒` / `已确认到店` / `待改期` / `停接拦截` + **批量提醒未确认**), see booked/blackout slots with legend (`空闲` / `已占` / `停接`), trigger one-click **确认到店** and server-side masked **提醒外呼** reminders, test the **候补队列与空档回补** panel (cancelling `APT-DEMO02` auto-marks `WL-DEMO01` as `待通知`, then click **转正预约** or **提醒外呼**), test the **临时停接与午休封锁** panel (create a blackout overlapping `APT-DEMO02` to inspect the masked impacted-appointment alert banner and one-click **通知受影响客户**), **通话记录** to inspect KPI summary, masked phone numbers (`***8000`), and turn-by-turn transcripts, and **设置** to edit business hours/services/templates (including `confirm_confirmed` and `waitlist_confirmed`) live.

## 3. Deep-Dive Verification Path

### Key Files
- [app/main.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/app/main.py): FastAPI REST & WebSocket routes, error envelope handler, static SPA serving.
- [app/twilio_relay.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/app/twilio_relay.py): `POST /twilio/voice` TwiML generator (`<Connect><ConversationRelay .../>`) with optional `X-Twilio-Signature` validation, `WS /ws/relay` (`setup` with `purpose`/`appointmentId` reminder-mode DTMF `1=确认, 2=改期, 3=取消, 0=转人工`, `prompt`, `dtmf`, `interrupt` → `text`, `play`, `sendDigits`, `end`), `POST /api/calls/outbound` (auto-marks `reminded`), and PII masking (`sanitize_phone_fields`).
- [app/brain.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/app/brain.py): Stateful multi-turn `DialogueBrain`, CN/EN date/time/service extractors (including `confirm` intent disambiguation vs. `lookup_appointment` non-regression, negated weekday & negated service exclusion, back-to-back combo service chaining, sequential compound clauses, waitlist conflict follow-up, pre-name conflict/blackout probing, blackout reason recovery, reschedule waitlist feedback, nearest-slot recommendations), and optional OpenAI/Anthropic/Gemini adapter with automatic fallback.
- [app/tools.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/app/tools.py): SQLite-backed business tools with overlap conflict detection (`409 SLOT_CONFLICT`), pre-visit confirmation & batch reminder planner (`confirm_appointment`, `mark_appointment_reminded`, `mark_appointment_reschedule_requested`, `get_confirmation_summary`, `list_unconfirmed_for_reminder`), temporary/service-scoped blackout windows (`409 SLOT_BLACKED_OUT`, `create_blackout`, `find_impacted_appointments`, `probe_slot_status`), combo duration chaining (`resolve_combo_service`), waitlist callback queue (`add_to_waitlist`, `notify_waitlist_for_released_slot` with blackout guard, `promote_waitlist_entry`), normalized phone matching, multi-appointment disambiguation (`409 AMBIGUOUS_APPOINTMENT`), closed-day next-open recommendations, business-hours/lead-time enforcement, and `idempotency_keys` deduplication.
- [run.json](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/run.json): Standardized run manifest (`start` + `/api/health`).

### Verify Automated Tests & Controlled Experiment
```bash
# 1. Run full unit & integration test suite (34 tests)
python3 -m unittest discover -s tests -v

# 2. Run the 3-way controlled experiment (Stateless Baseline vs. Guarded 1-Turn Baseline vs. CallDesk on 86 scenarios)
python3 experiment.py
```

Look at the experiment output for the **94.2% vs. 40.7% vs. 25.6%** completion gain (100% multi-turn retention, 100% recovery & disambiguation rate, 100% context/lookup/takeover accuracy, 100% waitlist & combo accuracy, 100% blackout & pre-name accuracy, **100% confirmation & reminder accuracy**, 0 constraint/idempotency violations, 0 PII leaks, $0.00 cost, 1.764 ms P99 latency) and the **5 honestly disclosed OOD stress failures** (`S33`–`S36`, `S49`).
