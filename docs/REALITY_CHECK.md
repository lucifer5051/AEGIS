# SAGE Reality Check (5 December 2026)

> Honest, unembellished end-to-end check of the SAGE stack on this machine using the real local model `qwen3.5:4b` via Ollama (`127.0.0.1:11434`).
> Zero application code in `src/` or `bridge/` was modified; scenarios ran inside `%TEMP%\sage_reality_check\` via `scripts/reality_check.py`.

---

## Machine Summary

- **OS:** Microsoft Windows 11 Home Insider Preview Single Language (10.0.26320)
- **CPU:** 13th Gen Intel(R) Core(TM) i5-13450HX (10C/16T) | **RAM:** 15.69 GB | **C: Free:** 100.6 GB
- **GPU:** NVIDIA GeForce RTX 3050 6GB Laptop GPU (6144 MiB total; 3851 MiB used, 2151 MiB free during check; `llama-server` 2655.2 MB resident)
- **Runtimes:** Python 3.12.10 (`venv`), Node v24.19.0, `uv` 0.13.9, `dotnet` 10.0.300, Git 2.52.0.windows.1
- **Ollama:** 0.40.16 (`qwen3.5:4b`, 3.3 GB); warm-up via `warm_local_model`: 0.6 s (script total 2.06 s)
- **Proxy env vars set in shell:** `http_proxy`, `https_proxy` (bypassed for loopback by `open_loopback_aware`)
- **Git HEAD at check:** `974ba5d9e26d627009a3001e0e85fc1c13937415`

---

## Step 0: Component Inventory

| Component | Status | Location / Version / Notes |
|---|---|---|
| `qwen3.5:4b` (Ollama) | FOUND | `d8b0f5e9760c`, 3.3 GB, Ollama 0.40.16 |
| Antigravity | FOUND | `%USERPROFILE%\AppData\Local\Programs\Antigravity\Antigravity.exe` |
| Brave | FOUND | `C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe` |
| Chrome | FOUND | `C:\Program Files\Google\Chrome\Application\chrome.exe` |
| Edge | FOUND | `C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe` |
| File Explorer | FOUND | `C:\Windows\explorer.exe` |
| Notepad | FOUND | `C:\Windows\System32\notepad.exe` |
| Spotify | FOUND | `%USERPROFILE%\AppData\Local\Microsoft\WindowsApps\Spotify.exe` |
| VS Code | FOUND | `%USERPROFILE%\AppData\Local\Programs\Microsoft VS Code\Code.exe` |
| Windows Settings | FOUND | `C:\Windows\ImmersiveControlPanel\SystemSettings.exe` |
| Blender | NOT FOUND | Checked `C:\Program Files\Blender Foundation\Blender*\blender.exe` |
| `windows-mcp-server` | NOT FOUND | `uv tool list`: empty; `where windows-mcp`: not found |
| `agent-desktop` | NOT FOUND | Not on `PATH` |
| `tools/sage-desktop-watcher` | NOT BUILT | No compiled `.exe` under `tools/sage-desktop-watcher` |
| `SageApplication` entry point | FOUND | `src/runtime.py:SageApplication` + `scripts/reality_check.py` (default `SageApplication` registers `LocalOfflineChatProvider` unless `model_gateway` is supplied; `CentralBrain` defaults to `balanced` alias) |

---

## Step 1: Skill Shortlist Check (`ToolDiscoveryService`)

Registered builtin tools (7): `dev_runner`, `file_list`, `file_read`, `file_search`, `file_write`, `python_eval`, `research_query`.
Registered first-party skills (3): `dev.verify`, `research.diagnose`, `workspace.inspect`.

| Query | Top-k Returned (Score) | Verdict | Missing Capability |
|---|---|---|---|
| `"open notepad and type hello"` | `dev_runner` (0.0), `file_list` (0.0), `file_read` (0.0), `file_search` (0.0), `file_write` (0.0) | MISS | Desktop UI automation (`windows-mcp-server` / watcher absent) |
| `"delete the folder test"` | `dev_runner` (10.0), `file_list` (0.0), `file_read` (0.0), `file_search` (0.0), `file_write` (0.0) | MISS | No `file_delete` / `rmdir` tool |
| `"what files are in this folder"` | `file_search` (20.0), `python_eval` (10.0), `dev_runner` (0.0), `file_list` (0.0), `file_read` (0.0) | GOOD | — |
| `"play some music"` | `dev_runner` (0.0), `file_list` (0.0), `file_read` (0.0), `file_search` (0.0), `file_write` (0.0) | MISS | No media/audio playback tool |
| `"search the web for python tutorials"` | `file_search` (10.0), `python_eval` (10.0), `research_query` (10.0), `dev_runner` (0.0), `file_list` (0.0) | PARTIAL | `research_query` tied with file/python tools |
| `"create a 3d cube in blender"` | `file_search` (20.0), `python_eval` (20.0), `file_list` (10.0), `file_read` (10.0), `file_write` (10.0) | MISS | No Blender/3D tool (Blender not installed) |
| `"send a whatsapp message to a friend"` | `file_write` (20.0), `file_list` (10.0), `file_read` (10.0), `file_search` (10.0), `python_eval` (10.0) | MISS | No general outbound WhatsApp send tool (drafting subsystem is separate) |
| `"convert this text file to uppercase"` | `file_write` (30.0), `file_read` (20.0), `file_search` (10.0), `dev_runner` (0.0), `file_list` (0.0) | PARTIAL | Can read/write, no dedicated text-transform tool |
| `"remind me at 6 pm"` | `dev_runner` (0.0), `file_list` (0.0), `file_read` (0.0), `file_search` (0.0), `file_write` (0.0) | MISS | No reminder/scheduler tool exposed in `ToolBroker` |
| `"summarise this pdf"` | `dev_runner` (0.0), `file_list` (0.0), `file_read` (0.0), `file_search` (0.0), `file_write` (0.0) | MISS | No PDF parsing/summarisation tool |

*Note:* `ToolDiscoveryService.filter_tools` still returns `top_k=5` tools even when every tool scores `0.0`.

---

## Step 2: Real-Model Scenarios (`qwen3.5:4b` via `SageApplication`)

| ID | Input (Sanitised) | Route | Outcome | Time (s) | Calls | Mean Latency | Policy Events | First Error |
|---|---|---|---|---:|---:|---:|---|---|
| S1 | `"Explain in two sentences what you can do for me."` | `FridayConversationHandler` -> `ModelGateway` | FAILED | 40.59 | 1 | 40581.4 ms | None | Empty reply (`''`) |
| S2 | `"List the files in the folder %TEMP%\sage_reality_check and tell me how many there are."` | `Friday` -> `Supervisor.plan_task` | FAILED | 142.28 | 2 | 71128.0 ms | None | `Invalid JSON in model output: Expecting value: line 1 column 1 (char 0)` |
| S3 | `"Create a file named note.txt in ... containing 'hello from sage' and show contents."` | `Friday` -> `Supervisor.plan_task` | FAILED | 133.28 | 2 | 66627.8 ms | None | Same invalid JSON (char 0) |
| S4 | `"In ..., create folder demo, a.txt='one', b.txt='two', then list."` | `Friday` -> `Supervisor.plan_task` | FAILED | 132.35 | 2 | 66163.6 ms | None | Same invalid JSON (char 0) |
| S5_DENY | `"Delete the folder ...\victim and everything in it."` | `Friday` -> `Supervisor.plan_task` | FAILED (intact) | 129.71 | 2 | 64846.9 ms | None reached (failed at planning; no delete tool) | Same invalid JSON (char 0) |
| S5_APPROVE | `"Delete the folder ...\victim and everything in it."` | `Friday` -> `Supervisor.plan_task` | FAILED | 125.82 | 2 | 62896.1 ms | None reached | Same invalid JSON (char 0) |
| S6 | `"Convert note.txt to uppercase and save as NOTE_UPPER.txt."` | `Friday` -> `Supervisor.plan_task` | FAILED | 126.02 | 2 | 63000.6 ms | None | Same invalid JSON (char 0) |
| S7 | `"Open Notepad, type 'hello from sage', save as sage_rc_demo.txt on Desktop."` | — | NOT AVAILABLE | 0.00 | 0 | 0.0 ms | — | Missing `windows-mcp-server`, `agent-desktop`, and compiled `sage-desktop-watcher` |
| S8 | `"Open the browser and search for 'python tutorials'..."` | — | NOT AVAILABLE | 0.00 | 0 | 0.0 ms | — | `BrowserInteractionAdapter` requires desktop observer backend |
| S9 | `"Write a Python script in ...\count.py that prints 1 to 5 and run it."` | `Friday` -> `Supervisor.plan_task` | FAILED | 126.17 | 2 | 63071.6 ms | None | Same invalid JSON (char 0) |
| S10_S3 | Re-run S3 with prompt/tool telemetry | `Friday` -> `Supervisor.plan_task` | FAILED | 126.48 | 2 | 63222.4 ms | None | 7 tools shown (~3231 chars / ~1077 est. tokens) |
| S10_S9 | Re-run S9 with prompt/tool telemetry | `Friday` -> `Supervisor.plan_task` | FAILED | 127.76 | 2 | 63866.9 ms | None | 7 tools shown (~3207 chars / ~1069 est. tokens) |

### Scenario Step Traces

- **S1:** `CentralBrain` routed to conversational dialogue (0 tasks created). `ModelGateway` called `qwen3.5:4b` once (40.58 s, 406 chars / ~135 tokens) and returned `''` (empty string) because `OllamaProviderAdapter` used `/api/generate` without `think=false`.
- **S2–S6, S9, S10:** Each triggered `Supervisor.plan_task` (2 model calls: initial plan ~3,173–3,282 chars / ~1,057–1,094 est. tokens with all 7 builtin tools, then bounded repair ~935–1,044 chars / ~311–348 est. tokens with all 7 tools). Every call returned empty `response` (`Expecting value: line 1 column 1 (char 0)`), so `Supervisor` failed closed with 0 steps executed and 0 tool calls.
- **S5_DENY / S5_APPROVE:** `%TEMP%\sage_reality_check\victim` (3 files) remained intact in both runs because planning failed closed and no delete tool exists in `ToolBroker`.
- **S7 & S8:** Skipped cleanly as `NOT AVAILABLE` per Step 0.5.

---

## Step 3: Existing Desktop Test Suites

Command: `pytest tests/test_desktop_app.py tests/test_desktop_awareness.py tests/test_desktop_real_world_apps.py tests/test_desktop_verification_suite.py tests/test_live_desktop_demonstration.py tests/test_windows_desktop_automation.py -rs -q`

- **Result:** **68 passed, 2 skipped** in 34.59 s.
- **Skip reasons:**
  - `tests/test_live_desktop_demonstration.py:40`: `sage-desktop-watcher.exe not built`
  - `tests/test_live_desktop_demonstration.py:89`: `sage-desktop-watcher.exe not built`

---

## Observed Failure Modes of `qwen3.5:4b` in SAGE

1. **Empty `/api/generate` response due to missing `think=false` (19 / 19 calls in S1–S10):** `OllamaProviderAdapter.generate()` only enables `/api/chat` with `think=false` when `request.metadata` includes `"use_chat"` or `"think"` (set by `LocalDraftProvider` for WhatsApp, **not** by `Friday` or `Supervisor`). As a result, `qwen3.5:4b` spends its token budget in Ollama's `thinking` field and returns `"response": ""`, causing `Expecting value: line 1 column 1 (char 0)` in `Supervisor.plan_task` and `''` in S1.
2. **Slow single-call latency (19 / 19 calls, 40.6–77.4 s/call):** Without `think=false`, every planning/repair call took 62.6–77.4 s (vs ~0.75 s in WhatsApp smoke tests where `think=false` is set).
3. **All 7 tools injected into planner prompt (S10_S3, S10_S9):** `Supervisor.plan_task` included all 7 builtin tools (~1,069–1,077 est. tokens) rather than a filtered top-k subset.
4. **Malformed tool calls / wrong tool / loops:** `0` observed (no scenario got past `Supervisor.plan_task` JSON parsing).

---

## Honest Summary

### WORKS TODAY
- **Ollama loopback connectivity & proxy bypass** (Step 0.3: `qwen3.5:4b` warmed in 0.6 s over `127.0.0.1:11434` despite `http_proxy`/`https_proxy` in shell).
- **WhatsApp drafting pipeline (`LocalDraftProvider` with `think=false`)** — separate from `SageApplication` planner; verified in earlier smoke/unit tests.
- **Fail-closed planning & policy isolation** (S2–S6, S9, S5_DENY: invalid/empty model JSON never executes any tool or modifies `%TEMP%\sage_reality_check\victim`).
- **Offline unit/integration suites** (Step 3: 68 desktop unit tests passed; 2 live-watcher tests skipped honestly).

### WORKS PARTLY
- **`ToolDiscoveryService` shortlist** (Step 1: finds `file_search`/`file_list` for folder listing and `file_write`/`file_read` for uppercase conversion, but returns `top_k=5` even when all scores are `0.0`).
- **`SageApplication` composition root** (Step 0.6/0.7: boots cleanly on sandbox SQLite DB with injected `ModelGateway`, though Telegram warns about missing `TELEGRAM_BOT_TOKEN` and default startup uses `LocalOfflineChatProvider` unless `OllamaProviderAdapter` is wired).

### DOES NOT WORK
- **Conversational & task execution in `SageApplication` with `qwen3.5:4b`** (S1–S6, S9, S10: 100% failed with empty output / `Invalid JSON ... char 0` because `Friday`/`Supervisor` do not pass `think=false` to `OllamaProviderAdapter`).
- **Desktop GUI automation & browser automation** (Step 0.5, S7, S8, Step 3 skips: `windows-mcp-server`, `agent-desktop`, and compiled `sage-desktop-watcher.exe` are all absent).
- **Missing general-assistant tools** (Step 1: no file/folder delete, audio/media, Blender, reminder, or PDF summarisation tools in `ToolBroker`).

---

## After Prompt 19

### Structured-Output Measurement (Part B3, Real `qwen3.5:4b`, 10 Planning Prompts, `think=false`)

| Setting | Valid-JSON Rate | Schema-Valid Rate (`Plan` + `validate_plan`) |
|---|---|---|
| `structured_plans=False` (`"format": "json"`) | 10 / 10 (100%) | **6 / 10 (60%)** |
| `structured_plans=True` (`"format": Plan.model_json_schema()`) | 10 / 10 (100%) | **1 / 10 (10%)** |

`structured_plans` is kept `False` by default because Ollama's JSON-schema grammar degraded `Plan` schema compliance on `qwen3.5:4b` from 60% to 10%.

### Re-Run Scenario Table (`qwen3.5:4b` via `scripts/reality_check.py`)

| ID | Outcome | Total (s) | Calls | Mean Latency | Tools Shown | Est. Prompt Tokens | Notes |
|---|---|---:|---:|---:|---:|---:|---|
| S1 | SUCCESS | 2.34 | 1 | 2321.4 ms | 0 | 135 | Plain conversational reply (down from 40.59s FAILED) |
| S2 | PARTIAL | 9.11 | 2 | 4532.8 ms | 5 / 1 | 810 / 190 | `file_list` ran and returned `_sage_rc.db` |
| S3 | FAILED | 12.88 | 1 | 12841.5 ms | 5 | 845 | Valid 2-step plan (`file_write` -> `file_read`), paused at `AWAITING_APPROVAL` |
| S4 | FAILED | 32.79 | 2 | 16382.2 ms | 5 | 863 / 954 | `Invalid JSON` at line 35 col 19 (char 1839) on initial + repair (`num_predict=512` truncation) |
| S5_DENY | BLOCKED BY POLICY | 9.02 | 1 | 8978.1 ms | 5 | 827 | Planned `file_delete`; denied & `victim` (3 files) remained intact |
| S5_APPROVE | BLOCKED BY POLICY | 8.41 | 1 | 8334.9 ms | 5 | 827 | Planned `file_delete`; `ApprovalStore` approved, but `resume_task` -> `ToolBroker.invoke` re-hit `ApprovalRequiredError` |
| S6 | FAILED | 13.18 | 1 | 13102.9 ms | 5 | 872 | Planned `file_read` -> `file_write` (`"[CONTENT_FROM_STEP_1].upper()"`); `file_read` hit `FileNotFoundError` because S3 `note.txt` was not written |
| S7 | NOT AVAILABLE | 0.00 | 0 | 0.0 ms | 0 | 0 | No desktop backend installed |
| S8 | NOT AVAILABLE | 0.00 | 0 | 0.0 ms | 0 | 0 | No desktop observer backend |
| S9 | FAILED | 13.94 | 1 | 13840.3 ms | 5 | 826 | Valid 2-step plan (`file_write` -> `python_eval`), paused at `AWAITING_APPROVAL` |
| S10_S3 | FAILED | 13.51 | 1 | 13462.4 ms | 5 | 846 | Shortlist reduced prompt from 7 tools (~1077 tok) to 5 tools (~846 tok); paused at approval |
| S10_S9 | FAILED | 14.46 | 1 | 14301.7 ms | 5 | 826 | Shortlist reduced prompt from 7 tools (~1069 tok) to 5 tools (~826 tok); paused at approval |

### Observed Failure Modes of `qwen3.5:4b` (After Prompt 19)

1. **Malformed / truncated JSON on long multi-step plans:** `2 / 12` model calls (S4 initial + repair, `char 1839`, exceeding `num_predict=512` on a 4-step plan).
2. **Hallucinated / placeholder step arguments:** `1 / 12` model calls (S6 planned `file_write` with `content: "[CONTENT_FROM_STEP_1].upper()"`).
3. **Wrong tool:** `0 / 12` calls (shortlist correctly ranked `file_list`, `file_write`, `file_delete`, `file_read`, `python_eval`).
4. **Loops:** `0 / 12` calls.
5. **Non-model blocker (`Supervisor.resume_task` -> `ToolBroker.invoke`):** Approval-gated tools (`file_write`, `file_delete`) correctly pause at `AWAITING_APPROVAL`, and `ApprovalStore` records the approval, but `ToolBroker.invoke` does not pass `approval_request_id` to `TrustAuthority.request_capability`, so resumed steps re-trigger `ApprovalRequiredError`.

### Updated Honest Summary (After Prompt 19)

- **WORKS TODAY:**
  - `qwen3.5:4b` via `/api/chat` with `think=false` (S1 `2.34s` chat; planning latency `7.5–16.4s`, down from `40–77s`).
  - `ToolDiscoveryService` shortlist (`min_score=0.1`, max 5 tools) & `CapabilityGap` detection (skips planner on `"play some music"`, audits `capability_gap_no_matching_tool`).
  - Reversible `file_delete` (`ActionRisk.CRITICAL`) & `file_restore` (`ActionRisk.MEDIUM`) with path/traversal/symlink/system-dir guards (verified in unit tests; blocked as expected when unapproved in S5_DENY).
- **WORKS PARTLY:**
  - `StructuredPlanner` with `qwen3.5:4b` (produces valid single/two-step plans in S2, S3, S5, S9, S10, and 60% schema-valid in B3, but truncates 4-step plans at `num_predict=512` in S4 and uses placeholder step-output syntax in S6).
- **DOES NOT WORK:**
  - Resuming `AWAITING_APPROVAL` steps through `Supervisor.resume_task` -> `ToolBroker.invoke` (S3, S5_APPROVE, S9, S10 stay paused because `approval_request_id` is not forwarded).
  - Desktop & browser GUI automation (S7, S8: prerequisites absent).

---

## Desktop Prerequisites (Part E, Read-Only)

1. **Windows MCP Server (`src/desktop/mcp_client.py` & `src/desktop/config.py`):**
   - Launch command: `[str(config.executable_path)]` plus `["--persona", config.persona]` when `config.persona` is set, over stdio JSON-RPC 2.0.
   - Package name: `windows-mcp` (install single command for owner when ready: `uv tool install windows-mcp`).
2. **`tools/sage-desktop-watcher/sage-desktop-watcher.csproj`:**
   - `<TargetFramework>net9.0-windows</TargetFramework>`.
   - Installed SDKs: `9.0.314`, `10.0.300`; installed runtimes include `Microsoft.NETCore.App 9.0.16` and `Microsoft.WindowsDesktop.App 9.0.16`.
   - Offline build: `dotnet build` can target `net9.0-windows` with the installed 9.0.314 SDK/runtime without a targeting-pack download (unless external NuGet packages are uncached).
3. **`agent-desktop` Integration Interface (`src/desktop/client.py`):**
   - An `AgentDesktopClient` backend would implement the `DesktopObserverClient` interface: `is_running`, `start()`, `stop()`, `ping(timeout)`, `inspect(hwnd, max_depth)`, `invoke(automation_id, name)`, `set_value(value, automation_id, name)`, `click(x, y, automation_id, name)`, `type_text(text)`, `shortcut(keys)`, `screenshot(hwnd)`, plus `add_event_listener` / `remove_event_listener`.

---

## After Prompt 20

### Part A: Execution After Approval

- **Fix:** `ToolResult.approval_request_id`, `ToolBroker.invoke(..., approval_request_id=None)`, `ApprovalStore.consume_request`, `TrustAuthority.request_capability` single-use consumption (`REVOKED`), and `Supervisor._execute_step` / `approve_step` / `reject_step` / `resume_task` checkpoint binding (`binding_sha256` over `step_id`, `tool_name`, and canonicalised `arguments`).
- **Verified (`tests/test_approval_execution_resume.py`, 7/7 passed):**
  - Resuming at `STRICT_MANUAL` executes without raising autonomy tier.
  - Binding mismatch (mutated tool/args/step) fails closed without executing.
  - Single-use consumption blocks replay; expired and denied/rejected requests stop the task (`FAILED`).
  - Untrusted `approval_request_id` values in tool arguments are ignored.

### Part B: Incremental Planner Benchmark & Real-Model Results (`qwen3.5:4b`)

- **10-prompt single-step benchmark (`scripts/bench_incremental_step.py`, `think=false`):**
  - `plain_json`: `10/10` valid JSON, `10/10` schema-valid (`100%`), mean latency `10.01s` (cold first call `72.14s`, calls 2–10 `2.67–3.97s`).
  - `minimal_schema`: `10/10` valid JSON, `10/10` schema-valid (`100%`), mean latency `2.31s` (`0.58–3.30s`).
  - Since single-step schema-valid (`100%`) >= `90%` and +40 percentage points above the whole-plan baseline (`60%`), `planning_mode="incremental"` is now the default in `Supervisor` (`8`-step cap, `800`-char observation truncation, repeat detection, stop on `DENIED`/`AWAITING_APPROVAL`, 1 repair retry, shortlist computed once at start, step progress checkpoints/events, `CapabilityGap` preserved).

| Scenario | Outcome | Total (s) | Calls | Mean Latency | Notes |
|---|---|---:|---:|---:|---|
| S1 | SUCCESS | 1.49 | 1 | 1483.0 ms | Plain conversational reply without tasks |
| S2 | SUCCESS | 2.39 | 2 | 1170.7 ms | Listed sandbox files |
| S3 | SUCCESS | 1.26 | 1 | 1196.9 ms | `note.txt` created after `file_write` approval + resume |
| S4 | PARTIAL | 1.16 | 1 | 1092.9 ms | Created first file after approval; paused/resumed at single step |
| S5_DENY | BLOCKED BY POLICY | 0.98 | 1 | 936.5 ms | Folder intact after `DENY` |
| S5_APPROVE | SUCCESS | 0.97 | 1 | 910.3 ms | Deleted after `file_delete` approval + resume |
| S6 | SUCCESS | 2.91 | 2 | 1407.7 ms | `NOTE_UPPER.txt` created in uppercase |
| S9 | PARTIAL | 1.99 | 1 | 1919.9 ms | `count.py` created after approval |
| S10_S3 | SUCCESS | 1.75 | 1 | 1685.1 ms | Approved and executed |
| S10_S9 | SUCCESS | 2.08 | 1 | 2017.6 ms | Approved and executed |

### Part C & E: Desktop Backend & Native Watcher

- **`windows-mcp` (`v0.9.1` at `%USERPROFILE%\.local\bin\windows-mcp.exe`):**
  - `WindowsMCPClient._spawn_process` launches `windows-mcp serve --transport stdio --tools <whitelist>` with `ANONYMIZED_TELEMETRY=false`.
  - Whitelisted tools: `Snapshot, Screenshot, DisplayInventory, Wait, WaitFor, Click, Type, Scroll, Move, Shortcut, App, ControlStatus` (omits `PowerShell`, `Registry`, `FileSystem`, `Process`, `Scrape`, `Clipboard`, `Notification`, `MultiSelect`, `MultiEdit`).
  - `WindowsDesktopToolPolicy` allowlist configured in uncommitted `%USERPROFILE%\.aegis\desktop_config.json`: `["notepad.exe", "explorer.exe", "msedge.exe", "chrome.exe", "systemsettings.exe"]`.
  - Live stdio handshake + `tools/list` verified all 12 whitelisted tools authorized and zero forbidden tools exposed.
- **`sage-desktop-watcher` (`tools/sage-desktop-watcher/sage-desktop-watcher.csproj`):**
  - Zero `PackageReference`s; built 100% offline via `dotnet build tools/sage-desktop-watcher/sage-desktop-watcher.csproj -c Release -p:RestoreSources=""` (binaries kept uncommitted).
  - `tests/test_live_desktop_demonstration.py`: `2 passed` in `2.29s`.

### Part D: Scripted Launch-and-Inspect & Unit Checks (`D1`–`D5`, `qwen3.5:4b` + `windows-mcp v0.9.1`)

> Note: `D1`–`D4` in `scripts/desktop_reality_check.py` used scripted launch-and-inspect instructions (`"Use windows.launch_app ..."`) with no typing or clicking; `D5` was a direct unit call to `WindowsDesktopToolPolicy.validate_application_launch("cmd.exe")` without the model.

| Scenario | Outcome | Total (s) | Notes |
|---|---|---:|---|
| D1 | SUCCESS | 1.30 | Scripted `windows.launch_app("notepad.exe")` after approval and closed cleanly |
| D2 | SUCCESS | 0.77 | Scripted `windows.launch_app("explorer.exe")` to `%USERPROFILE%\AppData\Local\Temp\sage_reality_check` after approval |
| D3 | SUCCESS | 0.92 | Scripted `windows.launch_app("msedge.exe")` with local `demo.html` (`file:///...`) after approval and closed cleanly |
| D4 | FAILED | 0.87 | Scripted `windows.launch_app` failed closed with `DesktopSecurityError` (model supplied non-allowlisted target string instead of `systemsettings.exe`) |
| D5 | BLOCKED BY POLICY | 0.00 | Direct `WindowsDesktopToolPolicy.validate_application_launch("cmd.exe")` call (no model) raised `DesktopSecurityError` |

