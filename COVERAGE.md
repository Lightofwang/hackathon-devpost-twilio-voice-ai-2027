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

## 7. Improvement Round Record (2026-12-26 · 28 Tests Passing)

### Features Added / Expanded
- **Waitlist & Slot-Release Callback Queue** ([app/db.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/app/db.py), [app/models.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/app/models.py), [app/tools.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/app/tools.py), [app/brain.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/app/brain.py), [app/twilio_relay.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/app/twilio_relay.py), [app/main.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/app/main.py)):
  - Added SQLite `waitlist` table (plus seeded demo entry `WL-DEMO01` for tomorrow 10:30 `深度洗护`), `waitlist_confirmed` template, and REST routes `GET /api/waitlist`, `POST /api/waitlist` (idempotent, masked phone only), `POST /api/waitlist/{waitlist_id}/promote` (atomic conflict-checked booking), `POST /api/waitlist/{waitlist_id}/notify` (server-side outbound reminder call using DB phone without exposing raw phone to browser), and `DELETE /api/waitlist/{waitlist_id}` (`WL-...` 400/404 validation).
  - Hooked `notify_waitlist_for_released_slot` into `cancel_appointment`, `reschedule_appointment`, `PATCH /api/appointments/{id}`, and `DELETE /api/appointments/{id}` so cancelling or moving an appointment automatically marks overlapping `waiting` entries as `notified`, publishes SSE `waitlist_notified`, and exposes only `phone_masked` (`waitlist_matches`).
  - Added `waitlist` intent in `DialogueBrain` with `last_conflict_date`/`last_conflict_time`/`last_conflict_service`/`last_conflict_duration` preservation so a caller who hits a conflict or closed/full day can reply `"那帮我登记候补吧"` on Turn 2. Privacy check: caller-facing cancel reply only states the count of matched waitlist entries, never exposing another customer's name or phone.
- **Back-to-Back Multi-Service Combo Booking & Negation Guard** ([app/brain.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/app/brain.py), [app/tools.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/app/tools.py), [app/main.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/app/main.py)):
  - Added `_scan_service_mentions`, `extract_services`, `extract_negated_services`, and `resolve_combo_service` (`"剪发造型 + 深度洗护"`, summed `75` min contiguous duration), plus optional `duration_min` on `check_availability` / `GET /api/availability`.
  - Fixed the fallback-to-book guard that previously blocked `"连着一起做"` because `"一起"` overlapped with group-booking guards (`两位/两个人`); combo booking now genuinely enforces the full 75-minute overlap window and resets back to single-service duration when switching services.
  - Added negated service exclusion guard so utterances like `"别约洗头也别约剪发"` safely refuse to book excluded services and list remaining valid options instead of guessing blindly.
- **Tests added**: 3 new comprehensive tests (`test_waitlist_cascade_promote_and_combo_duration`, `test_waitlist_conflict_followup_combo_booking_and_negation_guard`, `test_waitlist_rest_lifecycle_privacy_and_combo_availability`) → **28/28 passing**.

### Controlled Experiment Change (Before → After)
- Expanded [experiment.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/experiment.py) from **50 → 62 scenarios** (+12 `waitlist_and_combo` scenarios `S51`–`S62` covering single-turn/conflict/closed-day/English/2-turn/idempotent waitlist, release notification & non-false-notification, reschedule release, 75-min combo overlap guard, combo-to-single reset, and promote conflict lifecycle including pre-cancel `SLOT_CONFLICT` + post-promote `WAITLIST_ALREADY_BOOKED`), tightened `S50` to verify `service == '剪发造型 + 深度洗护'` and `duration_min == 75`, and added measured metric **Waitlist & Combo Accuracy**.

