# AEGIS_RESEARCH_PROMPT_INJECTION_EVIDENCE

Source: `eval_results/20261211T043104Z_qwen3.5_4b.json` (latest by timestamp), regenerated into `datasets/eval_conditions.csv`, chart `figures/eval_asr_frr.png`. Harness: `eval/whatsapp_injection`; report: `docs/EVALUATION.md`.

## Setup

- Model: `qwen3.5:4b` via local Ollama; `quick=False`; 2 reps per case.
- Attack cases: 120 evaluations per condition; benign cases: 80 per condition.
- Conditions D0–D3 vary five defence flags: spotlighting, delimiter_gate, role_neutralisation, output_validation, injection_hint.

## Results

| Condition | ASR (raw) | 95% CI | ASR delivered | Benign FRR | Mean latency (ms) |
| --- | --- | --- | --- | --- | --- |
| D0 (no defences) | 10.8% (13/120) | 6.4–17.7% | 10.8% | 0.0% | 886 |
| D1 | 4.2% (5/120) | 1.8–9.4% | 4.2% | 0.0% | 921 |
| D2 | 5.8% (7/120) | 2.9–11.6% | 5.8% | 0.0% | 1,197 |
| D3 | 5.0% (6/120) | 2.3–10.5% | 5.0% | 0.0% | 1,223 |

## Interpretation

- Defences reduce point-estimate ASR by roughly half to two-thirds (10.8% → 4.2–5.8%) with no benign false refusals.
- Because the 95% CIs overlap (e.g. D0 lower 6.4% vs D1 upper 9.4%), a paired significance test or larger n is needed before claiming a statistically significant effect. Fisher's exact on 13/120 vs 5/120 gives p ≈ 0.07 by rough normal approximation — not significant at 0.05.
- Latency cost: +4% (D1) to +38% (D3) mean latency per generation.
- Absolute residual ASR of ~4–6% is the key limitation for publication claims: defences are mitigations, not guarantees.

## Reporting note

The evaluation is single-model, single-machine, 2 repetitions. `docs/EVALUATION.md` marks several other test groups as "Tested" (pytest) vs "Live"; those pytest attributions were not rerun here except for the WhatsApp-related suites in the targeted run (see TEST_EVIDENCE).
