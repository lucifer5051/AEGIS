# MCP & External Connectors

SAGE supports generic external **Model Context Protocol (MCP)** stdio servers using a pure Python stdlib JSON-RPC 2.0 client (`src/mcp/client.py`), a strict config registry (`src/mcp/registry.py`), and a TrustCore-gated broker bridge (`src/mcp/toolbridge.py`).

## Configuration & Whitelist Model

Servers are loaded from `config/mcp_servers.example.json` (project defaults, `enabled: false` by default) and optionally overridden by `%USERPROFILE%\.aegis\mcp_servers.json`.

- **Fail-closed defaults**: `enabled` defaults to `false`; an empty `tools_allow` exposes **zero** tools.
- **No shell wrappers**: `cmd.exe`, `powershell`, `pwsh`, `bash`, `sh`, `wscript`, `cscript`, `mshta` are rejected at config validation time.
- **Path containment**: relative server commands cannot contain `..` or escape the project root / `%USERPROFILE%\.aegis`.
- **Environment scrubbing**: child processes receive only `PATH`, `SystemRoot`, `TEMP`, `TMP`, plus variables explicitly listed in `env_allow`.
- **Framing & process caps**: 1 MB max JSON-RPC line, 20 KB tool output cap, bounded stderr buffer (100 lines), and at most 3 automatic restarts on crash.

## TrustCore Risk Rules

Every exposed tool is registered on `ToolBroker` as `mcp.<server>.<tool>` and governed by `compute_mcp_tool_risk`:

1. **Default `HIGH`**: every MCP tool starts at `ActionRisk.HIGH` (requires approval in `SUPERVISED` tier).
2. **Explicit `tools_allow` overrides**: `risk_overrides` may set `LOW` or `MEDIUM` **only** for tools explicitly listed in `tools_allow`.
3. **Annotations cannot lower risk**: `readOnlyHint: true` never reduces risk below `HIGH` unless `risk_overrides` explicitly permits it; `destructiveHint: true` always raises risk to `CRITICAL`.
4. **Untrusted data wrapping**: tool responses are redacted for secrets, capped to 2,000 chars for the planner, and wrapped in `{"content": ..., "untrusted_data": true, "source": "mcp.<server>.<tool>"}`.

## Local Demo Server

`examples/mcp_demo_server/server.py` is a pure-stdlib stdio MCP server exposing `notes_add`, `notes_list`, `notes_read`, `clock_now`, and `calc` (safe `ast`-based arithmetic).

Verify your local setup anytime with:

```powershell
python -m src.cli doctor
```
