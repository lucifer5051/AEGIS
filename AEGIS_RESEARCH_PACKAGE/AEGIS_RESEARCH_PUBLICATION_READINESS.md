# AEGIS_RESEARCH_PUBLICATION_READINESS

## What the repository can support today

1. **Systems paper / demo track**: a local-first agent with measured negligible policy overhead (µs-scale) and a full test suite (1,779 tests recorded). Evidence: benchmarks in this package, test record.
2. **Workshop paper on layered prompt-injection mitigation with honest residual risk**: ASR 10.8% → 4.2–5.8% with 0% benign FRR on one 4B model, with CIs reported. Framing must be "mitigation reduces ASR by ~2–2.5×, point estimate; CIs overlap".

## What it cannot support today (blocks a strong venue)

1. Single model, single machine, 2 reps: no variance across models (no GPT/Claude/Llama-8B+ runs), no seed variation.
2. Overlapping CIs: no significance testing; n=120 attacks is small.
3. No comparison to baselines (no-defense D0 is the only comparator; no CaMeL/AgentDojo/spotlighting-baseline numbers).
4. No standard benchmark adoption (AgentDojo, InjecAgent, DIBench) — evaluation is repository-specific.
5. Test-count claims in `README.md` (1,580) are stale versus the recorded 1,779.
6. No upstream runnable performance benchmark suite in `benchmarks/` (this package adds one under the `AEGIS_RESEARCH_` namespace only).

## Suggested contribution framing

"A policy-gated, local-first agent architecture where untrusted-content defences and an approval-based action gate reduce successful prompt-injection rate on a WhatsApp channel from 10.8% to 4.2–5.8% (n=120, 95% CI overlapping) at zero benign refusal, with per-action policy overhead below 6 µs." — defensible as a short/systems paper after adding multi-model runs and significance tests.

## Checklist before submission

- [ ] Rerun eval with ≥3 models and ≥5 reps; report Wilson CIs and a paired test (McNemar).
- [ ] Add at least one external baseline (no-defence plus one published defence).
- [ ] Update README test counts or auto-generate them.
- [ ] Replace "works" claims with links to `docs/FEATURE_STATUS.md` dates.
- [ ] Archive: tag commit `8c9fa81`, record environment (Windows, Python 3.14.3, qwen3.5:4b).
