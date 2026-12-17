# AEGIS_RESEARCH_REPRODUCIBILITY

All commands run from the repository root `C:\Users\digvi\OneDrive\Desktop\project\AEGIS-main`, using the project virtual environment. Shell: Git Bash on Windows.

```bash
PY="<C>:/Users/digvi/.aegis/venv/Scripts/python.exe"   # project venv Python 3.14.3

# 1. Static metrics (module sizes, file inventory, summary)
PYTHONDONTWRITEBYTECODE=1 "$PY" AEGIS_RESEARCH_PACKAGE/benchmarks/collect_module_metrics.py
#   -> datasets/module_metrics.csv, datasets/file_inventory.csv, results/summary_metrics.json

# 2. Deterministic core microbenchmarks (n=2000 per benchmark)
PYTHONDONTWRITEBYTECODE=1 "$PY" AEGIS_RESEARCH_PACKAGE/benchmarks/bench_core_components.py
#   -> results/core_benchmarks.json, results/core_benchmarks.csv

# 3. Targeted regression suites
PYTHONDONTWRITEBYTECODE=1 QT_QPA_PLATFORM=offscreen SAGE_TEST_FASTEXIT=1 "$PY" -m pytest -q -p no:cacheprovider \
  --junitxml=AEGIS_RESEARCH_PACKAGE/results/targeted_pytest.xml \
  tests/test_fast_decision.py tests/test_fast_decision_routing.py tests/test_trust_core.py \
  tests/test_policy_configuration_system.py tests/test_tool_broker.py \
  tests/test_unified_memory_engine.py tests/test_whatsapp_eval.py \
  tests/test_whatsapp_security_hardening.py tests/test_gateway_trustcore.py

# 4. Figures + derived eval table (requires matplotlib in the venv)
PYTHONDONTWRITEBYTECODE=1 "$PY" AEGIS_RESEARCH_PACKAGE/benchmarks/make_figures.py
#   -> figures/*.png, datasets/eval_conditions.csv
```

Environment recorded: Windows 11 (win32), 16 CPUs / 16 GB RAM, Python 3.14.3, commit `8c9fa81` (2026-12-17), local Ollama `qwen3.5:4b` for the pre-existing eval artifacts.

Notes:
- `SAGE_TEST_FASTEXIT=1` avoids the documented Windows teardown crash (docs/KNOWN_ISSUES.md).
- Figures need `matplotlib`; if absent, install it in the venv (`pip install matplotlib`) — it was present here.
- The injection evaluation itself (`eval/whatsapp_injection`) requires a running Ollama server; reruns will not match to the digit because of model sampling, so the archived `eval_results/*.json` files are the canonical evidence.
- Expected values for format checks: `results/summary_metrics.json` reports 423 files / 142,068 lines on this commit; `targeted_pytest.xml` reports 231 testcases, 0 failures.
