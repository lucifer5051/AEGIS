# Feature status — every page and button

Checked against the running app on 2026-12-12: the Python API was called over HTTP
with the session token and each endpoint answered `200`; button targets were
checked against the route list. Anything reading "empty" has no data yet, which is
not the same as broken.

## Pages (sidebar)

| Page | Status | Evidence |
| --- | --- | --- |
| Chat (home) | WORKS | `/api/chat/stream`, per-session history and cancel; covered by `web/src/store/appStore.test.ts` and `tests/test_web_api.py` |
| Workflows | WORKS (empty) | `/api/workflows` → `200`, delegation engine available, no recorded runs |
| Tasks | WORKS | `/api/tasks/recent` → `200` with records |
| Artifacts | WORKS (empty) | `/api/artifacts` → `200`, no files produced yet |
| Schedules | WORKS | `/api/schedules` → `200` with scheduler state |
| Memory | WORKS | `/api/memory` read and write |
| Capabilities | WORKS | `/api/capabilities` → 27 tools; MCP section now states each server's real state and marks demo servers |
| Connections | WORKS | `/api/connections/whatsapp` reports real bridge/runtime state; no fake "connected" |
| Proposals | WORKS | `/api/approvals` plus approve/reject; covered by `tests/test_web_api.py` |
| Setup | WORKS | `/api/setup` returns five live checks |
| Settings | WORKS | `GET`/`PUT /api/settings` |
| Agents | WORKS | `/api/agents` → `200` |
| Skills | WORKS | `/api/skills` → `200` |
| Models | WORKS | `/api/models` → `200` |

## Buttons

| Button | Where | Status |
| --- | --- | --- |
| New chat | Sidebar | WORKS — creates a real session (`POST /api/sessions`) |
| Send | Chat composer | WORKS — streams the answer into the starting session |
| Stop | Chat composer | WORKS — `POST /api/chat/{id}/cancel` |
| Approve / Reject | Proposals, chat approval card | WORKS — resume / discard the pending step |
| Re-run checks | Setup | WORKS — reloads `/api/setup` |
| Save configuration / Revert edits | Settings | WORKS — `PUT /api/settings` |
| Write memory | Memory | WORKS — `POST /api/memory` |
| Reveal artifact | Artifacts | WORKS — `POST /api/artifacts/reveal` |
| Cancel task | Tasks | WORKS — `POST /api/task/{id}/cancel` |
| Connect / show QR | Connections | WORKS — starts the existing CLI runtime and shows the code it prints |
| Disconnect | Connections | WORKS — stops that runtime |
| Turn simulation on/off | Connections | WORKS — persisted; page states it is simulation |

## Not implemented / not available on this machine

| Item | State |
| --- | --- |
| Live WhatsApp messages inside the chat UI | NOT IMPLEMENTED — received messages surface as approval requests, there is no message viewer |
| `windows-mcp` desktop server | NOT INSTALLED — desktop tools use SAGE's own Windows adapter; Capabilities lists no MCP server for it |
| Demo MCP server (`notes`, `clock`, `calc`) | SAMPLE — labelled "demo server — sample tools, not a real integration" in the UI |
| Cloud model keys | NOT CONFIGURED (optional) — Setup reports it as `info` |
