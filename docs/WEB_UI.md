# SAGE Web Workstation

The primary SAGE interface: a local web application served by the existing FastAPI process on
`127.0.0.1`, built with React 18, TypeScript and Vite.

## Run it

| What | Command |
|---|---|
| Everything, browser opens when ready | `python -m src.launcher` |
| Backend only (prints URL) | `python -m src.launcher --no-browser` |
| Frontend with hot reload | `cd web && npm run dev` (proxied to the backend port) |
| Packaged app | `build_windows.bat` → `dist\SAGE\SAGE.exe` |
| Stop the packaged app | `dist\SAGE\SAGE.exe --stop` |

The launcher picks a free loopback port, starts Ollama only if it is installed and idle (and stops it
again only when it started it), checks for the configured model and asks before downloading anything,
waits for `/api/status` to answer, then opens the browser. A second launch focuses the existing
instance through the lock file in `%LOCALAPPDATA%\SAGE`.

## Design system

One token file, `web/src/styles/tokens.css` — "Conversation Atelier": near-black `#101216` canvas,
warm ink `#E8E6E1`, chartreuse accent `#C8F065`, serif display face, 10px radii, a 4px spacing scale,
and a light theme with the same token names. Components live in `web/src/components/` and are styled
from those tokens; no page carries its own palette.

- 68-character message column, tool detail folded into expandable cards
- Sidebar collapses to an icon rail, then a drawer below 900px
- Inspector appears only while a task runs or an approval waits, and can be dismissed
- Focus-visible rings on every control, `prefers-reduced-motion` honoured in `app.css`

## States

Every screen renders loading (skeleton), empty (endpoint said "nothing yet", with the reason), error
(with retry) and success states; `ErrorState` and `EmptyState` in `web/src/components/ui.tsx` are the
only implementations, so the conversation cannot show one style and the artifacts list another.

## Security

- Bind is fixed to `127.0.0.1`; a foreign `Origin` header is refused with 403.
- Every `/api/*` call needs `X-SAGE-Token`, minted per launch and injected into the served page.
- Approvals are decided by `ApprovalStore` only; the frontend renders and requests, never authorises.
- The UI never reports a tool as successful from local state — results come from the backend.

## Checks

```powershell
pytest tests/test_web_api.py tests/test_launcher.py -q   # API + launcher helpers
cd web && npm test                                       # component tests (Vitest)
cd web && npm run build                                  # tsc --noEmit + vite build
```

A fresh checkout has no `web/dist` (it is gitignored). Build it once with `cd web; npm install;
npm run build` — `Launch_SAGE.bat` does the same automatically before it starts the server.

End-to-end against a running instance (values are in `%LOCALAPPDATA%\SAGE\sage.lock`):

```powershell
cd web
$env:SAGE_E2E_URL="http://127.0.0.1:<port>"; $env:SAGE_E2E_TOKEN="<token>"
npm run e2e
```

The suite runs a desktop and a phone project: workspace loads with no overflow or console errors,
a plain question is answered in conversation rather than becoming an approval-gated task, the
composer respects Enter/Shift+Enter, and on phone widths navigation lives in a drawer while the
composer stays on screen.
