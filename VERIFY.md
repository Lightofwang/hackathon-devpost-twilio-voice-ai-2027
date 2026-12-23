# VERIFY.md — worker verification gate

- tests: exit=0 Ran 25 tests in 0.613s  OK
- server start: /usr/bin/python3 -m uvicorn app.main:app --host 127.0.0.1 --port 43531
- health /api/health: 200 OK
- homepage /: status=200 bytes=29628 title='CallDesk — 语音预约与工单调度台' (snapshot: verify-homepage.html)
- screenshot: verify-homepage.png (ok)
- screenshot published to docs/screenshot-home.png (hub card)
- endpoint POST /api/calls/outbound: in OpenAPI ok
- endpoint GET /api/health: in OpenAPI ok
- endpoint POST /api/calls/simulate: in OpenAPI ok
- endpoint GET /api/calls: in OpenAPI ok
- endpoint GET /api/calls/{call_id}: in OpenAPI ok
- endpoint GET /api/appointments: in OpenAPI ok
- endpoint POST /api/appointments: in OpenAPI ok
- endpoint PATCH /api/appointments/{id}: 400 ok
- endpoint DELETE /api/appointments/{id}: 400 ok
- endpoint GET /api/availability: in OpenAPI ok
- endpoint GET /api/tickets/{ticket_id}: in OpenAPI ok
- endpoint GET /api/settings: in OpenAPI ok
- endpoint PUT /api/settings: in OpenAPI ok
- COVERAGE.md: present, 0 incomplete item(s)
- README.md: stale-state markers none

Result: PASS (2026-12-23T02:08:28.347773+00:00)
