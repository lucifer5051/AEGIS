# AEGIS_RESEARCH_MODULE_ANALYSIS

Per-package findings. Line counts from `datasets/module_metrics.csv`.

| Package | Assessment | Evidence |
| --- | --- | --- |
| `src/manager` (9,781 L) | Largest subsystem; orchestration/management. Maturity: implemented, high surface area. | 14 files, 73 classes |
| `src/gateway` (9,534 L) | Request gateway, approvals, web API. Covered by `tests/test_web_api.py`, `tests/test_gateway_trustcore.py`. | 22 files |
| `src/ui` (9,317 L) | Qt and/or web-facing UI layer. `docs/FEATURE_STATUS.md` verified endpoints returned 200 on 2026-12-12. | 31 files |
| `src/desktop` (7,380 L) | Windows desktop perception/control; newest work (commit `8c9fa81`: UIA control layer, strict command parser, changed-window gate). | 30 files |
| `src/memory` (5,155 L) | Unified memory, contact memory, lesson retrieval. | `tests/test_memory_context.py`, `tests/test_lesson_retrieval_context.py`, `tests/test_ekm_memory_runtime.py` |
| `src/tools` (5,045 L) | Tool broker with policy gating and approval. | `tests/test_tool_broker.py`; feature doc says 27 tools |
| `src/skills` (4,017 L) | Skill marketplace incl. built-in code_generation skill (CHANGELOG Prompt 046). `executor.py` contains an abstract `NotImplementedError` hook. | 15 files |
| `src/models` (3,911 L) | Adapter abstraction; `adapters/base.py` has abstract hooks by design. | 18 files |
| `src/storage` (3,723 L) | SQLite + SQLCipher encryption with audit and migration docs. | `docs/AEGIS_DATABASE_ENCRYPTION_*` |
| `src/config` (3,211 L) | Settings with persistence (`GET`/`PUT /api/settings`). | 10 files |
| `src/decision` | Fast Decision Engine: service, models, providers, datasets, errors, routing. Framework overhead measured at 0.013 ms/call. | `results/core_benchmarks.json` |
| `src/trust` | `PolicyEngine` with `AutonomyTier`; evaluate() ~0.005 ms/call. | `results/core_benchmarks.json` |
| `src/brain`, `src/reasoning` | Planning and bounded verification loop. | `tests/test_prompt28_reasoning.py` (per docs/EVALUATION.md) |
| `src/hardware`, `src/model_policy` | Hardware detection and model resource policy. | Specs in `docs/specifications/` |
| `src/communication`, `bridge` | WhatsApp agent and bridge. | `docs/WHATSAPP_AGENT.md`, `eval/whatsapp_injection` |

## Static quality signals

- `TODO|FIXME|NotImplementedError|stub` occurrences across `src`: 22 hits.
- `raise NotImplementedError` appears only in 4 files, all abstract-base or extension hooks (`decision/providers/base.py`, `models/adapters/base.py`, `reasoning/base.py`, `skills/executor.py`) — consistent with interface design, not unfinished concrete logic.
- Tests are 35% of Python lines (49,848 / 142,068), indicating test-heavy development.
- Duplication risk: `dist/SAGE` and `build/` contain packaged copies of docs — excluded from all counts here.
