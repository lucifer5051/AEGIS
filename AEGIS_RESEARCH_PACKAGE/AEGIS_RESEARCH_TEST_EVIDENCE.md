# AEGIS_RESEARCH_TEST_EVIDENCE

## Run performed for this package (2026-12-17)

Command (from repository root, project venv, `PYTHONDONTWRITEBYTECODE=1 QT_QPA_PLATFORM=offscreen SAGE_TEST_FASTEXIT=1`):

```
python -m pytest -q -p no:cacheprovider --junitxml=AEGIS_RESEARCH_PACKAGE/results/targeted_pytest.xml \
  tests/test_fast_decision.py tests/test_fast_decision_routing.py tests/test_trust_core.py \
  tests/test_policy_configuration_system.py tests/test_tool_broker.py \
  tests/test_unified_memory_engine.py tests/test_whatsapp_eval.py \
  tests/test_whatsapp_security_hardening.py tests/test_gateway_trustcore.py
```

Result: **231 passed, 0 failed, 0 skipped, 10.33 s** (`results/targeted_pytest.xml`, chart `figures/targeted_tests.png`). Two of the requested files did not exist in `tests/` and were skipped by pytest as unrecognised paths in the same invocation without affecting the count.

## Recorded full-suite run (earlier on 2026-12-17, before this package; not rerun here)

`python -m pytest -q -p no:cacheprovider --durations=30` with the same venv and offscreen Qt: **1,779 passed, 1 skipped, 2 warnings in 379.08 s**. The wrapper exited 127 after the summary, matching the documented Windows Qt/Py_FinalizeEx teardown crash in `docs/KNOWN_ISSUES.md` (workaround env `SAGE_TEST_FASTEXIT=1`), not a test failure. No application code was changed by this package, so that result remains applicable to commit `8c9fa81`.

## Prior recorded targeted runs (same day, pre-package)

- `tests/test_fast_decision.py tests/test_fast_decision_routing.py tests/test_unified_memory_e…` — passed.
- `tests/test_request_understanding.py -q -rs` — passed.

## Reading the XML

`results/targeted_pytest.xml` is standard JUnit XML; per-class counts feed `figures/targeted_tests.png`.