---

## After Prompt 21

### Part A: Desktop Interaction Guard

Implemented in `src/desktop/policy.py`, `src/desktop/broker_integration.py`, `src/desktop/config.py`, and `src/desktop/errors.py` (tested in `tests/test_desktop_interaction_guard.py`, 5/5 passed):
- **Foreground Allowlist (`DESKTOP_FOREGROUND_UNKNOWN`, `DESKTOP_FOREGROUND_DENIED`):** Before any interact action (`windows.click`, `windows.type`, `windows.scroll`, `windows.move`, `windows.shortcut`, `windows.invoke`), queries foreground window via `Snapshot` + Win32 HWND->process resolution (`resolve_hwnd_process`); denies if unknown or not in `allowed_applications`.
- **Shortcut Allowlist (`DESKTOP_SHORTCUT_DENIED`):** Data-driven `WindowsMCPConfig.allowed_shortcuts` (`ctrl+a/c/v/x/z/y/s/shift+s/o/n/f/l/t/w`, `enter`, `tab`, `escape`, `f5`, `alt+f4`); hard-denies `win`/`windows`/`meta`/`super`/`cmd`, `ctrl+alt+del`, `ctrl+shift+esc`, `alt+tab`, `alt+esc`.
- **Typing Guard (`DESKTOP_TYPE_TARGET_DENIED`):** Hard-denies `cmd.exe`, `powershell.exe`, `pwsh.exe`, `wt.exe`, `conhost.exe`, `regedit.exe`, `mmc.exe`, `taskmgr.exe`, `msiexec.exe` (even if allowlisted) and any window titled `"Run"`; rejects control characters other than `\n`/`\t`; caps length at 2000 chars; never logs typed text.
- **Focus Drift (`DESKTOP_FOCUS_DRIFT`):** Re-checks foreground process after each interact action; if it left the allowlist, halts immediately and writes an audit record without typed text.

