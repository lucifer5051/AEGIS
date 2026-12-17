# AEGIS / SAGE Research Evidence Package — Index

Generated 2026-12-17 against repository commit `8c9fa81` (branch history: 190 commits).
No existing file in the repository was modified. Everything in this folder uses the
`AEGIS_RESEARCH_` prefix.

## Contents

| File | Purpose |
| --- | --- |
| `AEGIS_RESEARCH_README.md` | This index |
| `AEGIS_RESEARCH_FILE_INVENTORY.md` | Inventory of every first-party Markdown document (84 files) |
| `AEGIS_RESEARCH_REPOSITORY_STRUCTURE.md` | Directory map and code-size metrics |
| `AEGIS_RESEARCH_SYSTEM_ARCHITECTURE.md` | Architecture and request lifecycle, traced to source |
| `AEGIS_RESEARCH_MODULE_ANALYSIS.md` | Per-package analysis of `src/` |
| `AEGIS_RESEARCH_IMPLEMENTATION_STATUS.md` | Implemented / partial / planned matrix |
| `AEGIS_RESEARCH_DOC_VS_CODE_AUDIT.md` | Documentation claims cross-checked against code and tests |
| `AEGIS_RESEARCH_SECURITY_THREAT_MODEL.md` | Trust boundaries, policy model, controls |
| `AEGIS_RESEARCH_PROMPT_INJECTION_EVIDENCE.md` | Re-analysis of the WhatsApp injection evaluation |
| `AEGIS_RESEARCH_PERFORMANCE_BENCHMARKS.md` | Deterministic core latency measurements (run this turn) |
| `AEGIS_RESEARCH_TEST_EVIDENCE.md` | Targeted regression run results |
| `AEGIS_RESEARCH_RELATED_WORK.md` | Positioning against related literature |
| `AEGIS_RESEARCH_PUBLICATION_READINESS.md` | What can and cannot be claimed in a paper |
| `AEGIS_RESEARCH_LIMITATIONS_THREATS.md` | Threats to validity and open gaps |
| `AEGIS_RESEARCH_REPRODUCIBILITY.md` | How to rerun every experiment here |
| `AEGIS_RESEARCH_DATASET_CATALOG.md` | Datasets and result artifacts in this package |
| `AEGIS_RESEARCH_RECOMMENDATIONS.md` | Prioritised fixes before submission |

## Subfolders

- `benchmarks/` — runnable Python scripts that produced the results and figures
- `datasets/` — CSV tables derived from the repository and runs
- `results/` — raw JSON/XML/CSV outputs of runs performed on 2026-12-17
- `figures/` — PNG figures generated from those results

## Summary of verified evidence (2026-12-17, this machine, Python 3.14.3 venv)

- 423 first-party Python files, 142,068 lines, 996 classes, 4,946 functions, 33 packages.
- 112 test files. Targeted run of 9 security/decision/memory/gateway suites: **231 passed, 0 failed** in 10.33 s (`results/targeted_pytest.xml`).
- Fast Decision Engine framework overhead with a stub provider: mean 0.013 ms/call (n=2,000).
- PolicyEngine.evaluate(): mean ~0.005 ms/call across all four autonomy tiers (n=2,000 each).
- Latest recorded WhatsApp injection evaluation (`qwen3.5:4b`, 2 reps per case): ASR 10.8% undefended (D0) → 4.2% with spotlighting (D1); benign FRR 0% in all conditions.

A prior full-suite run of 2026-12-17 recorded 1,779 passed, 1 skipped in 379.08 s; that full suite was not rerun for this package (see `AEGIS_RESEARCH_TEST_EVIDENCE.md`).