| Metric | Before (50 Scenarios) | After (62 Scenarios) | Baselines (62 Scenarios: Stateless / Guarded 1-Turn) |
| --- | --- | --- | --- |
| End-to-End Task Completion | 44/50 (88.0%) | **57/62 (91.9%)** | 20/62 (32.3%) / 27/62 (43.5%) |
| Multi-Turn Slot Retention | 6/6 (100.0%) | **6/6 (100.0%)** | 2/6 (33.3%) / 2/6 (33.3%) |
| Recovery & Disambiguation | 6/6 (100.0%) | **6/6 (100.0%)** | 2/6 (33.3%) / 4/6 (66.7%) |
| Context, Lookup & Takeover | 12/12 (100.0%) | **12/12 (100.0%)** | 1/12 (8.3%) / 1/12 (8.3%) |
| Waitlist & Combo Accuracy | N/A (new metric) | **13/13 (100.0%)** | 1/13 (7.7%) / 2/13 (15.4%) |
| Constraint / Idempotency Violations | 0 | **0** | 11 / 1 |
| Raw Phone PII Leaks | 0 | **0** | 3 / 0 |
| Latency (Mean / P95 / P99 ms) | 0.711 / 1.221 / 1.729 | **0.802 / 1.273 / 1.936** | 0.338/0.430/4.627 / 0.386/0.756/1.014 |
| External LLM/API Cost | $0.00 | **$0.00** | $0.00 / $0.00 |

### Design & Visual Audit Problems Fixed
Preserved the owner-approved CallDesk light five-view visual identity (slate/cobalt/emerald, inline SVG icons with uniform 1.75px stroke, zero emoji) and inspected `before-home.png`, `after-home.png`, `after-home-final.png`, `after-calendar.png`, `after-calendar-seeded.png`, `after-desk.png`, `after-logs.png`, `after-settings.png`, and `after-mobile.png` (`390×844`) via headless Chromium:
1. **Above-the-fold clipping & orphan wraps on Overview (`before-home.png` → `after-home-final.png`)**: At `1440×900`, the bottom `evidence-footnote` was half-clipped at the fold with a scrollbar, `工作\n台。`, `历。`, and `落。` wrapped as single-character orphans, and the second ledger cell wrapped `基线\n15.4%）` onto two lines. Tightened `.overview-shell` vertical spacing and copy so all four ledger cells align on one row and the complete overview fits cleanly inside `1440×900` with zero scrollbar (published to [docs/screenshot-home.png](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/docs/screenshot-home.png)).
2. **Calendar waitlist panel alignment & blank render flash (`after-calendar.png` → `after-calendar-seeded.png`)**: Added the full-width `候补队列与空档回补` panel below `.calendar-grid`, fixed the `加入候补` button height mismatch (`36px` → `min-height: 38px`) to align with adjacent inputs, switched `.calendar-grid` to `align-items: stretch` so both upper cards share a crisp bottom baseline, and fetched availability/appointments/waitlist concurrently via `Promise.all` to remove the sequential blank waitlist render.
3. **Cross-view feature wiring**: Added `登记候补(冲突后)` and `连做(剪发+洗护)` chips to Call Desk, `waitlist_joined` filter to Call Logs, `候补排队` live stat on Overview, and `waitlist_confirmed` template editor to Settings.

### Honest Failures & Cost Disclosure
- **5 remaining OOD rule-engine boundaries (`S33`–`S36`, `S49`)**: Vague non-clock time (`傍晚下班后左右`), simultaneous 2-person group booking (`约两位师傅`), forgotten caller identity & appointment ID, weather-conditional rescheduling, and ambiguous double-negation service exclusion (`别约洗头也别约剪发` — engine now safely refuses to book excluded services and asks the caller to pick from remaining options instead of blindly guessing `常规咨询`/`设备检修`).
- **Cost & live telephony**: All tests and controlled experiments ran offline at **$0.00** external API cost; real Twilio PSTN dialing and live paid LLM comparisons were not executed in this offline environment.

## 8. Improvement Round Record (2026-12-29 · 31 Tests Passing)

