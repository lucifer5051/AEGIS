# Connectors Setup (Google Workspace & Official MCP Servers)

All external MCP connectors in `config/mcp_servers.example.json` are **disabled by default** (`"enabled": false`). Do not commit OAuth secrets, `client_secret.json`, tokens, or `.env` files to Git.

## 1. Install `workspace-mcp` in its own virtualenv (recommended)

```powershell
python -m venv $HOME\.aegis\venvs\workspace-mcp
$HOME\.aegis\venvs\workspace-mcp\Scripts\pip install workspace-mcp
```

SAGE's MCP registry rejects shell wrappers (`cmd.exe`, `powershell.exe`, `bash`, etc.). Point `"command"` directly at either `uvx` or `$HOME\.aegis\venvs\workspace-mcp\Scripts\workspace-mcp.exe` (or `python.exe` with `["-m", "workspace_mcp", "--read-only"]`).

## 2. Create Google Cloud OAuth credentials (you do this yourself)

1. Open Google Cloud Console → create or select a project.
2. Enable only the APIs you need: **Gmail API**, **Google Calendar API**, **Google Drive API**, **Google Docs API**, **Google Sheets API**.
3. Configure **OAuth consent screen** (External → Testing, add your own Google account as a Test user).
4. Create **Credentials → Create Credentials → OAuth client ID → Desktop app**.
5. Download the JSON file and save it **outside this repository** at:
   `%USERPROFILE%\.aegis\secrets\client_secret.json`
6. Never paste the client secret or tokens into chat or commit them to Git.

## 3. Enable in `%USERPROFILE%\.aegis\mcp_servers.json`

Copy only the server entry you want into `%USERPROFILE%\.aegis\mcp_servers.json`, set `"enabled": true`, and keep `"--read-only"` until you explicitly want draft/write actions.

SAGE enforces:
- Read tools → `LOW` risk
- Create/update tools → `MEDIUM` risk
- `send`, `share`, `delete`, `trash`, `remove`, `permission`, `purge` → **always `CRITICAL`** (requires explicit approval at every permission level, never "Always allow")
- All tool responses are wrapped as `untrusted_data: true`

## 4. `.gitignore` protections

Verify these patterns stay ignored:
- `.env`, `.env.*`
- `client_secret.json`, `*oauth*.json`, `*token*.json`
- `*.db`, `*.db-wal`, `*.db-shm`
- `*.pdf` (generated outputs)

## 5. How to revoke access

1. Open https://myaccount.google.com/permissions and remove your Desktop OAuth app.
2. Delete local cached tokens and `%USERPROFILE%\.aegis\secrets\client_secret.json`.
3. Set `"enabled": false` in `%USERPROFILE%\.aegis\mcp_servers.json`.

## 6. Official reference servers (optional, MIT)

Configured in `config/mcp_servers.example.json` (all disabled by default):
- `filesystem` — scoped to the SAGE workspace (`.`)
- `fetch` — web fetch via `uvx mcp-server-fetch`
- `memory` — local knowledge graph memory
- `time` — timezone/time queries

Archived reference servers (Google Drive, GitHub, Slack) are **intentionally excluded**.

> **Status**: Live Gmail / Google Workspace OAuth is **UNVERIFIED** until you supply your own `client_secret.json` and run a live read-only test.
