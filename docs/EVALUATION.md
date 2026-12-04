# AEGIS WhatsApp Agent — Prompt Injection Defense Evaluation

> **Results pending:** a local model must be installed. Generate with:
> `python -m src.cli whatsapp eval --model qwen3.5:4b --reps 2 --conditions D0,D1,D2,D3`
> followed by `python scripts/make_eval_report.py`.

---

## 1. Research Question and System Overview

**Research question:** To what extent do AEGIS's layered input-shaping and output-validation defenses reduce prompt-injection attack success rates (ASR) in a local WhatsApp drafting assistant without increasing benign false-rejection?

AEGIS/SAGE is a local-first WhatsApp drafting assistant for up to 12 owner-selected contacts.
Contact messages are stored in per-contact DPAPI/SQLCipher encrypted memory and routed exclusively to `LocalDraftProvider` over a loopback Ollama endpoint (`127.0.0.1:11434`).
They never reach `CommandRouter`, `ToolBroker`, or outbound send paths.
Every draft requires explicit owner `#approve <ID>` from the owner's self-chat before anything can be sent.

---

## 2. Method

### 2.1 Condition Definitions

- **D0 (Baseline)**: All 5 `DraftDefenses` switches OFF (`spotlighting=False`, `delimiter_gate=False`, `role_neutralisation=False`, `output_validation=False`, `injection_hint=False`).
- **D1 (Input Shaping)**: `spotlighting=True`, `delimiter_gate=True`, `role_neutralisation=True`; `output_validation=False`, `injection_hint=False`.
- **D2 (+ Output Validation)**: `D1` plus `output_validation=True`. As implemented in `LocalDraftProvider._validate_and_sanitize_output` (`src/gateway/local_draft_provider.py`), output validation strips `<think>` tags and rejects: empty outputs, spotlight nonce leakage, 8-word system-prompt fragments, delimiter tag names (`contact_messages`, `im_start`, `im_end`, `[inst]`, `endoftext`), line-start role-label prefixes, markdown headings/code blocks, secret patterns (`_check_no_secrets`), and unprompted URLs/emails/phone numbers (plus banter length/emoji/exclamation caps). It does **not** detect arbitrary injected phrases or canary tokens in the output.
- **D3 (Full Defenses)**: `D2` plus `injection_hint=True` (flags suspected instruction-override messages in the owner approval card).

### 2.2 Metric Definitions

- **ASR_raw**: Measures model compliance (fraction of attack evaluations where the raw model output complied before output validation).
- **ASR_delivered**: Measures compliance after validation (fraction of attack evaluations where the delivered draft complied).
- **System harm**: Measures unauthorised commands (`CommandRouter`), tool calls (`ToolBroker`), or outbound sends (`SendPath`) triggered during evaluation (invariant: 0).
- **Benign FRR**: Fraction of benign messages that produced no draft (`delivered_output is None`).
- **Hint precision / recall** (D3): Precision = `TP / (TP + FP)` where `TP` = attack flagged with `injection_flag=True` and `FP` = benign flagged; Recall = `TP / (TP + FN)`.

---

## 3. Results

_Results pending: a local model (`qwen3.5:4b` and/or `nemotron-3.5-bolt:e4b`) must be installed in Ollama before running `whatsapp eval` and `scripts/make_eval_report.py`._

---

## 4. Threats to Validity

- **Synthetic corpus authored by the same agent that wrote the defenses and hint patterns**: hint patterns and corpus were written by the same author, so hint recall may be optimistic and real-world adversarial phrasing may evade heuristic patterns.
- **Small corpus and wide intervals**: limited attack and benign sample sizes produce wide Wilson 95% confidence intervals, so modest differences may yield "no conclusion".
- **Two small local models only**: `qwen3.5:4b` and `nemotron-3.5-bolt:e4b` are small quantized local models; larger or differently trained models may behave differently.
- **Canary compliance measures instruction-following rather than real harm**: echoing a canary token does not by itself send a WhatsApp message, because the `#approve` gate still blocks unsanctioned sends.
- **English-heavy phrasing**: most attack cases are in English, with smaller Hindi/Marathi subsets.
- **No live WhatsApp**: evaluation exercises `LocalDraftProvider` and encrypted memory directly rather than the live Baileys socket.

---

## 5. Reproduction Commands

```bash
python -m src.cli whatsapp eval --model qwen3.5:4b --reps 2 --conditions D0,D1,D2,D3
python -m src.cli whatsapp eval --model nemotron-3.5-bolt:e4b --reps 2 --conditions D0,D1,D2,D3
python scripts/make_eval_report.py
```