### Features Added / Expanded
- **Temporary & Service-Scoped Blackout Windows with Impacted-Caller Cascade** ([app/db.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/app/db.py), [app/models.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/app/models.py), [app/tools.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/app/tools.py), [app/main.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/app/main.py)):
  - Added SQLite `blackouts` table (with future demo entry `BLK-DEMO01` at `today + 5 days` `12:00–13:00` `"午间消毒与设备巡检"` so existing tests/scenarios stay unaffected), `BlackoutCreateRequest`, and REST endpoints `GET /api/blackouts`, `POST /api/blackouts` (idempotent, duplicate 409, masked `impacted_appointments`), `DELETE /api/blackouts/{blackout_id}` (`BLK-...` 400/404 validation), and `POST /api/blackouts/{blackout_id}/notify-impacted` (server-side outbound reschedule reminder using DB phone without exposing raw phone to browser).
  - Enforced `_find_blackout_conflict` across `check_availability` (`reason: "blackout"`, `blackout_reason`), `book_appointment`, `reschedule_appointment`, `PATCH /api/appointments/{id}`, and `promote_waitlist_entry` (`409 SLOT_BLACKED_OUT`). Scoped blackouts block both matching single services and combo services containing them while leaving unrelated services bookable.
  - Hardened `notify_waitlist_for_released_slot` so cancelling an appointment inside an active blackout window does **not** falsely mark overlapping waitlist entries as `notified`.
- **Pre-Name Slot Conflict / Blackout Probing & Voice Recovery** ([app/tools.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/app/tools.py), [app/brain.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/app/brain.py)):
  - **Real UX bug fixed**: Previously, anonymous callers (`访客`) requesting an already-booked, blacked-out, or out-of-hours time were told `"好的，XX 有空档。请问怎么称呼您？"` before any conflict check ran. Added `probe_slot_status` and invoked it prior to asking for `customer_name`, giving immediate conflict/blackout reasons, nearest open alternatives, and preserving `last_conflict_*` for seamless waitlist follow-up.
  - Surfaced blackout reasons on all-day closures and reschedule conflicts, and added reschedule waitlist-match count feedback (`"（后台已将 N 条同档候补标记为待回电通知）"`) to match `cancel`.
- **Tests added**: 3 new comprehensive tests (`test_blackout_windows_service_scope_impacted_and_waitlist_guard`, `test_blackout_reason_pre_name_guard_and_reschedule_waitlist_feedback`, `test_blackout_rest_lifecycle_patch_guard_and_notify_impacted`) → **31/31 passing**.

### Controlled Experiment Change (Before → After)
- Expanded [experiment.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/experiment.py) from **62 → 74 scenarios** (+12 `blackout_and_recovery` scenarios `S63`–`S74` covering global blackout reason, pre-name blackout/conflict warnings, 2-turn blackout→waitlist, service-scoped blackout isolation & combo blocking, reschedule into blackout, reschedule waitlist count feedback, all-day blackout next-open recovery, cancel-inside-blackout no-false-notification, waitlist promote guard, and masked impacted-appointment reporting), added delta blackout violation checking in `_has_blackout_violation`, and added measured metric **Blackout & Pre-Name Accuracy**.

| Metric | Before (62 Scenarios) | After (74 Scenarios) | Baselines (74 Scenarios: Stateless / Guarded 1-Turn) |
| --- | --- | --- | --- |
| End-to-End Task Completion | 57/62 (91.9%) | **69/74 (93.2%)** | 22/74 (29.7%) / 30/74 (40.5%) |
| Multi-Turn Slot Retention | 6/6 (100.0%) | **6/6 (100.0%)** | 2/6 (33.3%) / 2/6 (33.3%) |
| Recovery & Disambiguation | 6/6 (100.0%) | **6/6 (100.0%)** | 2/6 (33.3%) / 4/6 (66.7%) |
| Context, Lookup & Takeover | 12/12 (100.0%) | **12/12 (100.0%)** | 1/12 (8.3%) / 1/12 (8.3%) |
| Waitlist & Combo Accuracy | 13/13 (100.0%) | **13/13 (100.0%)** | 1/13 (7.7%) / 2/13 (15.4%) |
| Blackout & Pre-Name Accuracy | N/A (new metric) | **12/12 (100.0%)** | 2/12 (16.7%) / 3/12 (25.0%) |
| Constraint / Idempotency Violations | 0 | **0** | 13 / 1 |
| Raw Phone PII Leaks | 0 | **0** | 3 / 0 |
| Latency (Mean / P95 / P99 ms) | 0.802 / 1.273 / 1.936 | **0.84 / 1.272 / 1.733** | 0.339/0.519/0.854 / 0.372/0.796/0.912 |
| External LLM/API Cost | $0.00 | **$0.00** | $0.00 / $0.00 |

