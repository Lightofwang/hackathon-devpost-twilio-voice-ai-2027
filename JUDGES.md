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
2. In **通话台**, click quick chips (e.g. `我想预约明天` → `下午四点剪头发`, `冲突测试(明日10:30)` to see nearest-slot suggestions, or `复合指令(取消+新约)`) to watch real-time intent detection, slot filling, and SQLite tool calls (`check_availability` → `book_appointment`).
3. Switch to **预约日历** to see booked slots turn unavailable, trigger one-click **提醒外呼** reminders, and test conflict rejection / cancellation, **通话记录** to inspect KPI summary, masked phone numbers (`***8000`), and turn-by-turn transcripts, and **设置** to edit business hours/services/templates live.

## 3. Deep-Dive Verification Path

### Key Files
- [app/main.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/app/main.py): FastAPI REST & WebSocket routes, error envelope handler, static SPA serving.
- [app/twilio_relay.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/app/twilio_relay.py): `POST /twilio/voice` TwiML generator (`<Connect><ConversationRelay .../>`) with optional `X-Twilio-Signature` validation, `WS /ws/relay` (`setup`, `prompt`, `dtmf`, `interrupt` → `text`, `play`, `sendDigits`, `end`), `POST /api/calls/outbound`, and PII masking (`sanitize_phone_fields`).
- [app/brain.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/app/brain.py): Stateful multi-turn `DialogueBrain`, CN/EN date/time/service extractors (including negated weekday exclusion, sequential compound clauses, nearest-slot recommendations), and optional OpenAI/Anthropic/Gemini adapter with automatic fallback.
- [app/tools.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/app/tools.py): 6 SQLite-backed business tools with overlap conflict detection (`409 SLOT_CONFLICT`), normalized phone matching, multi-appointment disambiguation (`409 AMBIGUOUS_APPOINTMENT`), closed-day next-open recommendations, business-hours/lead-time enforcement, and `idempotency_keys` deduplication.
- [run.json](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/run.json): Standardized run manifest (`start` + `/api/health`).

### Verify Automated Tests & Controlled Experiment
```bash
# 1. Run full unit & integration test suite (25 tests)
python3 -m unittest discover -s tests -v

# 2. Run the 3-way controlled experiment (Stateless Baseline vs. Guarded 1-Turn Baseline vs. CallDesk on 50 scenarios)
python3 experiment.py
```

Look at the experiment output for the **88.0% vs. 50.0% vs. 38.0%** completion gain (100% multi-turn retention, 100% recovery & disambiguation rate, 100% context/lookup/takeover accuracy, 0 constraint/idempotency violations, 0 PII leaks, $0.00 cost, 1.729 ms P99 latency) and the **6 honestly disclosed OOD stress failures** (`S33`–`S36`, `S49`–`S50`).