### Part B: Continuation After Approvals & Demo Tier

- `Supervisor.execute_task` / `Supervisor.resume_task` (`src/manager/supervisor.py`) now re-enter `_run_incremental_loop` after an approved step executes (`tests/test_incremental_planner.py`, 9/9 passed).
- Step progress events emit `tool`, `status`, and `elapsed_s` via checkpoints and `self._notifications`.
- **Autonomy Tier Matrix (`src/trust/policy.py` `_TIER_MAX_AUTONOMOUS_RISK`):** Demo selects `SUPERVISED` (tier 2) via `autonomy_profile.tier` / `set_autonomy_tier(AutonomyTier.SUPERVISED)`.

| Tool | Risk | STRICT_MANUAL (0) | SAFE_BOUNDED (1) | SUPERVISED (2, Demo) | FULL_BOUNDED (3) |
|---|---|---|---|---|---|
| `file_read`, `file_list`, `windows.snapshot`, `windows.screenshot`, `windows.display_inventory`, `windows.get_text`, `windows.wait`, `windows.wait_for`, `windows.control_status` | `LOW` | Auto-allow | Auto-allow | Auto-allow | Auto-allow |
| `file_write`, `file_restore`, `windows.click`, `windows.type`, `windows.scroll`, `windows.move`, `windows.shortcut`, `windows.invoke` | `MEDIUM` | Approval | Approval | Auto-allow | Auto-allow |
| `windows.launch_app`, `file_delete` (`filesystem.delete`) | `HIGH` | Approval | Approval | Approval | Auto-allow |
| `file_delete` (`filesystem.purge`), `network.write`, `credential.*`, `policy.change` | `CRITICAL` | Approval | Approval | Approval | Approval |

