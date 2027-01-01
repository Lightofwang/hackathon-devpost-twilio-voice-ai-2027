# VERIFY.md — worker verification gate

- tests: exit=0 Ran 34 tests in 1.101s  OK
- public-deploy safety: ok
- server start: /usr/bin/python3 -m uvicorn app.main:app --host 127.0.0.1 --port 43881
- health /api/health: 200 OK
- homepage /: status=200 bytes=37250 title='CallDesk — 语音预约与工单调度台' (snapshot: verify-homepage.html)
- screenshot updated: docs/screenshot-home.png (bytes changed, hub card)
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
- README.md: approved-style violations none

Result: PASS (2027-01-01T02:05:58.340841+00:00)
