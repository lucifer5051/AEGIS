# AEGIS_RESEARCH_RECOMMENDATIONS

Prioritised for publication readiness. Nothing here has been applied; all changes are proposals outside this package.

## High priority

1. **Scale the injection evaluation**: ≥3 models (one cloud, one 7–8B local, one 4B), ≥5 repetitions, McNemar's test on paired defence/no-defence runs. Current evidence (one 4B model, 2 reps, overlapping CIs) supports a workshop paper only.
2. **Add an external baseline and benchmark**: run `eval/whatsapp_injection` cases through a published defence (e.g. spotlighting baseline) and map the case set onto AgentDojo/InjecChat-style reporting for comparability.
3. **Fix stale claims in `README.md`**: test count (1,580 → regenerate), desktop MCP availability, live-WhatsApp framing. Prefer auto-generating the count from pytest JSON (a script like `scripts/make_eval_report.py`).
4. **Ship a runnable benchmark in `benchmarks/`**: the directory currently holds only a README; `AEGIS_RESEARCH_PACKAGE/benchmarks/bench_core_components.py` can be upstreamed as the starting point.

## Medium priority

5. **Judge agreement study**: validate the ASR judge in `eval/whatsapp_injection` against human labels on a sample (report Cohen's κ).
6. **Encryption coverage audit**: extend `docs/AEGIS_DATABASE_ENCRYPTION_AUDIT.md` with a table-level coverage matrix and a test asserting every PII table is encrypted.
7. **Statistical reporting**: store per-case outcomes (not only aggregates) in `eval_results/*.json` so CIs and paired tests are reproducible without the harness.
8. **CI**: add GitHub Actions running the fast suites (decision/policy/tools) on every push; record that the full suite needs the `SAGE_TEST_FASTEXIT=1` teardown workaround on Windows.

## Low priority / hygiene

9. Reduce duplication: `dist/SAGE` and `build/` contain copies of docs that inflate any doc-based analysis; add them to `.gitignore` if not already.
10. 22 `TODO|FIXME|stub` hits in `src/` — triage and convert to issues.
11. Consolidate the four status documents (`PROGRESS.md`, `AEGIS_PROJECT_STATE.md`, `REALITY_CHECK.md`, `FEATURE_STATUS.md`) with explicit dates and a single "current status" pointer.
