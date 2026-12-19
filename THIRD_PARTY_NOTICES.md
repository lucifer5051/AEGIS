# Third-Party Notices

This file lists direct runtime dependencies of SAGE (repository AEGIS), the `bridge/` WhatsApp sidecar, and runtime tools, using offline package metadata only.

## Reference Projects

The typed desktop-control feature was designed after reading these projects. **No source code was copied**; the behaviour was independently implemented in our own Python. The references are credited here and in the README.

| Project | Copyright | License | Consulted files | Patterns used |
|---|---|---|---|---|
| [OpenUltron](https://github.com/codeWithNitish01/OpenUltron) (derived from [OpenJarvis](https://github.com/open-jarvis/OpenJarvis)) | Ultron: Copyright 2026 Nitish. OpenJarvis: Copyright The OpenJarvis Authors and contributors. | Apache-2.0 | `src/ultron/server/desktop_control.py`, `src/ultron/server/pilot_mode.py` | Numbered controls, model replies with a control number, owner-mouse-move stop, prompt guardrails for passwords and risky clicks |
| [Parachuting / Freefall](https://github.com/pesach/Parachuting) | Copyright (c) 2026 Freefall contributors | MIT | `src/freefall/commands.py`, `src/freefall/server/dispatch.py`, `src/freefall/server/session.py` | Strict command parsing, window identity checks, changed-window detection, password exclusion |

Our implementation lives in `src/desktop/control_worker.py`, `src/desktop/commands.py`, `src/desktop/window_gate.py`, and `src/desktop/uia_control.py`. The original licence texts are available in the linked repositories (`LICENSE` and `NOTICE` for OpenUltron/OpenJarvis; `LICENSE` for Parachuting).

## Python Runtime & Core Dependencies (`pyproject.toml` & installed venv metadata)

Note: `pyproject.toml` declares `dependencies = []` during architecture phases; the packages below are installed in the local runtime environment.

| Name | Version | License | Source |
|---|---|---|---|
| pydantic | 2.13.5 | MIT | Python `importlib.metadata` |
| fastapi | 0.142.2 | MIT | Python `importlib.metadata` |
| uvicorn | 0.54.0 | BSD-3-Clause | Python `importlib.metadata` |
| PySide6 | 6.12.0 | LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only | Python `importlib.metadata` |
| sqlcipher3 | 0.6.4 | UNVERIFIED, owner to confirm | Python `importlib.metadata` |
| httpx | 0.28.1 | BSD-3-Clause | Python `importlib.metadata` |
| cryptography | 50.0.2 | Apache-2.0 OR BSD-3-Clause | Python `importlib.metadata` |
| psutil | 7.2.2 | BSD-3-Clause | Python `importlib.metadata` |
| click | 8.5.0 | BSD-3-Clause | Python `importlib.metadata` |
| PyYAML | 6.0.3 | MIT | Python `importlib.metadata` |

## WhatsApp Bridge (`bridge/package.json` & `bridge/package-lock.json`)

| Name | Version | License | Source |
|---|---|---|---|
| @whiskeysockets/baileys | 7.0.0-rc14 | MIT | `bridge/package-lock.json` |
| pino | 9.6.0 | MIT | `bridge/package-lock.json` |
| qrcode-terminal | 0.12.0 | UNVERIFIED, owner to confirm | `bridge/package-lock.json` |

## External Runtime Tools

| Name | Version | License | Source |
|---|---|---|---|
| Ollama | 0.40.16 (server) | UNVERIFIED, owner to confirm | Local `ollama serve` startup log |
| windows-mcp | 0.9.1 (serverInfo 4.2.7) | MIT License | `windows_mcp` `.dist-info/METADATA` under `uv` tools |
| .NET Runtime (`net9.0-windows`) | 9.0.16 | UNVERIFIED, owner to confirm | Local `dotnet --info` |
