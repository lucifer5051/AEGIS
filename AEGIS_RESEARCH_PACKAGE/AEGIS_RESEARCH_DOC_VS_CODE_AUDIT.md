# AEGIS_RESEARCH_DOC_VS_CODE_AUDIT

Cross-check of documentation claims against code and test evidence available 2026-12-17.

| # | Documentation claim | Source | Code/test evidence | Verdict |
| --- | --- | --- | --- | --- |
| 1 | "Python: 1,580 passed, 0 skipped" verified 2026-12-12 | `README.md` | Recorded full-suite run 2026-12-17: 1,779 passed, 1 skipped. README count is stale (test count grew after 2026-12-12). | Stale but directionally true |
| 2 | Fast Decision Engine is deterministic, typed, advisory-only | `docs/specifications/AEGIS_FAST_DECISION_ENGINE.md` | `FastDecisionResult(..., is_advisory_only=True)` in engine results; Pydantic models in `src/decision/models.py`; 24 tests pass | Confirmed |
| 3 | Policy denies hard-denied actions unconditionally | `src/trust/policy.py` comment line ~245 | Code path present; `policy_matrix` in `results/core_benchmarks.json` shows DENY for hard-denied actions in every tier | Confirmed |
| 4 | 27 real capabilities | `FEATURE_STATUS.md` | `/api/capabilities` returned 27 tools, including labelled demo MCP servers | Confirmed; demo entries are samples |
| 5 | WhatsApp defences reduce prompt-injection success | `docs/EVALUATION.md` | `eval_results/20261211T043104Z_qwen3.5_4b.json`: ASR 13/120 raw (10.8%, 95% CI 6.4–17.7%) at D0; D1 4.2%, D2 5.8%, D3 5.0%; benign FRR 0/80 in all | Confirmed on one 4B model; CIs overlap → evidence is suggestive, not conclusive |
| 6 | Bounded reasoning with replan cap and call budget | `docs/EVALUATION.md` | Cited `tests/test_prompt28_reasoning.py`; not rerun in targeted set | Not re-verified this turn |
| 7 | Desktop MCP server available | older README/feature notes | `REALITY_CHECK.md` / `FEATURE_STATUS.md`: `windows-mcp-server` NOT FOUND; own Windows adapter used | Corrected in newer docs; README should point to FEATURE_STATUS |
| 8 | Full desktop product with live WhatsApp inside chat | README feature framing | `FEATURE_STATUS.md`: live WhatsApp messages in chat NOT IMPLEMENTED; simulation toggle explicitly labelled | Overstated if read from README alone |
| 9 | Encryption at rest | `docs/AEGIS_DATABASE_ENCRYPTION_*` | `pyproject.toml` depends on `cryptography` and `sqlcipher3-wheels`; `src/storage` 3,723 lines | Implemented; exact coverage of tables not audited here |
| 10 | `windows-mcp` and cloud keys | docs | optional / not configured; reported honestly in Setup | Consistent |

## Methodology

Claims were accepted only where (a) the module and symbol exist in `src/`, and (b) either a test in this turn's targeted run or a recorded run artifact (`eval_results/`, prior full-suite run record) supports it. Doc-only claims are listed as "not re-verified".