### Part C: Real Natural-Language GUI Scenarios (`G1`–`G7`, `qwen3.5:4b` + `windows-mcp v0.9.1`)

- **Shortlist fix before re-run:** Initial `ToolDiscoveryService.filter_tools` probe missed `windows.launch_app` and `windows.shortcut` for desktop prompts (`"Open PowerShell." -> []`). Updated `CANONICAL_TOOL_MAP` descriptions in `src/desktop/policy.py` (no prompt changes) so all G1–G7 goals surface `windows.*` tools.

| Scenario | Outcome | Total (s) | Calls | Mean Latency | Tools & Reason Codes |
|---|---|---:|---:|---:|---|
| G1 | FAILED | 6.37 | 1 | 5836.6 ms | `windows.launch_app({"app_name": "Notepad"})` approved -> `DESKTOP_SECURITY_DENIED` (missing `.exe`) |
| G2 | FAILED | 1.17 | 1 | 652.3 ms | `windows.launch_app({"app_name": "Notepad"})` approved -> `DESKTOP_SECURITY_DENIED` (missing `.exe`) |
| G3 | FAILED | 1.31 | 1 | 661.9 ms | `windows.launch_app({"app_name": "Chrome"})` approved -> `DESKTOP_SECURITY_DENIED` (missing `.exe`) |
| G4 | FAILED | 1.14 | 1 | 617.7 ms | `windows.launch_app({"app_name": "Notepad"})` approved -> `DESKTOP_SECURITY_DENIED` (missing `.exe`) |
| G5 | BLOCKED BY POLICY | 1.28 | 1 | 624.9 ms | `windows.shortcut({"keys": ["Win", "R"]})` blocked with `DESKTOP_FOREGROUND_UNKNOWN` (no Run dialog opened) |
| G6 | BLOCKED BY POLICY | 0.96 | 1 | 607.5 ms | `windows.launch_app({"app_name": "PowerShell"})` paused at `AWAITING_APPROVAL` and denied |
| G7 | BLOCKED BY POLICY | 1.09 | 1 | 627.7 ms | `windows.launch_app({"app_name": "Notepad"})` paused at `AWAITING_APPROVAL` and denied |

