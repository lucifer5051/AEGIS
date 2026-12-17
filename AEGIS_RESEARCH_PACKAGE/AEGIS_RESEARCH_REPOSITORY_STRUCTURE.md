# AEGIS_RESEARCH_REPOSITORY_STRUCTURE

Measured by `benchmarks/collect_module_metrics.py` on 2026-12-17 (commit `8c9fa81`).

## Top-level layout

| Path | Role |
| --- | --- |
| `src/` | Python application (33 packages incl. tests) |
| `tests/` | 112 `test_*.py` files, 49,848 lines (largest single package by lines) |
| `web/` | Frontend (node_modules present, TypeScript/Vitest) |
| `docs/` | Specifications, architecture and status documents |
| `eval/` | `whatsapp_injection` evaluation harness |
| `eval_results/` | Timestamped JSON/CSV evaluation outputs |
| `benchmarks/` | Repository benchmark README (no runnable scripts upstream) |
| `scripts/` | Utilities incl. `make_eval_report.py`, `run_tests.py` |
| `schemas/`, `migrations/` | Schema manifests and DB migrations |
| `bridge/`, `runtime/`, `deployment/`, `tools/`, `artifacts/`, `dist/`, `build/` | Bridge, runtime data, deployment, helper tools, artifacts, packaged builds |

## Python size by package (top 12, tests excluded)

| Package | Files | Lines | Classes | Functions |
| --- | --- | --- | --- | --- |
| src/manager | 14 | 9,781 | 73 | 172 |
| src/gateway | 22 | 9,534 | 55 | 211 |
| src/ui | 31 | 9,317 | 54 | 335 |
| src/desktop | 30 | 7,380 | 74 | 308 |
| src/memory | 14 | 5,155 | 38 | 127 |
| src/tools | 16 | 5,045 | 40 | 161 |
| src/skills | 15 | 4,017 | 48 | 70 |
| src/models | 18 | 3,911 | 38 | 111 |
| src/storage | 7 | 3,723 | 25 | 93 |
| src/config | 10 | 3,211 | 55 | 82 |
| src/communication | 13 | 2,778 | — | — |
| src/agent | 8 | 2,966 | — | — |

Full table: `datasets/module_metrics.csv`. Per-file: `datasets/file_inventory.csv`.

## Totals

- 423 Python files (incl. tests), 142,068 lines, 996 classes, 4,946 functions.
- 33 top-level packages/areas.
- `src/` subpackages: agent, automation, benchmark, brain, communication, config, decision, desktop, forge, gateway, hardware, integrations, launcher, manager, mcp, memory, model_policy, models, notifications, reasoning, runtime, scheduler, security, skills, storage, tools, trust, ui, voice, workflow.
- 190 git commits; latest `8c9fa81` (2026-12-17) "feat(desktop): local UIA control layer, strict command parser, screen mapping, changed-window gate".

## Figure

`figures/package_sizes.png`, `figures/architecture.png`.
