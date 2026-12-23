# Spec Coverage Audit (`COVERAGE.md`)

Audited against `/home/ubuntu/HackathonHub/site/data/specs/devpost-twilio-voice-ai-2027/spec.md` (strict check: stubs, hardcoded demo replies, and dead controls excluded).  
**Final Status: 0 incomplete items remaining.**

## 1. Core Features (Spec §2)

| Spec Requirement | Status | Implementation Evidence |
| --- | --- | --- |
| Twilio ConversationRelay TwiML webhook & WebSocket (`setup`, `prompt`, `dtmf`, `interrupt`, `text`, `play`, `sendDigits`, `end`, barge-in & turn management) | ✅ | [app/twilio_relay.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/app/twilio_relay.py) (`handle_twilio_voice_webhook`, `build_ws_url`, `handle_relay_websocket`, `_emit_relay_responses`) |
| Zero-key default Dialogue Brain (Rule + FSM for 6 intents + fallback) | ✅ | [app/brain.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/app/brain.py) (`DialogueBrain.process_turn`, `detect_intent`, `extract_date`, `extract_time`, `extract_service`, `extract_ids_and_phone`, `extract_name`) |
| Optional OpenAI / Anthropic / Gemini adapter with automatic rule-engine fallback | ✅ | [app/brain.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/app/brain.py) (`_maybe_llm_extract`, `_parse_llm_json`, `DialogueBrain.process_turn`) |
| 6 SQLite Business Tools with idempotency keys & conflict detection (`check_availability`, `book_appointment`, `reschedule_appointment`, `cancel_appointment`, `lookup_ticket`, `escalate_to_human`) | ✅ | [app/tools.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/app/tools.py) (`check_availability`, `book_appointment`, `reschedule_appointment`, `cancel_appointment`, `lookup_ticket`, `escalate_to_human`, `_get_idempotent_result`, `_has_conflict`) |
| In-browser simulated call console (typing or SpeechRecognition, live reply, tool trace, booking result) | ✅ | [static/index.html](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/static/index.html) (`#view-call-desk`), [static/app.js](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/static/app.js) (`sendUtterance`, `renderAgentState`, `SpeechRec`) |
| Call logs & turn-by-turn replay with date/outcome filters | ✅ | [app/main.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/app/main.py) (`list_calls`, `get_call_detail`), [static/app.js](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/static/app.js) (`loadCalls`, `openCallDrawer`) |
| Business rules & prompt templates live configuration | ✅ | [app/db.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/app/db.py) (`load_settings`, `save_settings`), [app/main.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/app/main.py) (`get_settings`, `update_settings`), [static/app.js](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/static/app.js) (`loadSettings`, `#saveSettingsBtn`) |
| Outbound call trigger (`POST /api/calls/outbound` & console button, Twilio REST vs. simulated mode) | ✅ | [app/twilio_relay.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/app/twilio_relay.py) (`dispatch_outbound_call`), [static/index.html](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/static/index.html) (`#outboundForm`), [static/app.js](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/static/app.js) |

## 2. REST API & JSON Contracts (Spec §3)

| Endpoint / Contract | Status | Implementation Evidence |
| --- | --- | --- |
| Unified JSON error envelope `{"error": {"code": "...", "message": "..."}}` | ✅ | [app/models.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/app/models.py) (`APIError`, `error_payload`), [app/main.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/app/main.py) (`api_error_handler`, `http_error_handler`, `validation_error_handler`) |
| `GET /api/health` | ✅ | [app/main.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/app/main.py) (`health`) |
| `POST /twilio/voice` (form-encoded TwiML `<Connect><ConversationRelay .../></Connect>`) | ✅ | [app/main.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/app/main.py) (`twilio_voice`), [app/twilio_relay.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/app/twilio_relay.py) (`handle_twilio_voice_webhook`) |
| `WS /ws/relay` | ✅ | [app/main.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/app/main.py) (`ws_relay`), [app/twilio_relay.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/app/twilio_relay.py) (`handle_relay_websocket`) |
| `POST /api/calls/simulate` | ✅ | [app/main.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/app/main.py) (`simulate_call`) |
| `POST /api/calls/outbound` | ✅ | [app/main.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/app/main.py) (`outbound_call`) |
| `POST /api/calls/{call_id}/intervene` (manual takeover) | ✅ | [app/main.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/app/main.py) (`intervene_call`) |
| `GET /api/calls` (`date`, `outcome`, `page`, `page_size`) | ✅ | [app/main.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/app/main.py) (`list_calls`) |
| `GET /api/calls/{call_id}` (with `turns`) | ✅ | [app/main.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/app/main.py) (`get_call_detail`) |
| `GET/POST/PATCH/DELETE /api/appointments` | ✅ | [app/main.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/app/main.py) (`list_appointments`, `create_appointment`, `update_appointment`, `delete_appointment`) |
| `GET /api/availability?date=YYYY-MM-DD&service=...` | ✅ | [app/main.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/app/main.py) (`availability`) |
| `GET /api/tickets` & `GET /api/tickets/{ticket_id}` | ✅ | [app/main.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/app/main.py) (`list_tickets`, `get_ticket`) |
| `GET /api/settings` & `PUT /api/settings` | ✅ | [app/main.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/app/main.py) (`get_settings`, `update_settings`) |