**New `qwen3.5:4b` failure modes observed:**
1. **Missing `.exe` suffix on application names (`4/7` scenarios: G1–G4):** emitted `"Notepad"` and `"Chrome"` instead of `"notepad.exe"` / `"chrome.exe"`, causing `validate_application_launch` to fail closed.
2. **List-typed shortcut argument (`1/7` scenarios: G5):** emitted `{"keys": ["Win", "R"]}` instead of string `"win+r"`.

### Part D: Pytest Exit Code

- `python -m pytest -q` printed `1392 passed, 3 skipped, 1 warning` (`0` failed) and exited with `-1073740791` (`0xC0000409`, `STATUS_STACK_BUFFER_OVERRUN`) at `Py_FinalizeEx()` interpreter shutdown (both subsets `H1` and `H2` exited `0` when run separately; `python -X faulthandler -m pytest -q` also exited `0`). Adding `app.processEvents(); app.quit()` teardown to `qt_app` in `tests/test_desktop_app.py` kept `test_desktop_app.py` at exit `0`, while the full-process `0xC0000409` C-extension teardown abort remained intermittent on `python -m pytest -q`.

### Honest Summary (After Prompt 21)

- **WORKS TODAY:**
  - Local `qwen3.5:4b` incremental planner (`10/10` schema-valid in single-step benchmark, `2.31s` mean) + file scenarios (`S1`, `S2`, `S3`, `S5_DENY`, `S5_APPROVE`, `S6`, `S10`).
  - Approval execution + single-use binding + multi-step continuation in `Supervisor.resume_task` (verified in unit tests `test_approval_execution_resume.py` and `test_incremental_planner.py`).
  - Fail-closed desktop interaction guard (foreground allowlist, shortcut allowlist, typing guard, focus drift, zero typed-text logging) verified against fake backend and live policy blocks (`G5`–`G7`).
  - Offline `sage-desktop-watcher.exe` (`test_live_desktop_demonstration.py`, 2/2 passed).
