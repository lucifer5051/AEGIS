# SAGE

**System for Autonomous Guidance & Execution**

SAGE is a local-first personal AI agent for planning tasks, coordinating tools, and carrying out approved actions. This repository contains its application code, interfaces, integrations, tests, and technical documentation.

> **Intelligence proposes. Deterministic authority decides.**

**SAGE** is the agent. **AEGIS** is the repository and engineering foundation.

## What it does

- Understands user requests and can break supported tasks into steps.
- Uses configured tools and integrations to perform work.
- Maintains task context and persistent memory.
- Supports local model runtimes, with optional external providers where configured.
- Applies policy checks, permissions, approvals, and audit controls before sensitive actions.
- Provides CLI and Windows-facing interfaces, with selected communication and automation experiments.

SAGE is not an unrestricted autonomous operator. A model response does not grant permission to execute an action.

## Project status

The project is under active development. Capabilities have different maturity levels:

| Area | Status |
|---|---|
| Core task orchestration and CLI | Implemented; see tests and current documentation |
| Trust Core, policy checks, and approvals | Implemented; security-sensitive changes require regression tests |
| Memory and workspace indexing | Implemented; local data and index freshness depend on configuration |
| Desktop and web interfaces | Available; consult interface-specific setup notes |
| MCP and external integrations | Configuration-dependent |
| Desktop GUI automation and Skill Forge | Experimental |
| WhatsApp bridge | Limited workflow; real-account use has additional operational and terms-of-service risks |
| Telegram | Inactive stub |

Do not treat a passing unit test as proof that every external integration or real desktop workflow works end to end. See [Known Issues](docs/KNOWN_ISSUES.md) and [Feature Status](docs/FEATURE_STATUS.md).

## How it works

At a high level, a request moves through these stages:

1. **Understand** — interpret the request and gather relevant context.
2. **Plan** — break supported work into bounded steps.
3. **Authorize** — check permissions, policy, and approval requirements.
4. **Execute** — call an available tool or integration.
5. **Verify** — inspect the result, recover where supported, and report honestly.

```text
User
 |
CLI / Web UI / Desktop / Voice
 |
Agent and Supervisor
 |
Tool Broker
 |
Trust Core: policy, permissions, approvals, audit
 |
Local tools and configured external services

Memory and task state support the workflow.
```

The model can recommend an action; deterministic application code remains responsible for deciding whether it is allowed.

## Quick start

### Requirements

- Windows 11 (the documented primary platform)
- Python 3.12
- Git
- Ollama for the documented local-model workflow
- Optional runtimes and credentials for specific interfaces or integrations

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

Optional components:

```powershell
python -m pip install -e ".[gui]"
python -m pip install -e ".[local-llm]"
```

If virtual-environment activation is blocked, run the environment's Python executable directly:

```powershell
.\.venv\Scripts\python.exe -m src.cli doctor
```

### Check and run

```powershell
python -m src.cli doctor
python -m src.cli demo
```

For the web workstation:

```powershell
python -m src.launcher
```

For development with the frontend dev server, see [Web UI setup](docs/WEB_UI.md).

## Repository map

| Path | Purpose |
|---|---|
| `src/` | Main Python application and subsystems |
| `web/` | Web workstation frontend |
| `bridge/` | WhatsApp bridge and its Node.js tests |
| `config/` | Example configuration and integration catalogs |
| `docs/` | User, developer, architecture, and security documentation |
| `tests/` | Automated tests |
| `scripts/` | Development, diagnostics, and test utilities |
| `schemas/` | Configuration and data schemas |
| `migrations/` | Database schema migrations |
| `eval/` | Evaluation inputs and test corpora |
| `benchmarks/` | Performance and evaluation utilities |
| `AEGIS_RESEARCH_PACKAGE/` | Research audit, experiment outputs, figures, and reproducibility notes |

Some directories contain their own README files. Start with the [documentation guide](docs/README.md) for the recommended reading order.

## Testing

Run the Python test suite:

```powershell
python -m pytest -q
```

Run the WhatsApp bridge tests:

```powershell
Push-Location bridge
node --test
Pop-Location
```

Tests primarily validate deterministic and offline behaviour. Live model providers, third-party services, WhatsApp accounts, and desktop automation require separate environment-specific validation. Record the exact environment and command when publishing test results.

## Security

- Keep API keys, passwords, tokens, session files, and local databases out of Git.
- Do not bypass the Trust Core or weaken approval requirements.
- Review permissions before enabling unattended actions.
- Treat external integrations and generated skills as untrusted until configured and validated.
- Read [Desktop Security](docs/DESKTOP_SECURITY.md), [Permission Levels](docs/PERMISSION_LEVELS.md), and [WhatsApp Agent](docs/WHATSAPP_AGENT.md) before enabling the relevant features.

## Documentation and research

- [Documentation guide](docs/README.md) — where to start and where to find each topic.
- [Demo script](docs/DEMO_SCRIPT.md) — guided project demonstration.
- [Known issues](docs/KNOWN_ISSUES.md) — current limitations and operational caveats.
- [Evaluation](docs/EVALUATION.md) — evaluation methodology and results.
- [Research evidence package](AEGIS_RESEARCH_PACKAGE/AEGIS_RESEARCH_README.md) — source audit, benchmarks, test evidence, figures, and reproducibility instructions.
- [Third-party notices](THIRD_PARTY_NOTICES.md) — licenses and notices for bundled dependencies.

## Contributing

1. Open an issue or describe the problem before making a large change.
2. Keep model reasoning separate from deterministic authorization.
3. Add tests for behaviour changes, especially security and permission changes.
4. Run the relevant test suites and report the exact results.
5. Update the documentation affected by the change.
6. Never commit secrets, private user data, local databases, or model weights.

## Project details

- **Repository:** [lucifer5051/AEGIS](https://github.com/lucifer5051/AEGIS)
- **Agent name:** SAGE — System for Autonomous Guidance & Execution
- **License:** MIT
- **Citation:** [CITATION.cff](CITATION.cff)
