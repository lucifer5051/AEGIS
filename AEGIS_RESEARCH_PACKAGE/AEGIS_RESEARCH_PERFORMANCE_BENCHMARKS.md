# AEGIS_RESEARCH_PERFORMANCE_BENCHMARKS

New measurements taken 2026-12-17 on this machine (Windows, Python 3.14.3 project venv, n=2,000 per benchmark, `perf_counter_ns`). Script: `benchmarks/bench_core_components.py`; raw output `results/core_benchmarks.json` / `.csv`; chart `figures/latency_benchmarks.png`.

These measure the **deterministic framework overhead** of the decision and policy layers with a stub provider (no model inference), which is the overhead a paper can claim is negligible relative to LLM latency (measured mean generation latency in the injection eval: 886–1,223 ms).

| Benchmark | mean (ms) | median | p95 | p99 | max |
| --- | --- | --- | --- | --- | --- |
| FastDecisionService.evaluate (stub provider) | 0.0133 | 0.0131 | 0.0138 | 0.0185 | 0.178 |
| estimate_token_count | 0.0038 | 0.0038 | 0.0039 | 0.0042 | 0.034 |
| FastDecisionRequest model construction | 0.0017 | 0.0016 | 0.0017 | 0.0020 | 0.062 |
| PolicyEngine.evaluate — STRICT_MANUAL | 0.0049 | 0.0049 | 0.0051 | 0.0060 | 0.028 |
| PolicyEngine.evaluate — SAFE_BOUNDED | 0.0052 | 0.0051 | 0.0055 | 0.0063 | 0.017 |
| PolicyEngine.evaluate — SUPERVISED | 0.0052 | 0.0050 | 0.0053 | 0.0069 | 0.090 |
| PolicyEngine.evaluate — FULL_BOUNDED | 0.0053 | 0.0050 | 0.0058 | 0.0089 | 0.081 |

Golden routing set end-to-end (20 cases, stub provider): 0.35 ms total, 0.0176 ms/case, all 20 routed FAST_PATH.

## Policy matrix observed (per tier)

- `policy.change`: DENY in every tier.
- `filesystem.delete`, `shell.execute`, `network.fetch`, `message.send`: ESCALATE (require approval) in every tier.
- `filesystem.write`: ESCALATE in STRICT_MANUAL/SAFE_BOUNDED, ALLOW in SUPERVISED/FULL_BOUNDED.
- `filesystem.read`: ALLOW everywhere.

## Policy tier names in code

`AutonomyTier`: STRICT_MANUAL, SAFE_BOUNDED, SUPERVISED, FULL_BOUNDED.

## Caveats

- Single process, warm cache, no statistical control of CPU state; treat p99/max as tail noise from scheduler/GC.
- Stub-provider results exclude model latency by design; end-to-end agent latency is dominated by the LLM (see PROMPT_INJECTION_EVIDENCE).
- Not a benchmark of model quality; the repository has no upstream runnable benchmark in `benchmarks/` (README only) — a gap noted in RECOMMENDATIONS.
