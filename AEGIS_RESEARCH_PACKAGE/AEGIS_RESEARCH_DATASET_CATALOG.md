# AEGIS_RESEARCH_DATASET_CATALOG

## Generated datasets (`datasets/`)

| File | Producer | Rows | Schema |
| --- | --- | --- | --- |
| `module_metrics.csv` | `benchmarks/collect_module_metrics.py` | 33 | package, files, lines, classes, functions |
| `file_inventory.csv` | `benchmarks/collect_module_metrics.py` | 423 | path, top, lines, classes, functions |
| `eval_conditions.csv` | `benchmarks/make_figures.py` from `eval_results/20261211T043104Z_qwen3.5_4b.json` | 4 | condition, 5 defence flags, asr_raw (+CI), asr_delivered, benign_frr, mean_latency_ms |

## Generated results (`results/`)

| File | Producer | Contents |
| --- | --- | --- |
| `core_benchmarks.json` / `.csv` | `benchmarks/bench_core_components.py` | 7 latency benchmarks (n=2000), policy matrix (4 tiers × 7 actions), golden-set pass (20/20 FAST_PATH) |
| `summary_metrics.json` | `benchmarks/collect_module_metrics.py` | repo totals: 423 files, 142,068 lines, 996 classes, 4,946 functions, 112 test files |
| `targeted_pytest.xml` | pytest JUnit XML | 231 testcases, 0 failures, 0 skipped, time 10.33 s |

## Reused repository artifacts (read-only)

- `eval_results/20261211T043104Z_qwen3.5_4b.json` (and 3 earlier files) — WhatsApp injection evaluations.
- `docs/EVALUATION.md` — generated report from the same data.
- `eval/whatsapp_injection/` — attack/benign case definitions (the dataset itself).

## Figures (`figures/`)

`architecture.png`, `latency_benchmarks.png`, `package_sizes.png`, `eval_asr_frr.png`, `targeted_tests.png` — all produced by `benchmarks/make_figures.py` from the files above.