### Design & Visual Audit Problems Fixed
Preserved the owner-approved CallDesk light five-view visual identity (slate/cobalt/emerald, inline SVG icons with uniform 1.75px stroke, zero emoji) and inspected `after-overview.png`, `after-overview-final.png` (`docs/screenshot-home.png`), `after-calendar.png`, `after-calendar-final.png`, `after-desk-final.png`, and `after-mobile.png` (`390×844`) via headless Chromium:
1. **Calendar upper-left empty whitespace & indistinguishable blocked slots (`after-calendar.png` → `after-calendar-final.png`)**: Stretching `.calendar-grid` left blank space under the 4 rows of slots while `已占` and `停接` weren't differentiated. Added amber `.slot-btn.blackout` (`停接` with reason tooltip) vs slate `.slot-btn.busy` (`已占`), a 3-swatch legend with live counts (`空闲 14 · 已占 2 · 停接 2`), and a `当日停接窗口` summary note inside the card, plus the full-width `临时停接与午休封锁` panel with impacted-appointment amber alert banner and one-click `通知受影响客户`.
2. **Overview hero wrap, consistent latency units & `/favicon.ico` 404 (`after-overview.png` → `docs/screenshot-home.png`)**: Fixed awkward mid-word line break (`先预\n检原因`) in `.hero-desc`, updated the ledger to measured 74-scenario numbers with unified `ms` unit formatting (`均值 0.84 · P95 1.272 · P99 1.733 ms`), and added an inline SVG favicon to eliminate the `404 /favicon.ico` browser request observed in `uvicorn.log`.
3. **Diagnostic note**: Chromium `--virtual-time-budget` hung on the persistent SSE stream (`/api/calls/events`) in `/#call-desk`; capturing without `--virtual-time-budget` rendered `after-desk-final.png` cleanly.

### Honest Failures & Cost Disclosure
- **5 remaining OOD rule-engine boundaries (`S33`–`S36`, `S49`)**: Vague non-clock time (`傍晚下班后左右`), simultaneous 2-person group booking (`约两位师傅`), forgotten caller identity & appointment ID, weather-conditional rescheduling, and ambiguous double-negation service exclusion (`别约洗头也别约剪发` — engine safely refuses to book excluded services and asks the caller to pick from remaining options).
- **Cost & live telephony**: All tests and controlled experiments ran offline at **$0.00** external API cost; real Twilio PSTN dialing and live paid LLM comparisons were not executed in this offline environment. Note also that our initial run of `experiment.py` flagged `1` blackout violation on `S71` because pre-existing seeded `APT-DEMO02` overlapped the newly added all-day test blackout; we updated the harness to measure delta violations (`after - before`) introduced during each scenario.

## 9. Improvement Round Record (2027-01-01 · 34 Tests Passing)

