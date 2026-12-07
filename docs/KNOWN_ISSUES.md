# Known Issues & Diagnostics

## 1. Windows Qt / C-Extension Teardown Isolation (`X1`)
- **Symptom**: Historically, combining `tests/test_desktop_app.py` (PySide6) with the full pytest suite in a single Windows process occasionally triggered an intermittent C-extension teardown exit code after tests completed.
- **Mitigation**: `scripts/run_tests.py` runs `tests/test_desktop_app.py` in an isolated pytest subprocess before running the remaining suite.
- **Diagnostic Hook**: `tests/conftest.py` provides a `SAGE_TEST_DIAG=1` `pytest_sessionfinish` hook that prints `exitstatus` and any non-main `live_threads` to `stderr`. Running `python -X faulthandler -X dev -m pytest -q -x` with `SAGE_TEST_DIAG=1` completed with `1414 passed, 3 skipped`, `exitstatus=0`, and `live_threads=[]`.

## 2. Real-Model Evaluation Stubs
- `docs/EVALUATION.md` and `docs/smoke/README.md` remain pending until a local Ollama model (e.g., `qwen3.5:4b`) is running for live evaluation.
