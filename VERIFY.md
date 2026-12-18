# VERIFY.md — worker verification gate

- tests: exit=0 Ran 19 tests in 0.379s  OK
- server start: /usr/bin/python3 -m uvicorn app.main:app --host 127.0.0.1 --port 49375
- health /api/health: 200 OK
- homepage /: status=200 bytes=15446 title='CallDesk — 语音预约与工单调度台' (snapshot: verify-homepage.html)
- screenshot: skipped (no headless browser on this machine)
- endpoint POST /api/calls/outbound: 422 ok
- endpoint GET /api/health: 200 ok
- endpoint POST /api/calls/simulate: 422 ok
- endpoint GET /api/calls: 200 ok
- endpoint GET /api/calls/{call_id}: 400 ok
- endpoint GET /api/appointments: 200 ok
- endpoint POST /api/appointments: 422 ok
- endpoint PATCH /api/appointments/{id}: 400 ok
- endpoint DELETE /api/appointments/{id}: 400 ok
- endpoint GET /api/availability: 422 ok
- endpoint GET /api/tickets/{ticket_id}: 400 ok
- endpoint GET /api/settings: 200 ok
- endpoint PUT /api/settings: 200 ok
- COVERAGE.md: present, 0 incomplete item(s)

Result: PASS (2026-12-18T07:02:15.213956+00:00)
