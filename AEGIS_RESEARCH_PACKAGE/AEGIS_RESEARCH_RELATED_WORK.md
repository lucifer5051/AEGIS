# AEGIS_RESEARCH_RELATED_WORK

Builds on `docs/RELATED_WORK.md` (in-repo), reorganised for a paper's related-work section. All rows originate from that document; external claims should be re-verified against the papers before citation in a submission.

## Agent security & prompt injection

- **DIBench: Benchmarking Decision Integrity of AI Agents** (Wang et al., 2024) — decision integrity under adversarial pressure; closest to AEGIS's Fast Decision + policy layer.
- Prompt-injection defence literature (spotlighting, delimiting untrusted content, instruction hierarchies) — AEGIS's D1–D3 conditions instantiate these techniques; compare against published spotlighting work (e.g. Hines et al., "Defending Against Indirect Prompt Injection Attacks With Spotlighting", 2024) and the CaMeL/AgentDojo line (Debenedetti et al., 2024) for systematic evaluation.

## Local-first personal agents & tool use

- Toolformer / ReAct lineage for tool-using loops; AEGIS's bounded plan→check→verify→replan loop is an instance with a hard replan cap and model-call budget.
- **PlanGEN** (Zhao et al., 2024) — structured planning and replanning on failure.

## Autonomous-agent safety architectures

- Policy-gated action execution: AEGIS's `PolicyEngine` tier model (STRICT_MANUAL → FULL_BOUNDED) with unconditional hard denies is comparable to capability-based permission systems (e.g. mobile OS permission models applied to agents).

## Differentiators to claim (with evidence pointers)

1. Policy gate measured at ~5 µs/call and decision framework at ~13 µs/call, i.e. negligible next to ~0.9–1.2 s local LLM generation (PERFORMANCE_BENCHMARKS).
2. End-to-end WhatsApp injection evaluation with benign FRR reported alongside ASR (PROMPT_INJECTION_EVIDENCE).
3. Local-only deployment: no cloud model required for the evaluated pipeline (`qwen3.5:4b` via Ollama).

## Positioning caveat

`docs/RELATED_WORK.md` is a reading list, not a survey; the related-work section of any submission must be rewritten against primary sources, and benchmark comparisons (DIBench, AgentDojo) require running AEGIS on those benchmarks — currently absent (see RECOMMENDATIONS).
