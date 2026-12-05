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