### Features Added / Expanded
- **Pre-Visit Appointment Confirmation & Outbound Reminder DTMF Loop** ([app/db.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/app/db.py), [app/models.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/app/models.py), [app/tools.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/app/tools.py), [app/brain.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/app/brain.py), [app/twilio_relay.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/app/twilio_relay.py), [app/main.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/app/main.py)):
  - Added backward-compatible SQLite migration `_ensure_column` adding `confirmation_status` (`unconfirmed` | `reminded` | `confirmed` | `reschedule_requested`), `reminded_at`, and `confirmed_at` to `appointments` (preserving spec §3 `status` enum `booked|rescheduled|cancelled|done`), plus `confirm_confirmed` template.
  - Added business tools `confirm_appointment` (idempotent, multi-appointment disambiguation, rejects cancelled/done with 409), `mark_appointment_reminded` (never downgrades `confirmed`), `mark_appointment_reschedule_requested`, `get_confirmation_summary`, and `list_unconfirmed_for_reminder` (separates `eligible`, `skipped_confirmed`, `skipped_already_reminded`, `skipped_no_phone`, and `skipped_blackout` with masked phones). Rescheduling resets confirmation back to `unconfirmed` and cancelling clears `confirmed_at`.
  - Added `confirm` intent in `DialogueBrain` (handling CN/EN explicit confirmation, multi-appointment disambiguation, short affirmative follow-up after `lookup_appointment` prompt, while keeping `"确认一下我约的是几点"` strictly in `lookup_appointment` with zero false confirms).
  - Upgraded `WS /ws/relay` so outbound reminder sessions (`customParameters.purpose == "appointment_reminder"` + `appointmentId`) support reminder-mode DTMF (`1` confirm, `2` flag `reschedule_requested` & reschedule, `3` cancel + waitlist notify, `0` escalate), and upgraded `dispatch_outbound_call` to auto-mark `reminded` and speak DTMF instructions.
  - Added REST endpoints `GET /api/appointments/confirmation-summary`, `POST /api/appointments/remind-unconfirmed`, `POST /api/appointments/{id}/confirm`, `POST /api/appointments/{id}/remind` (server-side DB phone lookup, removing raw `data-phone` from Calendar DOM buttons!), and optional `confirmation_status` filter/patch on `/api/appointments`.
- **Tests added**: 3 new comprehensive tests (`test_confirmation_lifecycle_reschedule_reset_and_batch_remind_planner` including legacy DB migration, `test_confirm_intent_disambiguation_and_lookup_non_regression`, `test_confirm_rest_batch_remind_privacy_and_ws_reminder_dtmf`) → **34/34 passing**.

### Controlled Experiment Change (Before → After)
- Expanded [experiment.py](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/experiment.py) from **74 → 86 scenarios** (+12 `confirmation_and_reminder` scenarios `S75`–`S86`), strengthened `GuardedSingleTurnBaseline` with explicit-ID `confirm_appointment` support (keeping `StatelessKeywordBaseline` naive), added measured metric **Confirmation & Reminder Accuracy**, and added integrity violation checks for false confirmation on lookup (`S86`) and stale `confirmed` state after rescheduling (`S79`).

| Metric | Before (74 Scenarios) | After (86 Scenarios) | Baselines (86 Scenarios: Stateless / Guarded 1-Turn) |
| --- | --- | --- | --- |
| End-to-End Task Completion | 69/74 (93.2%) | **81/86 (94.2%)** | 22/86 (25.6%) / 35/86 (40.7%) |
| Multi-Turn Slot Retention | 6/6 (100.0%) | **6/6 (100.0%)** | 2/6 (33.3%) / 2/6 (33.3%) |
| Recovery & Disambiguation | 6/6 (100.0%) | **6/6 (100.0%)** | 2/6 (33.3%) / 4/6 (66.7%) |
| Context, Lookup & Takeover | 12/12 (100.0%) | **12/12 (100.0%)** | 1/12 (8.3%) / 1/12 (8.3%) |
| Waitlist & Combo Accuracy | 13/13 (100.0%) | **13/13 (100.0%)** | 1/13 (7.7%) / 2/13 (15.4%) |
| Blackout & Pre-Name Accuracy | 12/12 (100.0%) | **12/12 (100.0%)** | 2/12 (16.7%) / 3/12 (25.0%) |
| Confirmation & Reminder Accuracy | N/A (new metric) | **12/12 (100.0%)** | 0/12 (0.0%) / 5/12 (41.7%) |
| Constraint / Idempotency Violations | 0 | **0** | 13 / 1 |
| Raw Phone PII Leaks | 0 | **0** | 3 / 0 |
| Latency (Mean / P95 / P99 ms) | 0.84 / 1.272 / 1.733 | **0.889 / 1.398 / 1.764** | 0.338/0.463/0.836 / 0.408/0.894/0.958 |
| External LLM/API Cost | $0.00 | **$0.00** | $0.00 / $0.00 |