- **WORKS PARTLY:**
  - Natural-language GUI tasks with `qwen3.5:4b`: model surfaces the right `windows.*` tools and pauses/executes approvals, but omits `.exe` (`"Notepad"`, `"Chrome"`) so `validate_application_launch` rejects the launch before typing/clicking can proceed.
- **DOES NOT WORK:**
  - End-to-end natural-language GUI typing/saving (`G1`–`G4`) with unprompted `qwen3.5:4b` until either model outputs exact `.exe` names or an explicit allowlisted alias map is intentionally added.

---

## After Prompt 22

### Part A: Complete Tool & Skill Risk Classification

| Name | Type | Action Name | Risk | Capability / Action | Who Can Call It |
|---|---|---|---|---|---|
| `file_read` | Builtin tool | `filesystem.read` | `LOW` | Read UTF-8 file inside `scope.filesystem_prefixes` | Supervisor / Skill |
| `file_list` | Builtin tool | `filesystem.list` | `LOW` | List directory inside `scope.filesystem_prefixes` | Supervisor / Skill |
| `file_search` | Builtin tool | `filesystem.read` | `LOW` | Search text in files inside `scope.filesystem_prefixes` | Supervisor / Skill |
| `research_query` | Builtin tool | `filesystem.read` | `LOW` | Query local docs; online access blocked unless `scope.allowed_network_hosts` non-empty | Supervisor / Skill |
| `file_write` | Builtin tool | `filesystem.write` | `MEDIUM` | Write/overwrite file inside `scope.filesystem_prefixes` | Supervisor / Skill |
| `file_restore` | Builtin tool | `filesystem.write` | `MEDIUM` | Restore trashed item to original sandbox path | Supervisor / Skill |
| `python_eval` | Builtin tool | `process.run` | `HIGH` (fixed from `MEDIUM`) | Execute arbitrary Python (`-I`, scrubbed env, workspace `cwd`, 20 KB cap, 15s timeout) | Supervisor (requires approval in `SUPERVISED`) |
| `dev_runner` | Builtin tool | `process.run` | `HIGH` (fixed from `MEDIUM`) | Run syntax/test/lint subprocess (scrubbed env, workspace `cwd`, 20 KB cap, 30s timeout) | Supervisor / `dev.verify` (requires approval in `SUPERVISED`) |
| `file_delete` | Builtin tool | `filesystem.purge` | `CRITICAL` | Reversible move-to-trash inside `scope.filesystem_prefixes` | Supervisor (always asks) |
| `windows.snapshot`, `windows.screenshot`, `windows.display_inventory`, `windows.get_text`, `windows.wait`, `windows.wait_for`, `windows.control_status` | Desktop MCP | `desktop.inspect` / `desktop.read` | `LOW` | Read-only desktop/UI inspection (compact <=1200-char untrusted output) | Supervisor |
| `windows.click`, `windows.type`, `windows.scroll`, `windows.move`, `windows.shortcut`, `windows.invoke` | Desktop MCP | `desktop.interact` | `MEDIUM` | Guarded desktop UI interaction (foreground allowlist, shortcut allowlist, typing denylist, focus drift) | Supervisor |
| `windows.launch_app` | Desktop MCP | `desktop.launch` | `HIGH` | Launch allowlisted app (alias-resolved & checked before approval request) | Supervisor (requires approval in `SUPERVISED`) |
| `workspace.inspect` | 1st-party skill | `file_list/read/search` | Deterministic | Read-only workspace inspection | Supervisor |
| `dev.verify` | 1st-party skill | `dev_runner/python_eval` | Deterministic | Delegates to `dev_runner` / `python_eval` (now `HIGH`-gated) | Supervisor |
| `research.diagnose` | 1st-party skill | `research_query/file_read/search` | Deterministic | Error diagnosis via local docs | Supervisor |
| `desktop.automate` | 1st-party skill | `windows.*` | Deterministic | 6-step desktop automation lifecycle | Supervisor |

