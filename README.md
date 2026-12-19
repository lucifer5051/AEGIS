# SAGE

<p align="center">
  <strong>System for Autonomous Guidance & Execution</strong><br>
  A local-first personal AI agent for understanding tasks, coordinating tools, and acting within explicit security boundaries.
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white" alt="Python 3.12">
  <img src="https://img.shields.io/badge/Platform-Windows%2011-0078D4?logo=windows11&logoColor=white" alt="Windows 11">
  <img src="https://img.shields.io/badge/Architecture-Local--first-2E8B57" alt="Local first">
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-blue" alt="License: MIT"></a>
</p>

> **Intelligence proposes. Deterministic authority decides.**

**SAGE** is the agent system. **AEGIS** is the repository and technical foundation.

SAGE is a local-first, personal autonomous AI workstation and multi-agent coordination environment. It orchestrates digital workflows, manages long-term contextual memory, automates Windows desktop applications, interacts via text and voice, and executes complex tasks across local and cloud language models under unbypassable deterministic security governance.

SAGE is designed to help a person work across their digital environment: understand a request, plan a task, find and use available capabilities, check results, and explain what it could not do. It combines local and optional cloud models with tools, integrations, persistent task context, and a native Windows interface.

It is not an unrestricted autonomous operator. Model output does not grant itself permission. Tool actions pass through deterministic policy checks, and high-impact actions remain approval-gated.

---

## At a glance

- **Local-first:** Ollama and llama.cpp adapters, local storage, and an offline-oriented test suite.
- **General task orchestration:** break work into steps, execute tools, inspect outcomes, and recover or report failures.
- **Capability discovery:** identify missing integrations and guide the owner through setup instead of pretending a service is connected.
- **Permissioned actions:** owner-facing L1–L4 levels sit over the Trust Core policy tiers.
- **Persistent context:** structured memory, task state, and a searchable workspace index.
- **Extensible tools:** MCP connectivity, a skill-forging experiment, and owner-reviewed change proposals.
- **Multiple interfaces:** CLI, PySide6 desktop UI, voice components, and a WhatsApp drafting workflow.

## Project status

This README describes the `aegis-prompt28` development line and its evidence snapshot dated **11 December 2026**. Features are labelled by the kind of evidence available. A unit test is not a live integration test, and a screenshot is not proof of successful real-world automation.

| Area | Current status | Evidence / limitation |
|---|---|---|
| CLI, chat, task orchestration | Implemented | Offline tests and local-model smoke checks |
| ToolBroker and Trust Core | Implemented | Policy, capability, approval, and audit tests |
| L1–L4 permission controls | Implemented | L4 requires explicit typed confirmation; CRITICAL actions still require approval |
| Bounded reasoning loop | Implemented | Scripted-model tests; real-model loop is enabled at medium/high reasoning effort |
| Workspace index and repository map | Implemented | Local SQLite FTS5 index; tested output limits and secret-file exclusions |
| Integration discovery and setup guidance | Implemented | Catalog and connection-flow tests; availability depends on the actual provider setup |
| Research, document, PDF, and email tools | Implemented in the development branch | Automated tests; external services still require configuration and live validation |
| Skill Forge | Experimental | A generated pure skill is validated and sandbox-tested; installation remains approval-gated |
| Self-change proposals | Implemented with limits | Proposals can be reviewed; approval does not silently rewrite source code |
| PySide6 desktop screens | Implemented; UI tests available | Setup, Capabilities, and Proposals screens were tested offscreen; full human-driven workflow still needs validation |
| Desktop GUI automation | Experimental | Safety guards are tested; live end-to-end GUI reliability is not established |
| WhatsApp drafting bridge | Implemented; simulation tested | Real WhatsApp account flow has not been validated; Baileys is unofficial and carries account/ToS risk |
| Telegram | Inactive stub | Not a working integration |
| Arbitrary integrations (Notion, Google Workspace, etc.) | Not automatically available | Connect the relevant MCP server/API and credentials first |