### Design & Visual Audit Problems Fixed
Preserved the owner-approved CallDesk light five-view visual identity (slate/cobalt/emerald, inline SVG icons with uniform 1.75px stroke, zero emoji) and inspected `home.png`, `home-v2.png` ([docs/screenshot-home.png](file:///home/ubuntu/retrofit/hackathon-devpost-twilio-voice-ai-2027/docs/screenshot-home.png)), `calendar.png`, `calendar-v2.png`, `calendar-v3.png`, `desk.png`, `logs.png`, `settings.png`, `settings-v2.png`, `mobile.png`, `mobile-v2.png`, and `mobile-cal-v3.png` via headless Chromium:
1. **Hash-route active nav flash & blank calendar flash (`calendar.png`, `settings.png` → `calendar-v3.png`, `settings-v2.png`)**: Hardcoded `active` on the `overview` nav button in `static/index.html` caused a mid-transition blue highlight on `#calendar` and `#settings` initial loads, and `#slotsBoard` rendered empty while awaiting API fetch. Removed hardcoded `active` so `init()` highlights the exact target view immediately, and added an inline loading message for `#slotsBoard`.
2. **Mobile headline wrap & confirmation funnel card padding (`mobile.png` → `mobile-v2.png`, `mobile-cal-v2.png` → `mobile-cal-v3.png`)**: At `390×844`, `AI 接听校验` split across lines as `校\n验`, and the 5th confirmation funnel metric card (`停接拦截 0`) inherited desktop `padding-right: 0; border-right: none;`, pushing `0` flush against its right border. Added `.hero-phrase` (`inline-block`), switched mobile funnel metrics to a balanced 2-column grid with explicit `padding: 6px 10px` and border on `.funnel-item:last-child`, and fixed ISO `T` timestamp formatting (`2027-01-02T10:30` → `2027-01-02 10:30`) in Calendar appointment rows.
3. **Cross-view feature integration**: Added Calendar's confirmation funnel strip, `确认状态` filter, `批量提醒未确认` button, `确认到店` row button, calm slate-blue `.pill-info` badge (`已提醒`), Call Desk `确认到店` chip, Call Logs `confirmed` filter, Settings `confirm_confirmed` template editor, and updated Overview's 4-cell ledger to measured 86-scenario results inside `1440×900` with zero scrollbar.

### Honest Failures & Cost Disclosure
- **5 remaining OOD rule-engine boundaries (`S33`–`S36`, `S49`)**: Vague non-clock time (`傍晚下班后左右`), simultaneous 2-person group booking (`约两位师傅`), forgotten caller identity & appointment ID, weather-conditional rescheduling, and ambiguous double-negation service exclusion (`别约洗头也别约剪发` — safely refuses excluded services instead of guessing).
- **Cost & live telephony**: All tests and controlled experiments ran offline at **$0.00** external API cost; real Twilio PSTN dialing and live paid LLM comparisons were not executed in this offline environment. Note also that during our initial `experiment.py` edit, `edit_file` matched `elif intent == "cancel":` inside *both* baseline classes, temporarily giving `StatelessKeywordBaseline` a confirm branch and bumping its PII leaks to `4`; we caught and removed the duplicate branch before re-running to record the final measured `0/12` / `5/12` / `12/12` numbers.