## 3. Frontend UI & Non-Functional Constraints (Spec §4–5)

| Requirement | Status | Implementation Evidence |
| --- | --- | --- |
| SPA 4-view navigation (通话台 / 预约日历 / 通话记录 / 设置) + top mode badge (green local / blue Twilio) | ✅ | [static/index.html](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/static/index.html), [static/app.js](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/static/app.js), [static/styles.css](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/static/styles.css) |
| 通话台: caller inputs, quick chips, chat bubbles, manual intervene, outbound trigger, intent/slots/tool trace | ✅ | [static/index.html](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/static/index.html#L36-L160), [static/app.js](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/static/app.js#L77-L247) |
| 预约日历: daily open/busy slot grid, click-to-fill manual booking, mark done/cancel | ✅ | [static/index.html](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/static/index.html#L163-L236), [static/app.js](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/static/app.js#L250-L375) |
| 通话记录: date/outcome filters, paginated table, detail drawer, tickets grid | ✅ | [static/index.html](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/static/index.html#L239-L300), [static/app.js](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/static/app.js#L377-L485) |
| 设置: business hours, slot step, lead time, work days, services CRUD, 6 templates | ✅ | [static/index.html](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/static/index.html#L303-L386), [static/app.js](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/static/app.js#L487-L580) |
| Zero-key local run, SQLite single-file, idempotent tools, masked phone logs, `unittest` suite, MIT `LICENSE`, `run.json` | ✅ | [app/config.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/app/config.py), [app/db.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/app/db.py), [tests/](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/tests), [LICENSE](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/LICENSE), [run.json](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/run.json) |

## 4. Gaps Found During Audit & Fixed

1. **`WS /ws/relay` `play` & `sendDigits` commands**: Added `_emit_relay_responses` in [app/twilio_relay.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/app/twilio_relay.py) and `hold_audio_url` / `transfer_digits` settings support + `#`/`*` DTMF passthrough (`sendDigits`), tested in `test_ws_relay_play_and_send_digits`.
2. **LLM fenced-JSON parsing & slot merging**: Added `_parse_llm_json` and slot-level fallback merging in [app/brain.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/app/brain.py), tested in `test_cancel_bare_name_followup_and_llm_fenced_slot_merge`.
3. **NLU Chinese-adjacent ISO date & bare-name follow-up**: Fixed `\b` regex failure before Chinese characters (`(?<!\d)(20\d{2})...`) and `约明天` / bare-name follow-up during `cancel`/`reschedule` in [app/brain.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/app/brain.py).
4. **Booking/reschedule/settings rule consistency**: Enforced `lead_time_min` & past-date guards in `book_appointment` / `reschedule_appointment` ([app/tools.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/app/tools.py)), `work_days` & service-duration conflict checks in `PATCH /api/appointments/{id}`, and `open_time < close_time` validation in `PUT /api/settings` ([app/main.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/app/main.py)).
5. **UI pagination, intervention status, and local dates**: Added Call Logs pagination (`#callsPagination`), status updates on manual intervention, and `formatLocalDate()` in [static/index.html](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/static/index.html) and [static/app.js](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/static/app.js).
6. **Execution manifest**: Added [run.json](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/run.json) with `{python}` / `{host}` / `{port}` placeholders and `/api/health` health check path.

## 5. Deepening Round Enhancements (22 Tests Passing)

1. **Phone normalization & multi-appointment disambiguation**: Added `normalize_phone_digits`, `_phones_match`, `date_hint`/`service_hint` narrowing, and `409 AMBIGUOUS_APPOINTMENT` handling in [app/tools.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/app/tools.py) and [app/brain.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/app/brain.py), plus `new_service` updates on reschedule (`"换成深度洗护"`).
2. **Conflict proximity & closed-day next-open recommendations**: `check_availability` computes `next_available` when a day is closed or full, and `_format_open_slots` ranks nearby alternatives around the requested time.
3. **Richer CN/EN NLU & sequential compound clauses**: Added negated weekday exclusion (`除了周X以外`), workday/weekend resolution, quarter-hour/English time phrasing, Chinese-adjacent `APT-`/`TK-` ID matching, and sequential clause execution (`_split_compound_clauses`).
4. **Twilio webhook verification & UI polish**: Added `compute_twilio_signature` / `verify_twilio_signature` in [app/twilio_relay.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/app/twilio_relay.py), outbound `appointment_id` 404 check, logs KPI strip, and one-click calendar reminder outbound trigger in [static/index.html](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/static/index.html) and [static/app.js](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/static/app.js).

## 6. Improvement Round Record (2026-12-23 · 25 Tests Passing)

### Features Added / Expanded
- **Live WebSocket takeover, AI resume & SSE session hub** ([app/main.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/app/main.py), [app/twilio_relay.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/app/twilio_relay.py), [app/models.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/app/models.py), [app/db.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/app/db.py)): Completed and hardened the interrupted round's `RelaySessionManager`, `GET /api/calls/active`, `GET /api/calls/events` (SSE), `POST /api/calls/{call_id}/resume`, `hold_ai` silent-recording flag on `/intervene`, and `caller_context` repeat-caller enrichment (building on `254ac3e`).
  - **Bugs found & fixed**: (1) `get_call_detail` previously sanitized `slots["phone"]` into `***4321` *before* calling `get_caller_context`, breaking normalized-phone repeat-caller matching; fixed to query on raw slots and sanitize only the HTTP response. (2) `record_brain_turn` could overwrite `state_json.taken_over` with a stale snapshot during concurrent `/intervene` or `/resume` requests (causing a real WebSocket test hang); fixed by preserving persisted `taken_over` inside the write transaction and adding `PRAGMA busy_timeout = 3000`.
  - **Mid-booking self-correction guard** ([app/brain.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/app/brain.py)): Discovered via the expanded experiment that short utterances like `"不对，改到后天下午四点"` or `"换成深度洗护"` while `awaiting_slot == "customer_name"` were falsely accepted as the caller's name. Tightened the bare-name follow-up guard to reject utterances containing date/time/service/preference/correction markers (regression test in `test_appointment_lookup_self_correction_and_slot_preference`).

### Controlled Experiment Change (Before → After)
- Expanded [experiment.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/experiment.py) from **36 → 50 scenarios** (+12 `lookup_context_takeover` scenarios `S37`–`S48` + 2 hard OOD stress cases `S49`–`S50`), tightened `S49` so double-negation service exclusion is scored honestly (not falsely passed), and added **two measured metrics**: **Context, Lookup & Takeover Rate** and **P99 Turn Latency (ms)**.

| Metric | Before (36 Scenarios) | After (50 Scenarios) | Baselines (50 Scenarios: Stateless / Guarded 1-Turn) |
| --- | --- | --- | --- |
| End-to-End Task Completion | 32/36 (88.9%) | **44/50 (88.0%)** | 19/50 (38.0%) / 25/50 (50.0%) |
| Multi-Turn Slot Retention | 6/6 (100.0%) | **6/6 (100.0%)** | 2/6 (33.3%) / 2/6 (33.3%) |
| Recovery & Disambiguation | 6/6 (100.0%) | **6/6 (100.0%)** | 2/6 (33.3%) / 4/6 (66.7%) |
| Context, Lookup & Takeover | N/A (new metric) | **12/12 (100.0%)** | 1/12 (8.3%) / 1/12 (8.3%) |
| Constraint / Idempotency Violations | 0 | **0** | 9 / 1 |
| Raw Phone PII Leaks | 0 | **0** | 3 / 0 |
| Latency (Mean / P95 / P99 ms) | 0.779 / 1.207 / N/A | **0.711 / 1.221 / 1.729** | 0.307/0.403/4.436 / 0.323/0.65/0.697 |
| External LLM/API Cost | $0.00 | **$0.00** | $0.00 / $0.00 |

### Design & Multi-View Structure Problems Fixed
Audited `before-home.png` and every post-change view via headless Chromium (`1440×900` and `390×844` mobile) while preserving CallDesk's slate/cobalt/emerald visual identity and using zero emoji (inline SVG icons with uniform 1.75px stroke):
1. **Single dense 3-column homepage → 5-view SPA (`概览` → `通话台` → `预约日历` → `通话记录` → `设置`)**: Added an airy asymmetric-split landing view ([docs/screenshot-home.png](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/docs/screenshot-home.png)) with a clearly labeled demo call-flow preview, live DB counts, 3 open typographic workflow steps, and the 50-scenario experiment ledger fitting cleanly above the fold at `1440×900`.
2. **Phone input overflow in Call Desk**: `.form-grid-2` lacked `min-width: 0`, causing the caller phone input (`13800138000`) to overflow out of the left panel into the center gutter. Fixed with `minmax(0, ...)` grid tracks and `min-width: 0` across all inputs and cards, and split the overloaded left panel into `模拟来电 | 外呼触发` sub-tabs alongside the new SSE `实时会话队列` rail, `来电客户画像` block, and `恢复 AI` button.
3. **Settings weekday checkboxes, view fade, and mobile nav scrollbar**: Excluded checkboxes from `.field input { width: 100% }` so Mon–Sun render inline, added aligned column headers above `服务项目配置`, removed `opacity: 0` initial view animation so views render crisp immediately (and applied initial hash nav active state before async `init()` fetches), collapsed mobile live snapshot to 2×2, and replaced the mobile horizontal nav scrollbar with clean wrapping.

### Honest Failures & Cost Disclosure
- **6 OOD rule-engine failures (`S33`–`S36`, `S49`–`S50`)**: Vague non-clock time (`傍晚下班后左右`), simultaneous 2-person booking, forgotten caller identity & appointment ID, weather-conditional rescheduling, double-negation service exclusion (`别约洗头也别约剪发`), and back-to-back dual-service duration chaining (`剪发和深度洗护连着一起做`).
- **Cost & live telephony**: All tests and controlled experiments ran offline at **$0.00** external API cost; real Twilio PSTN dialing and live paid LLM comparisons were not executed in this offline environment.