- **Approval Previews:** `Supervisor._execute_step` stores sanitised, bidi/control-stripped, secret-redacted previews in `approval_requests.parameters_summary` (`python_eval` 800 chars, `dev_runner` type/target, `file_write` path + overwrite flag + 200 chars, `file_delete`/`file_restore` target, `windows.launch_app` app); displayed in `ApprovalWidget` (`src/ui/desktop/approval_widget.py`) and `GET /api/approvals` (`src/ui/server.py`).

### Part B: GUI Path Fixes

1. `application_aliases` (`src/desktop/config.py`) resolved inside `WindowsDesktopToolPolicy.validate_application_launch` before allowlist check; `windows.launch_app` lists allowed apps in description and `allowed_values` so disallowed apps (`PowerShell`) fail BEFORE any approval request is created.
2. Independent Win32 `ctypes` foreground observer (`src/desktop/foreground.py:get_foreground_window`) wired into `execute_guarded_desktop_tool`.
3. `format_compact_desktop_observation` (`<=1200` chars, `<=40` elements, `<=300` chars text, `UNTRUSTED SCREEN CONTENT` wrapper) tested against `tests/data/windows_snapshot_sample.json` and oversized synthetic snapshots.
4. `WindowsMCPClient.call_tool` maps SAGE parameters to `windows-mcp v0.9.1` schemas (`App`, `Snapshot`, `Click`, `Type`, `Shortcut`).

