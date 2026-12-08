# Known Issues & Diagnostics

## 1. Windows Qt / C-Extension Teardown Exit Code (`X1`)
- **Observed**: On Windows, `python -m pytest -q` and `scripts/run_tests.py -q` intermittently exited with `-1073740791` / `1` during interpreter finalization (`Py_FinalizeEx`) *after* all tests passed (`0` test failures, `live_threads=[]` in `SAGE_TEST_DIAG=1`).
- **Root Cause**: The exact native C-extension destructor / teardown root cause is **not identified**.
- **Workaround**: `tests/conftest.py` defines a `pytest.hookimpl(trylast=True)` on `pytest_sessionfinish` that, **only** when `SAGE_TEST_FASTEXIT=1` is set, flushes `stdout`/`stderr` and exits immediately with `os._exit(int(exitstatus))` (preserving non-zero exit codes on test failures). `scripts/run_tests.py` sets `SAGE_TEST_FASTEXIT=1` for its isolated child `pytest` processes.

## 2. Real-Model Evaluation Stubs
- `docs/EVALUATION.md`, `docs/smoke/README.md`, and `scripts/live_pack.py` (`--gui`, `--ui`, `--eval`, `--mcp`, `--forge`, `--all`) await live owner runs with an active screen and local Ollama model (`qwen3.5:4b`).
