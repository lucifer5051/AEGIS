# SAGE Web Workstation — Build Plan

## Goal and users

Replace the PySide6 desktop window with a local web application (`http://127.0.0.1:<port>`) that is the
primary SAGE experience. One user: the machine's owner, on Windows, talking to SAGE daily. "Working"
means: launch `SAGE.exe`, the browser opens, a real Qwen answer streams into the conversation, the
message is still there after restart, a file task produces a real artifact, and a permission-gated
action stops at an approval card until it is approved.

## Design brief

- **Who**: one power user on their own Windows laptop, long sessions, real tasks.
- **Job of each screen**: the conversation is the product; every other screen answers one question
  (what can SAGE do, what is it running, what did it produce, what is waiting on me).
- **Mood**: quiet, editorial, precise.
- **Direction**: *Conversation Atelier* — near-black `#101216` canvas, warm off-white text, one
  chartreuse accent `#C8F065`, serif display face, 68-character message column, tool detail folded away.
- **Memorable**: the message column reads like a working document, and the inspector only exists while
  something is actually running.

## Scope

In scope: FastAPI API over the existing subsystems; React/TS/Vite frontend; sessions + streaming chat;
agents, skills, models, workflows, tasks, artifacts, schedules, memory, capabilities, proposals,
setup, settings; SSE live activity; PyInstaller `SAGE.exe` launcher + `build_windows.bat`; backend API
tests; README.

Out of scope for this run: rewriting any SAGE intelligence (brain, planner, supervisor, gateway, trust
core, memory, tools stay as they are); new model providers; mobile app; cloud deployment.

## Architecture

| Layer | Choice | Why |
|---|---|---|
| API | FastAPI (already a dependency, `src/ui/server.py`) | reuse the existing local API, no second engine |
| Frontend | React 18 + TypeScript + Vite, `web/` | asked for; Vite gives a static bundle FastAPI can serve |
| State | Zustand stores + typed fetch client | small, no provider tree, survives streaming re-renders |
| Persistence | existing SQLite via `AgentRegistry` (sessions/messages), `StateStore` (tasks), memory store | real store already wired to the chat pipeline |
| Streaming | SSE (`text/event-stream`) over `POST /api/chat/stream` | works through the local proxy, simpler than WS for tokens |
| Live activity | existing `EventBus` → `GET /api/events` (SSE) | already implemented and tested |
| Auth | 128-bit session token minted per launch; `X-SAGE-Token` header; `?token=` for SSE only | external pages cannot read the header, so no CSRF surface |
| Packaging | PyInstaller onedir (`dist/SAGE/SAGE.exe`) that starts uvicorn in-process and opens the browser | no Node or terminal needed at run time |

Data model used by the UI (all pre-existing tables): `agent_sessions`, `session_messages`,
`tasks`/`task_steps`, `approval_requests`, memory records. No new tables are added.

API surface (all under `X-SAGE-Token`): `/api/status`, `/api/sessions`, `/api/chat`, `/api/chat/stream`,
`/api/models`, `/api/agents`, `/api/skills`, `/api/workflows`, `/api/tasks`, `/api/artifacts`,
`/api/schedules`, `/api/memory`, `/api/capabilities`, `/api/approvals`, `/api/settings`, `/api/events`.

Ownership of rules: Trust Core and the approval store stay the only authority that can permit a tool;
the frontend only renders what the backend returns. Model status is whatever discovery reports, never
what a dropdown says.

## Risks and assumptions

- Ollama may be down: every screen must state that honestly instead of faking "online".
- `src/ui/desktop/service.py` `refresh_artifacts()` returns three hardcoded dictionaries — the new
  Artifacts view reads real files from `<SAGE_HOME>/artifacts` instead.
- The Qwen model is a separate runtime prerequisite; the launcher never downloads it silently.
- PySide6 is not installed in the venv, so the old desktop UI is preserved in source but not run here.

## Phase 1: API layer and the conversation surface

Status: implemented; `pytest tests/test_web_api.py` and the component suite pass.

- [x] React/Vite app, design tokens and shell (sidebar, topbar, status rail)
- [x] FastAPI: sessions, chat + chat/stream, status, models, agents, capabilities, approvals, tasks
- [x] Conversation view: markdown, code blocks, tool cards, composer, stop, empty/error states
- [x] Backend tests for the new endpoints; a message survives a teardown and reopen from SQLite

## Phase 2: Every subsystem, wired

Status: all thirteen views read live endpoints; the shell was checked in a browser at phone and
desktop widths, with no overflow, console errors or failed requests.

- [x] Skills, Workflows, Artifacts, Schedules, Memory, Proposals, Setup, Settings views on real endpoints
- [x] Contextual inspector drawer driven by live EventBus activity
- [x] Light theme, reduced-motion, keyboard focus, 390/768/1280/1920 layouts — checked in a browser at
      390×844 and 1280×900: no overflow, no console or page errors, no failed requests. 768 and 1920
      are covered by the same breakpoints but were not measured separately.

## Phase 3: Packaging

- [x] `src/launcher.py`: dependency checks, single-instance lock, free port, Ollama detect/start,
      model presence check with an approval prompt before any download, backend health wait, browser
      open, `--stop` over a loopback control socket
- [x] `build_windows.bat` + `SAGE.spec` → `dist/SAGE/SAGE.exe`; logs in `%LOCALAPPDATA%/SAGE/logs`

## Phase 4: Verification

- [ ] Playwright E2E: launch, conversation, file task, approval, restart persistence
- [ ] Screenshots at 390×844, 768×1024, 1280×720, 1366×768, 1920×1080 with overflow/console checks
- [x] README + docs/WEB_UI.md + CHANGELOG
