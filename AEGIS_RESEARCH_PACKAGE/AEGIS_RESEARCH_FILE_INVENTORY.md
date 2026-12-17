# AEGIS_RESEARCH_FILE_INVENTORY

Inventory of first-party Markdown files outside `node_modules/`, `.git/`, `dist/`, `build/`, `.pytest_cache/` and this package. 66 documents (1 of which is a generated Playwright error log under `artifacts/ui-validation/`). No existing file was modified.

## Root

| File | Lines | Purpose |
| --- | --- | --- |
| `README.md` | 438 | Public overview, feature list, test-count claim, setup |
| `PLAN.md` | 95 | Roadmap and completed milestones |
| `CHANGELOG.md` | 1,094 | Prompt-by-prompt implementation history (newest: Prompt 046, 2026-12-12) |
| `AGENTS.md` | 43 | Engineering invariants and coding rules for agents |
| `THIRD_PARTY_NOTICES.md` | 36 | Dependency licences |

## `docs/`

| File | Lines | Purpose |
| --- | --- | --- |
| `AEGIS_PROJECT_STATE.md` | 4,711 | Long-form project state running log |
| `PROGRESS.md` | 227 | Milestone progress |
| `REALITY_CHECK.md` | 378 | Honest end-to-end status against local `qwen3.5:4b` |
| `FEATURE_STATUS.md` | 51 | Per-page and per-button UI verification (2026-12-12) |
| `KNOWN_ISSUES.md` | 9 | Documented Windows teardown crash and `SAGE_TEST_FASTEXIT` workaround |
| `EVALUATION.md` | 171 | Auto-generated prompt-injection evaluation report |
| `RELATED_WORK.md` | 94 | Related literature table |
| `AEGIS_PROMPT_038_SECURITY_AUDIT.md` | 245 | Security audit |
| `AEGIS_DATABASE_ENCRYPTION_ARCHITECTURE.md` / `_AUDIT.md` / `_MIGRATION.md` | 214 / 170 / 194 | SQLCipher encryption design, audit and migration |
| `DESKTOP_AWARENESS_IMPLEMENTATION_SPECIFICATION.md` | 642 | Desktop perception/control spec |
| `DESKTOP_SECURITY.md` | 33 | Desktop control boundaries |
| `PHASE_9B_WHATSAPP_ARCHITECTURE.md` | 311 | WhatsApp gateway architecture |
| `PHASE_9B_GATEWAY_AUDIT.md` | 117 | Gateway audit |
| `WHATSAPP_AGENT.md` | 273 | WhatsApp agent behaviour |
| `PERMISSION_LEVELS.md` | 63 | Autonomy tiers |
| `SELF_EXTENSION.md` / `SKILL_FORGE.md` | 80 / 38 | Self-extension and skill-forging |
| `MCP_AND_CONNECTORS.md` | 32 | MCP servers and connectors |
| `LIVE_PACK_REPORT.md` | 47 | Live verification pack report |
| `WEB_UI.md` | 68 | Web UI notes |
| `DEMO_SCRIPT.md` | 95 | Demo walkthrough |
| `UI_DEFECTS.md` | 18 | Known UI defects |
| `smoke/2026-12-11_qwen3.5_4b.md` | 66 | Live smoke run record |

## `docs/architecture/` and `docs/specifications/`

- `architecture/`: `AEGIS_DATA_RELATIONSHIPS.md` (234), `AEGIS_FAST_PATH_ARCHITECTURE.md` (183), `AEGIS_PERFORMANCE_ARCHITECTURE.md` (300), `README.md`.
- `specifications/` (14 files, ~3,220 lines): technical foundation, domain schema, database schema, SQLite storage, fast decision engine, data classification matrix, configuration, hardware detection, hardware benchmark, model resource policy, performance metrics, development environment, foundation manifest, performance amendment.

## Other directories

- `src/README.md`, `tests/README.md`, `scripts/README.md`, `schemas/README.md` + `SCHEMA_ARCHITECTURE_MANIFEST.md` (101), `migrations/README.md`, `runtime/README.md`, `config/README.md`, `data/README.md`, `deployment/README.md`, `diagnostics/README.md`, `benchmarks/README.md` (3 lines each), `tools/README.md`, `bridge/README.md` (87).
- `tools/sage-desktop-watcher/README.md` (66) and `PROTOCOL.md` (164).
- `.agents/skills/ponytail/SKILL.md` (52) — agent skill file, not product documentation.
- `artifacts/ui-validation/.../error-context.md` (289) — generated Playwright snapshot, not documentation.

## Relationships

`README.md` is the entry point; `feat` claims roll up into `CHANGELOG.md`; architecture decisions live in `docs/specifications/` (normative, `AEGIS_*` prefix) and `docs/architecture/`; status is tracked in `docs/PROGRESS.md`, `docs/AEGIS_PROJECT_STATE.md`, `docs/REALITY_CHECK.md` and `docs/FEATURE_STATUS.md`; evaluation output in `docs/EVALUATION.md` is generated from `eval_results/*.json` by `scripts/make_eval_report.py`.