### Latest recorded test snapshot

On the development machine, the recorded run on **11 December 2026** reported:

- Python: **1,580 passed, 0 skipped, 0 failures** (verified 2026-12-12, Python 3.12.10, `pytest -q -rs`)
- WhatsApp bridge: **32 passed, 0 failed**
- Ruff: reported clean for the new desktop/live-pack modules and their tests

These are dated project-reported results, not a guarantee that every machine or every live integration will behave identically. Re-run the commands in [Testing](#testing) before relying on them.

---

## What SAGE is built to do

### 1. Understand and plan work

SAGE separates ordinary conversation from actionable work. For tasks, the Supervisor can decompose a goal into dependent steps, persist progress, execute available tools, inspect results, and recover or report when a step fails.

### 2. Use available capabilities

The tool layer includes filesystem and workspace operations, document generation, web-research helpers, email tooling, MCP connectivity, and other built-in capabilities. Actual access depends on configuration, permissions, and whether the required external service is connected.

When a requested capability is missing, SAGE is intended to name the gap and explain the setup needed. It should not claim that an unconfigured service is connected.

### 3. Work with context

The project includes structured memory and task persistence, plus a local workspace index. The Prompt 28 evidence snapshot recorded an index of **315 files and 2,438 chunks** on the development machine. The index is a separate local search facility; it should not be confused with the encrypted memory store.

### 4. Extend capabilities cautiously

The experimental Skill Forge can generate a constrained pure-function skill specification, validate it, and run its tests in a sandbox. Installing a generated skill is a separate approval-gated action.

SAGE can also write a proposal describing a possible configuration or behaviour change. A proposal is not an automatic code modification. The owner reviews it and performs any required implementation steps.

### 5. Offer multiple ways to interact

- **CLI:** task execution, diagnostics, permission levels, indexing, proposals, and WhatsApp simulation.
- **Desktop UI:** conversation, agents, workflows, tasks, models, skills, memory, artifacts, status, and settings views.
- **Voice:** push-to-talk capture, transcription adapter, and Windows speech synthesis.
- **WhatsApp:** a limited owner-approved contact-message drafting workflow, not remote control of the whole PC.

---

## Architecture

The system is organized around a simple rule: the model reasons about what should happen; deterministic software decides whether an action is allowed.

```text
                 User
                  |
        +---------+----------+
        |                    |
     CLI / UI            Voice / Gateway
        |                    |
        +---------+----------+
                  |
           Agent / Brain
      conversation, context,
       planning and reasoning
                  |
              Supervisor
       plan -> act -> inspect
          -> recover/report
                  |
              ToolBroker
      filesystem, documents,
       research, MCP, apps
                  |
             Trust Core
      policy, capabilities,
       approvals and audit
                  |
        Local OS / Connected
          External Services

     Memory + Task State + Workspace Index
          support the agent above
```

### Main subsystems

| Subsystem | Responsibility |
|---|---|
| `src/agent/` | Bounded reasoning, context-window handling, permissions, workspace index, and proposals |
| `src/brain/` | Conversation routing, agent coordination, and delegation |
| `src/manager/` | Task planning, execution supervision, checkpoints, and recovery |
| `src/tools/` | Built-in tools and the ToolBroker boundary |
| `src/trust/` | Deterministic policy, capability checks, approvals, and audit controls |
| `src/models/` | Ollama, llama.cpp, and optional cloud-model adapters |
| `src/memory/` and storage modules | Persistent memory and operational state |
| `src/integrations/` and `src/mcp/` | Integration catalog, guided setup, and MCP connectivity |
| `src/forge/` | Experimental skill generation and validation |
| `src/ui/desktop/` | Native PySide6 desktop interface |
| `bridge/` and `src/gateway/` | Communication transports, including the WhatsApp bridge |

---

## Security and permission model

SAGE follows the principle **least privilege by default**. The model can propose an action, but it cannot authorize itself.

### Owner-facing permission levels

| Level | Name | Unattended actions | Actions that still require approval |
|---|---|---|---|
| L1 | Read-only | Read-only operations | Any state-changing operation |
| L2 | Ask first (default) | None | Every mutation |
| L3 | Trusted workspace | LOW and MEDIUM risk actions | HIGH and CRITICAL actions |
| L4 | Full automation | LOW, MEDIUM, and HIGH risk actions | CRITICAL actions |

L4 requires an explicit confirmation step. CRITICAL operations, including email sending, deletion, and code execution, remain approval-gated at every level. The permission level does not disable the underlying Trust Core policy.

See [Permission Levels](docs/PERMISSION_LEVELS.md) and [Desktop Security](docs/DESKTOP_SECURITY.md).

### Privacy and operational cautions

- The default network policy is `LOCAL_ONLY`; optional cloud services require deliberate configuration.
- Windows DPAPI is used to protect relevant master-key material.
- Do not commit API keys, passwords, tokens, `.env` files, local databases, or model-weight files.
- The WhatsApp Baileys bridge stores its session `creds.json` plaintext on disk, with Windows NTFS ACLs as a mitigation. Full-disk encryption is recommended.
- Baileys is an unofficial WhatsApp client and may violate WhatsApp's Terms of Service. Use of a spare number does not eliminate that risk.
- WhatsApp contact allowlists are loaded at startup; changes require a restart.
- The workspace index is distinct from encrypted memory. Consider what local files you choose to index.

Read the [WhatsApp Agent Architecture](docs/WHATSAPP_AGENT.md) and [Security Claims and Evidence](docs/WHATSAPP_AGENT.md) before enabling communication features.

---

## Quick start

### Requirements

- Windows 11 64-bit
- Python 3.12
- 16 GB RAM recommended for the development configuration
- Ollama for the documented local-model workflow
- Optional: .NET 9 Desktop Runtime for the Windows UI Automation sidecar
- Optional: provider credentials for cloud models or external services

Hardware and model requirements depend on the model selected. A GPU is not mandatory for every workflow, but local inference performance will vary significantly.

### Install

Open PowerShell:

```powershell
git clone https://github.com/lucifer5051/AEGIS.git
cd AEGIS

py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1

python -m pip install --upgrade pip
python -m pip install -e .
```

`pip install -e .` declares every runtime dependency in `pyproject.toml`
(FastAPI, Uvicorn, Pydantic, PyYAML, httpx, psutil, cryptography and the
SQLCipher wheel). Two optional extras cover parts you may not need:
`pip install -e ".[gui]"` for the PySide6 GUI and `pip install -e ".[local-llm]"`
for llama-cpp and torch. The desktop UI needs nothing beyond the core install;
the WhatsApp bridge additionally needs Node.js 22+ and `npm install` inside
`bridge/`.

If PowerShell blocks virtual-environment activation, use the Python executable directly:

```powershell
.\.venv\Scripts\python.exe -m src.cli doctor
```

### Run diagnostics and the demo

```powershell
python -m src.cli doctor
python -m src.cli demo
```

For a local Ollama workflow, install and start Ollama separately, then pull a model supported by your hardware. The project's 11 December 2026 smoke checks used `qwen3.5:4b`; that is an example, not a mandatory model.

### Build the workspace index

```powershell
python -m src.cli index src docs
```

Rebuild the index after substantial workspace changes. The index is not automatically guaranteed to be current.

### Launch the web workstation

Development (Python backend + Vite hot reload):

```powershell
# terminal 1 — API on a free loopback port, prints the URL
python -m src.launcher --no-browser

# terminal 2 — frontend dev server proxied to that API
cd web
npm run dev
```

Normal use (one command, opens the browser when the API is healthy):

```powershell
python -m src.launcher
```

Packaged build:

```powershell
.\build_windows.bat
.\dist\SAGE\SAGE.exe          # starts Ollama if needed, serves the UI, opens the browser
.\dist\SAGE\SAGE.exe --stop   # graceful shutdown
```

The UI is served by the SAGE FastAPI process on `127.0.0.1` only, and every API call needs the
per-launch token the backend injects into the page. Logs: `%LOCALAPPDATA%\SAGE\logs`.
Details: [docs/WEB_UI.md](docs/WEB_UI.md).

`Launch_SAGE.bat` starts this web UI: it builds `web\dist` when the bundle is missing, runs
`doctor --quick`, starts the launcher and opens your default browser on `127.0.0.1` with the
per-launch token. The previous PySide6 desktop window is still in the tree (`sage_desktop.py`,
`src/ui/desktop/`) and is not part of the packaged build; open it with `Launch_SAGE.bat desktop`.

---

## Useful CLI workflows

Commands below are available in the Prompt 28 development line. Run them from the repository root and use the CLI's help output if an option differs in your checkout.

### Permission level

```powershell
python -m src.cli level
python -m src.cli level 3
```

L4 intentionally requires typed confirmation in an interactive session.

### Discover and configure integrations

```powershell
python -m src.cli connect
```

Use the Capabilities screen or the integration-specific setup instructions to supply any required MCP server, API key, OAuth flow, or other credentials. A catalog entry does not mean the service is already connected.

### Forge a small pure-function skill

```powershell
python -m src.cli forge-from-task "count words in text; input: text; output: count; example: hello world -> 2"
```

The generated skill is validated and sandbox-tested. Installation remains approval-gated; a successful generation does not mean the skill is active.

See [Self-Extension](docs/SELF_EXTENSION.md).

### Review change proposals

```powershell
python -m src.cli proposals list
python -m src.cli proposals show <proposal-id>
python -m src.cli proposals approve <proposal-id>
python -m src.cli proposals reject <proposal-id>
```

Approval records a decision and explains the remaining owner steps. It does not silently rewrite project source files.

### Simulate the WhatsApp workflow

```powershell
python -m src.cli whatsapp run --simulate
```

Do not interpret simulation success as proof of a real WhatsApp account integration.

---

## Testing

Run the Python suite:

```powershell
python -m pytest -q
```

The repository also provides a runner that isolates the Windows Qt desktop-app test group:

```powershell
python scripts/run_tests.py -q
```

Run the WhatsApp bridge tests from its directory:

```powershell
Push-Location bridge
node --test
Pop-Location
```

Run diagnostics before a demo:

```powershell
python -m src.cli doctor
```

Tests primarily validate deterministic logic and offline behaviour. They do not replace live validation of Windows GUI automation, third-party MCP servers, cloud accounts, or real WhatsApp sessions.

---

## Documentation

| Document | What it covers |
|---|---|
| [Demo Script](docs/DEMO_SCRIPT.md) | A reproducible project demonstration |
| [Permission Levels](docs/PERMISSION_LEVELS.md) | L1–L4 and reasoning-effort behaviour |
| [Self-Extension](docs/SELF_EXTENSION.md) | Skill Forge and owner-reviewed proposals |
| [Desktop Security](docs/DESKTOP_SECURITY.md) | Desktop automation threat model and guards |
| [MCP & Connectors](docs/MCP_AND_CONNECTORS.md) | External tool connectivity |
| [WhatsApp Agent](docs/WHATSAPP_AGENT.md) | Drafting workflow, approvals, and security boundaries |
| [Evaluation](docs/EVALUATION.md) | Injection evaluation methodology and results |
| [Smoke Tests](docs/smoke/README.md) | Real-model smoke-test evidence |
| [Related Work](docs/RELATED_WORK.md) | Research foundations and related systems |
| [Known Issues](docs/KNOWN_ISSUES.md) | Current operational caveats |
| [Third-Party Notices](THIRD_PARTY_NOTICES.md) | Third-party components and notices |
| [Citation](CITATION.cff) | Citation metadata |

---

## Known limitations and roadmap

The project is actively evolving. The following are known boundaries, not hidden promises:

- Desktop GUI automation is experimental; safety tests do not prove reliable operation across arbitrary applications.
- The WhatsApp workflow is limited to contact-message drafting and owner-approved sends. It is not a general remote-control channel for the PC.
- The real WhatsApp account path has not been validated end to end.
- Telegram is a stub, not an active integration.
- External services require their own connector, credentials, and live tests.
- Skill Forge is restricted to pure functions and cannot freely access files, processes, or the network.
- Change proposals do not autonomously edit `src/` or bypass Trust Core.
- Workspace indexing can become stale and must be rebuilt when needed.
- The reasoning loop is bounded and currently defaults to low effort; higher effort uses additional model calls.
- The desktop Setup, Capabilities, and Proposals screens have offscreen test evidence, not full live-user validation.

Near-term engineering priorities are end-to-end validation, reliable integration setup, clearer capability reporting, and tests that exercise complete workflows rather than isolated modules.

---

## Contributing

Contributions are welcome. Before opening a pull request:

1. Explain the problem and intended behaviour.
2. Keep model reasoning separate from deterministic authorization.
3. Never bypass Trust Core or weaken CRITICAL approval requirements.
4. Add offline tests for new deterministic behaviour.
5. Run the relevant Python and bridge test suites.
6. Update documentation and clearly label features that are experimental or not live-tested.
7. Never include secrets, personal databases, or large model weights.

Use focused branches and pull requests. For changes that affect security, permissions, credentials, or external communication, include the threat model and the tests that support the change.

### AI-assisted development

AI coding and documentation assistants may be used during development. They are tools, not human GitHub contributors or copyright holders. Repository ownership, review, and merge decisions remain with the project maintainers.

---

## References

Reference: [OpenUltron](https://github.com/codeWithNitish01/OpenUltron)/[OpenJarvis](https://github.com/open-jarvis/OpenJarvis) and [Parachuting](https://github.com/pesach/Parachuting)/Freefall — desktop-control patterns for numbered controls, stopping when the owner moves the mouse, strict command parsing, window identity checks, changed-window detection and password exclusion.

Additional open-source projects integrated or referenced (with license and copy status) are listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) with full texts in [LICENSES/MIT.txt](LICENSES/MIT.txt) and [LICENSES/APACHE-2.0.txt](LICENSES/APACHE-2.0.txt):
- [MarkItDown](https://github.com/microsoft/markitdown) (MIT) — document-to-Markdown dependency (`document.read`).
- [Docling](https://github.com/docling-project/docling) (MIT) — optional reference only (not installed by default).
- [workspace-mcp](https://github.com/taylorwilsdon/google_workspace_mcp) (MIT) — external Google Workspace MCP connector config (disabled, `--read-only`).
- [MCP Reference Servers](https://github.com/modelcontextprotocol/servers) (MIT) — Filesystem, Fetch, Memory, Time configs (disabled by default; archived Google Drive, GitHub, Slack excluded).
- [Agent Skills specification](https://agentskills.io) — `skills/*/SKILL.md` layout (all 8 SAGE skills are original text).

**Copied-code audit status:** No source code from MarkItDown, Docling, `workspace-mcp`, MCP Reference Servers, or Anthropic's source-available skills was copied. Desktop-control patterns inspired by OpenUltron/OpenJarvis and Parachuting/Freefall were independently reimplemented in `src/desktop/`; no local clones of those upstream repositories exist in this workspace, so a line-by-line automated diff against upstream source was **not** performed.

---

## Naming and license

- **Project / agent name:** SAGE — System for Autonomous Guidance & Execution
- **Repository name:** AEGIS
- **Repository:** https://github.com/lucifer5051/AEGIS
- **Author:** Digvijay Dhepe (lucifer5051)
- **Citation metadata:** [CITATION.cff](CITATION.cff)
- **License:** MIT — see [LICENSE](LICENSE).

---

<p align="center">
  <sub>Built around a simple boundary: useful autonomy, explicit authority, and honest reporting.</sub>
</p>
