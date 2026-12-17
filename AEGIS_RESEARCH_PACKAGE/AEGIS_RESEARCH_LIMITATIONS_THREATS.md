# AEGIS_RESEARCH_LIMITATIONS_THREATS

## Internal validity

- Microbenchmarks ran once in a single warm process on a consumer Windows laptop; p99/max values include scheduler noise. Reported medians/p95 are the robust statistics.
- Stub-provider benchmark measures framework overhead only; conclusions about end-to-end latency are dominated by model generation (886–1,223 ms mean in the eval).
- The doc-vs-code audit used targeted tests (231) plus recorded runs, not a fresh full-suite rerun; pytest attributions in `docs/EVALUATION.md` for reasoning/forge tests were not re-executed.

## External validity

- Injection evaluation uses one model (`qwen3.5:4b`) on one machine; effects may differ for larger or instruction-tuned models.
- WhatsApp attack set is repository-specific (120 attack / 80 benign cases), not a public benchmark.
- Windows-only desktop control layer; cross-platform behaviour untested.

## Construct validity

- ASR is judged by the harness's own detection logic (`eval/whatsapp_injection`); judge agreement (human or LLM cross-check) was not measured here.
- "Benign FRR = 0" has an upper CI of 4.6% at n=80 — absence of refusals is not proof of zero refusal rate.

## Reliability

- The full pytest suite shows a documented Windows teardown crash (exit 127 / -1073740791) after the summary; mitigated by `SAGE_TEST_FASTEXIT=1` (docs/KNOWN_ISSUES.md). Papers citing "all tests pass" should note the harness quirk.
- Test counts drift quickly (1,580 in README vs 1,779 recorded); cite the commit hash with any count.

## Open engineering gaps (from docs, verified as documented-only)

- Live WhatsApp messages inside the desktop chat UI: not implemented (FEATURE_STATUS.md).
- `windows-mcp` server integration: absent on this machine; SAGE's own adapter used.
- Hardware benchmark subsystem: specification exists, no runnable benchmark shipped.