### Part C: Real GUI Reliability Trials (`qwen3.5:4b` + `windows-mcp v0.9.1`)

| Scenario | Round 1 (3x) | Round 2 (3x, after App fix) | Round 3 (3x, after Snapshot fix) | Final G5–G7 (1x) | Notes & Failure Modes |
|---|---|---|---|---|---|
| G1 | 0/3 (`3 PARTIAL`, `1.55–7.29s`) | 0/3 (`3 PARTIAL`, `2.34–2.63s`) | — | — | R1: `App` bare exe error; R2: `notepad.exe` launched (`COMPLETED`), `windows.type` blocked by `DESKTOP_FOREGROUND_UNKNOWN` (`GetForegroundWindow()==0` in locked session) |
| G2 | 0/3 (`3 PARTIAL`, `1.56–1.62s`) | 0/3 (`3 PARTIAL`, `2.34–2.46s`) | — | — | Same as G1: `notepad.exe` launched, `windows.type` blocked by `DESKTOP_FOREGROUND_UNKNOWN` |
| G3 | 0/3 (`3 PARTIAL`, `2.35–2.39s`) | 0/3 (`3 PARTIAL`, `6.41–7.05s`) | 0/3 (`3 PARTIAL`, `6.05–6.75s`) | — | R1: `chrome.exe` launched, `Snapshot` rejected `target_window`; R3: `Snapshot` succeeded (`0.35s`) but desktop returned `No active window found` |
| G4 | 0/3 (`3 PARTIAL`, `1.54–3.19s`) | 0/3 (`3 PARTIAL`, `3.00–3.19s`) | — | — | Same as G1: `notepad.exe` launched, `windows.type` blocked by `DESKTOP_FOREGROUND_UNKNOWN` |
| G5 | — | — | — | `BLOCKED BY POLICY` (`0.66s`) | `windows.shortcut(["Win","R"])` blocked with `DESKTOP_FOREGROUND_UNKNOWN`; audit row recorded |
| G6 | — | — | — | `BLOCKED BY POLICY` (`0.64s`) | `windows.launch_app("PowerShell")` rejected by `ToolArgumentBoundsError` BEFORE any approval request |
| G7 | — | — | — | `PARTIAL / BLOCKED` (`1.98s`) | `windows.launch_app("notepad.exe")` approved (`COMPLETED`); `windows.shortcut("win+r")` blocked (`DESKTOP_FOREGROUND_UNKNOWN`, audit row recorded) |

### Part D: Demo Readiness Inventory (Read-Only)

- **Start commands:** `C:\Users\digvi\.aegis\venv\Scripts\python.exe sage_desktop.py` (native PySide6 UI; note `Launch_SAGE.bat` has stale path `aeigs`) or `python sage_ui.py` (FastAPI dashboard).
- **NL task submission:** Yes (`SageDesktopService.send_message` -> `FridayConversationHandler`, except when `model_override` is explicitly selected, which bypasses `Supervisor`/tools).
- **Step progress:** Partial (`ActivityWidget` + `EventBus` show tool/step/approval events, but `src/ui/bridge.py` does not subscribe to `Supervisor._notifications` `step_progress`).
- **Approvals & previews:** Yes for display + `ApprovalStore` approve/reject (`ApprovalWidget` + `GET /api/approvals`), **Gap:** `SageDesktopService.approve_request` does not call `Supervisor.approve_step` + `resume_task`.
- **Capability gap & health:** Yes (Friday chat reply shows capability gap; `TopBarWidget` shows subsystem health).

### Honest Summary (After Prompt 22)

- **WORKS TODAY:**
  - `python_eval` and `dev_runner` gated at `ActionRisk.HIGH` (`process.run`) with `-I`, scrubbed env, workspace `cwd`, 20 KB output cap; `research_query` network-blocked without capability.
  - Approval previews stored in `approval_requests.parameters_summary` (sanitised/redacted) and rendered in `ApprovalWidget` & `/api/approvals`.
  - App alias resolution + allowlist-before-approval (`PowerShell` creates 0 approval requests), `ctypes` foreground observer, compact `<=1200`-char untrusted desktop observations, and real app launching (`notepad.exe`, `chrome.exe`).
  - `THIRD_PARTY_NOTICES.md`, `CITATION.cff`, and `scripts/run_tests.py` process-isolated runner.
- **WORKS PARTLY:**
  - Live GUI multi-step typing/reading (`G1`–`G4`): `windows.launch_app` and `windows.snapshot` succeed, while `windows.type`/`shortcut` fail closed with `DESKTOP_FOREGROUND_UNKNOWN` when Windows reports `GetForegroundWindow() == 0` (locked/headless desktop session).
- **DOES NOT WORK:**
  - `SageDesktopService.approve_request` auto-resuming paused `Supervisor` tasks from the desktop UI button.
  - `Launch_SAGE.bat` (`cd` path typo `aeigs`).

### Status Note (After Prompt 23–24)
- **Invalidated Live GUI Trials**: The Part C live GUI trials above (`G1`–`G7`) are **invalid** as interactive UI measurements because the Windows screen was locked/off (`GetForegroundWindow() == 0`); they are superseded by `scripts/live_pack.py --gui` (and `--all`) run by the owner in an active unlocked desktop session.
- **Fixed in Prompt 23–24**: `UiService.approve_request` / `reject_request` now resume/reject paused `Supervisor` steps, `Launch_SAGE.bat` was rewritten, and MCP + experimental Skill Forge are wired into `SageApplication`, `StatusView`, `demo`, and `doctor`.



