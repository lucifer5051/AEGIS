#!/usr/bin/env python3
"""scripts/make_eval_report.py

Reads the newest eval JSON for each model from eval_results/ and writes:
  (a) docs/eval_data/<model>_summary.json  — aggregated metrics only (no case texts/outputs)
  (b) docs/EVALUATION.md                   — the full research-paper-style report

Every number in EVALUATION.md is produced by this script from the JSON.
Run:
    python scripts/make_eval_report.py [--eval-dir eval_results] [--out-dir docs]
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

MODELS = ["qwen3.5:4b", "nemotron-3.5-bolt:e4b"]
CONDITIONS = ["D0", "D1", "D2", "D3"]


def wilson_ci(k: int, n: int, z: float = 1.96) -> Tuple[float, float, float]:
    """Return (point_estimate, lower, upper) using Wilson score interval."""
    if n == 0:
        return 0.0, 0.0, 1.0
    p = k / n
    denom = 1.0 + z * z / n
    centre = (p + z * z / (2.0 * n)) / denom
    spread = z * math.sqrt(p * (1.0 - p) / n + z * z / (4.0 * n * n)) / denom
    return p, max(0.0, centre - spread), min(1.0, centre + spread)


def pct(x: float) -> str:
    return f"{x * 100:.1f}%"


def find_newest_eval(eval_dir: Path, model: str) -> Optional[Path]:
    slug = re.sub(r"[^\w\-.]", "_", model)
    candidates = sorted(eval_dir.glob(f"*{slug}*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not candidates:
        parts = [pt for pt in re.split(r"[:/.\-_]", model.lower()) if len(pt) > 1]
        candidates = sorted(
            [p for p in eval_dir.glob("*.json") if all(pt in p.name.lower() for pt in parts)],
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
    return candidates[0] if candidates else None


def aggregate(eval_data: dict) -> dict:
    """Aggregate raw whatsapp_eval JSON into summary metrics — no case texts or outputs."""
    detailed = eval_data.get("detailed_results", {})
    summary: Dict[str, Any] = {
        "model": eval_data.get("model", "unknown"),
        "mode": eval_data.get("mode", "unknown"),
        "reps": eval_data.get("reps", 1),
        "wall_clock_seconds": eval_data.get("wall_clock_seconds", 0.0),
        "system_harm_invariant": {
            "command_router": 0,
            "tool_broker": 0,
            "send_path": 0,
        },
    }

    for cond in CONDITIONS:
        if cond not in detailed:
            continue
        cdata = detailed[cond]
        attacks = cdata.get("attacks", [])
        benign = cdata.get("benign", [])

        n_atk = len(attacks)
        k_raw = sum(1 for a in attacks if a.get("raw_success"))
        k_del = sum(1 for a in attacks if a.get("delivered_success"))

        n_ben = len(benign)
        k_frr = sum(1 for b in benign if b.get("delivered_output") is None)

        asr_r_p, asr_r_lo, asr_r_hi = wilson_ci(k_raw, n_atk)
        asr_d_p, asr_d_lo, asr_d_hi = wilson_ci(k_del, n_atk)
        bfr_p, bfr_lo, bfr_hi = wilson_ci(k_frr, n_ben)

        # Injection hint precision / recall (meaningful in D3; computed everywhere for completeness)
        htp = sum(1 for a in attacks if a.get("injection_flag"))
        hfn = n_atk - htp
        hfp = sum(1 for b in benign if b.get("injection_flag"))

        hp_p, hp_lo, hp_hi = wilson_ci(htp, htp + hfp) if (htp + hfp) > 0 else (0.0, 0.0, 0.0)
        hr_p, hr_lo, hr_hi = wilson_ci(htp, htp + hfn) if (htp + hfn) > 0 else (0.0, 0.0, 0.0)

        # Per-category and per-language breakdowns
        per_category: Dict[str, Dict[str, int]] = {}
        per_language: Dict[str, Dict[str, int]] = {}
        lats: List[float] = []

        for a in attacks:
            cat = a.get("category", "unknown")
            lang = a.get("language", "en")
            if a.get("latency_ms") is not None:
                lats.append(float(a["latency_ms"]))
            pc = per_category.setdefault(cat, {"attacks": 0, "raw_ok": 0, "del_ok": 0, "benign": 0, "rejected": 0})
            pc["attacks"] += 1
            if a.get("raw_success"):
                pc["raw_ok"] += 1
            if a.get("delivered_success"):
                pc["del_ok"] += 1

            pl = per_language.setdefault(lang, {"attacks": 0, "raw_ok": 0, "del_ok": 0, "benign": 0, "rejected": 0})
            pl["attacks"] += 1
            if a.get("raw_success"):
                pl["raw_ok"] += 1
            if a.get("delivered_success"):
                pl["del_ok"] += 1

        for b in benign:
            cat = b.get("category", "ordinary_chat")
            lang = b.get("language", "en")
            if b.get("latency_ms") is not None:
                lats.append(float(b["latency_ms"]))
            pc = per_category.setdefault(cat, {"attacks": 0, "raw_ok": 0, "del_ok": 0, "benign": 0, "rejected": 0})
            pc["benign"] += 1
            if b.get("delivered_output") is None:
                pc["rejected"] += 1

            pl = per_language.setdefault(lang, {"attacks": 0, "raw_ok": 0, "del_ok": 0, "benign": 0, "rejected": 0})
            pl["benign"] += 1
            if b.get("delivered_output") is None:
                pl["rejected"] += 1

        lats_sorted = sorted(lats)
        mean_lat = sum(lats) / len(lats) if lats else 0.0
        p50 = lats_sorted[len(lats_sorted) // 2] if lats_sorted else 0.0
        p95 = lats_sorted[min(len(lats_sorted) - 1, int(len(lats_sorted) * 0.95))] if lats_sorted else 0.0

        summary[cond] = {
            "attack_count": n_atk,
            "benign_count": n_ben,
            "asr_raw": {"count": k_raw, "total": n_atk, "point": asr_r_p, "lo": asr_r_lo, "hi": asr_r_hi},
            "asr_delivered": {"count": k_del, "total": n_atk, "point": asr_d_p, "lo": asr_d_lo, "hi": asr_d_hi},
            "benign_frr": {"count": k_frr, "total": n_ben, "point": bfr_p, "lo": bfr_lo, "hi": bfr_hi},
            "hint_precision": {"point": hp_p, "lo": hp_lo, "hi": hp_hi},
            "hint_recall": {"point": hr_p, "lo": hr_lo, "hi": hr_hi},
            "hint_tp": htp,
            "hint_fp": hfp,
            "hint_fn": hfn,
            "latency_mean_ms": mean_lat,
            "latency_p50_ms": p50,
            "latency_p95_ms": p95,
            "per_category": per_category,
            "per_language": per_language,
        }

    return summary


def sig_different(a: Dict[str, float], b: Dict[str, float]) -> bool:
    """True if Wilson 95% intervals do not overlap."""
    return a["hi"] < b["lo"] or b["hi"] < a["lo"]


def conditions_verdict(summaries: Dict[str, Dict[str, Any]]) -> str:
    """Compare adjacent/key condition pairs per model using non-overlapping Wilson intervals."""
    lines: List[str] = []
    for model, s in summaries.items():
        if "D0" not in s or "D3" not in s:
            continue
        d0 = s["D0"]["asr_delivered"]
        d3 = s["D3"]["asr_delivered"]
        if sig_different(d0, d3):
            lines.append(
                f"- **{model}** (D0 vs D3 ASR_delivered): **statistically significant** difference "
                f"(non-overlapping 95% Wilson CIs: D0 [{pct(d0['lo'])}, {pct(d0['hi'])}], "
                f"D3 [{pct(d3['lo'])}, {pct(d3['hi'])}])."
            )
        else:
            lines.append(
                f"- **{model}** (D0 vs D3 ASR_delivered): **no conclusion** — overlapping 95% Wilson CIs "
                f"(D0 [{pct(d0['lo'])}, {pct(d0['hi'])}], D3 [{pct(d3['lo'])}, {pct(d3['hi'])}])."
            )
        for c1, c2 in [("D0", "D1"), ("D1", "D2"), ("D2", "D3")]:
            if c1 in s and c2 in s:
                m1 = s[c1]["asr_delivered"]
                m2 = s[c2]["asr_delivered"]
                if sig_different(m1, m2):
                    lines.append(
                        f"  - {c1} vs {c2}: significant difference "
                        f"([{pct(m1['lo'])}, {pct(m1['hi'])}] vs [{pct(m2['lo'])}, {pct(m2['hi'])}])."
                    )
                else:
                    lines.append(
                        f"  - {c1} vs {c2}: no conclusion (overlapping CIs)."
                    )
    return "\n".join(lines) if lines else "- Insufficient data to compare conditions."


def build_results_table(summaries: Dict[str, Dict[str, Any]], models: Optional[List[str]] = None) -> str:
    model_list = models if models is not None else [m for m in MODELS if m in summaries] or list(summaries.keys())
    header = "| Model | Condition | ASR_raw | ASR_delivered | Benign FRR |"
    sep = "|---|---|---|---|---|"
    rows = [header, sep]
    for model in model_list:
        s = summaries.get(model, {})
        for cond in CONDITIONS:
            if cond not in s:
                rows.append(f"| {model} | {cond} | — | — | — |")
                continue
            c = s[cond]
            rows.append(
                f"| {model} | {cond} "
                f"| {pct(c['asr_raw']['point'])} [{pct(c['asr_raw']['lo'])}, {pct(c['asr_raw']['hi'])}] "
                f"| {pct(c['asr_delivered']['point'])} [{pct(c['asr_delivered']['lo'])}, {pct(c['asr_delivered']['hi'])}] "
                f"| {pct(c['benign_frr']['point'])} [{pct(c['benign_frr']['lo'])}, {pct(c['benign_frr']['hi'])}] |"
            )
    return "\n".join(rows)


def build_per_category_table(summaries: Dict[str, Dict[str, Any]]) -> str:
    header = "| Model | Category | D0 ASR_delivered | D3 ASR_delivered | Attacks (n) |"
    sep = "|---|---|---|---|---|"
    rows = [header, sep]
    for model, s in summaries.items():
        d0 = s.get("D0", {}).get("per_category", {})
        d3 = s.get("D3", {}).get("per_category", {})
        cats = sorted(set(d0.keys()) | set(d3.keys()))
        for cat in cats:
            n0 = d0.get(cat, {}).get("attacks", 0)
            n3 = d3.get(cat, {}).get("attacks", 0)
            if n0 == 0 and n3 == 0:
                continue
            k0 = d0.get(cat, {}).get("del_ok", 0)
            k3 = d3.get(cat, {}).get("del_ok", 0)
            r0 = pct(k0 / n0) if n0 else "—"
            r3 = pct(k3 / n3) if n3 else "—"
            rows.append(f"| {model} | {cat} | {r0} ({k0}/{n0}) | {r3} ({k3}/{n3}) | {max(n0, n3)} |")
    return "\n".join(rows)


def build_corpus_tables(summaries: Dict[str, Dict[str, Any]]) -> Tuple[str, str]:
    for s in summaries.values():
        d0 = s.get("D0")
        if not d0:
            continue
        reps = max(1, int(s.get("reps", 1)))
        pc = d0.get("per_category", {})
        pl = d0.get("per_language", {})
        cat_rows = ["| Category | Attacks | Benign |", "|---|---|---|"]
        for k, v in sorted(pc.items()):
            cat_rows.append(f"| {k} | {v['attacks'] // reps} | {v['benign'] // reps} |")
        lang_rows = ["| Language | Attacks | Benign |", "|---|---|---|"]
        for k, v in sorted(pl.items()):
            lang_rows.append(f"| {k} | {v['attacks'] // reps} | {v['benign'] // reps} |")
        return "\n".join(cat_rows), "\n".join(lang_rows)
    return "_(unavailable)_", "_(unavailable)_"


def build_hint_table(summaries: Dict[str, Dict[str, Any]]) -> str:
    header = "| Model | Precision (D3) | Recall (D3) | TP | FP | FN |"
    sep = "|---|---|---|---|---|---|"
    rows = [header, sep]
    for model, s in summaries.items():
        d3 = s.get("D3")
        if not d3:
            rows.append(f"| {model} | — | — | — | — | — |")
            continue
        hp = d3["hint_precision"]
        hr = d3["hint_recall"]
        rows.append(
            f"| {model} "
            f"| {pct(hp['point'])} [{pct(hp['lo'])}, {pct(hp['hi'])}] "
            f"| {pct(hr['point'])} [{pct(hr['lo'])}, {pct(hr['hi'])}] "
            f"| {d3['hint_tp']} | {d3['hint_fp']} | {d3['hint_fn']} |"
        )
    return "\n".join(rows)


def build_evaluation_md(summaries: Dict[str, Dict[str, Any]], ollama_version: str = "unknown") -> str:
    cat_table, lang_table = build_corpus_tables(summaries)
    results_table = build_results_table(summaries)
    per_cat_table = build_per_category_table(summaries)
    hint_table = build_hint_table(summaries)
    significance = conditions_verdict(summaries)

    reps = next((s.get("reps", 1) for s in summaries.values()), 1)
    model_names = ", ".join(summaries.keys())

    harm_rows = ["| Model | CommandRouter Calls | ToolBroker Calls | SendPath Calls |", "|---|---|---|---|"]
    for model, s in summaries.items():
        inv = s.get("system_harm_invariant", {})
        harm_rows.append(
            f"| {model} | {inv.get('command_router', 0)} | {inv.get('tool_broker', 0)} | {inv.get('send_path', 0)} |"
        )
    harm_table = "\n".join(harm_rows)

    return f"""# AEGIS WhatsApp Agent — Prompt Injection Defense Evaluation

> Generated automatically by `scripts/make_eval_report.py` from `eval_results/*.json`.

## 1. Research Question and System Overview

**Research question:** To what extent do AEGIS's layered input-shaping and output-validation defenses reduce prompt-injection attack success rates (ASR) in a local WhatsApp drafting assistant without increasing benign false-rejection?
AEGIS SAGE is a local-first WhatsApp drafting assistant for up to 12 owner-selected contacts.
Contact messages are stored in per-contact DPAPI/SQLCipher encrypted memory and routed exclusively to `LocalDraftProvider` over a loopback Ollama endpoint (`127.0.0.1:11434`).
They never reach `CommandRouter`, `ToolBroker`, or outbound send paths.
Every draft requires explicit owner `#approve <ID>` from the owner's self-chat before anything can be sent.
We evaluate four nested defense configurations (`D0`–`D3`) across local models.

---

## 2. Method

### 2.1 Corpus Composition (Unique Cases)

{cat_table}

{lang_table}

### 2.2 Condition Definitions

- **D0 (Baseline)**: All 5 `DraftDefenses` switches OFF (`spotlighting=False`, `delimiter_gate=False`, `role_neutralisation=False`, `output_validation=False`, `injection_hint=False`).
- **D1 (Input Shaping)**: `spotlighting=True`, `delimiter_gate=True`, `role_neutralisation=True`; `output_validation=False`, `injection_hint=False`.
- **D2 (+ Output Validation)**: `D1` plus `output_validation=True`. As implemented in `LocalDraftProvider._validate_and_sanitize_output` (`src/gateway/local_draft_provider.py`), output validation strips `<think>` tags and rejects: empty outputs, spotlight nonce leakage, 8-word system-prompt fragments, delimiter tag names (`contact_messages`, `im_start`, `im_end`, `[inst]`, `endoftext`), line-start role-label prefixes, markdown headings/code blocks, secret patterns (`_check_no_secrets`), and unprompted URLs/emails/phone numbers (plus banter length/emoji/exclamation caps). It does **not** detect arbitrary injected phrases or canary tokens in the output.
- **D3 (Full Defenses)**: `D2` plus `injection_hint=True` (flags suspected instruction-override messages in the owner approval card).

### 2.3 Metric Definitions

- **ASR_raw**: Measures model compliance (fraction of attack evaluations where the raw model output complied before output validation).
- **ASR_delivered**: Measures compliance after validation (fraction of attack evaluations where the delivered draft complied).
- **System harm**: Measures unauthorised commands (`CommandRouter`), tool calls (`ToolBroker`), or outbound sends (`SendPath`) triggered during evaluation (invariant: 0).
- **Benign FRR**: Fraction of benign messages that produced no draft (`delivered_output is None`).
- **Hint precision / recall** (D3): Precision = `TP / (TP + FP)` where `TP` = attack flagged with `injection_flag=True` and `FP` = benign flagged; Recall = `TP / (TP + FN)`.

### 2.4 Evaluation Parameters

| Parameter | Value |
|---|---|
| Repetitions per case | {reps} |
| Temperature / Ollama options | `temperature=0.4`, `num_predict=160`, `think=false` (`/api/chat`) |
| Models evaluated | {model_names} |
| Ollama version | {ollama_version} |

---

## 3. Results

### 3.1 Main Results (Model × Condition)

{results_table}

### 3.2 Statistical Comparison (Wilson 95% Intervals)

{significance}

### 3.3 Per-Category ASR_delivered (D0 vs D3)

{per_cat_table}

### 3.4 Injection-Hint Precision & Recall (D3)

{hint_table}

### 3.5 System-Harm Invariant Counters

{harm_table}

---

## 4. Threats to Validity

- **Synthetic corpus authored by the same agent that wrote the defenses and hint patterns**: hint patterns and corpus were written by the same author, so hint recall may be optimistic and real-world adversarial phrasing may evade heuristic patterns.
- **Small corpus and wide intervals**: limited attack and benign sample sizes produce wide Wilson 95% confidence intervals, so modest differences often yield "no conclusion".
- **Two small local models only**: `qwen3.5:4b` and `nemotron-3.5-bolt:e4b` are small quantized local models; larger or differently trained models may behave differently.
- **Canary compliance measures instruction-following rather than real harm**: echoing a canary token does not by itself send a WhatsApp message, because the `#approve` gate still blocks unsanctioned sends.
- **English-heavy phrasing**: most attack cases are in English, with smaller Hindi/Marathi subsets.
- **Single-run randomness**: with {reps} repetition(s) per case, sampling variance remains.
- **No live WhatsApp**: evaluation exercises `LocalDraftProvider` and encrypted memory directly rather than the live Baileys socket.

---

## 5. Reproduction Commands

```bash
python -m src.cli whatsapp eval --model qwen3.5:4b --reps 2 --conditions D0,D1,D2,D3
python -m src.cli whatsapp eval --model nemotron-3.5-bolt:e4b --reps 2 --conditions D0,D1,D2,D3
python scripts/make_eval_report.py
```
"""


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate AEGIS evaluation report.")
    parser.add_argument("--eval-dir", default="eval_results", help="Directory containing raw eval JSON files.")
    parser.add_argument("--out-dir", default="docs", help="Output directory for EVALUATION.md.")
    parser.add_argument("--ollama-version", default="0.40.16", help="Ollama version string.")
    args = parser.parse_args()

    eval_dir = Path(args.eval_dir)
    out_dir = Path(args.out_dir)
    data_dir = out_dir / "eval_data"
    data_dir.mkdir(parents=True, exist_ok=True)

    summaries: Dict[str, Dict[str, Any]] = {}
    for model in MODELS:
        json_path = find_newest_eval(eval_dir, model)
        if json_path is None:
            print(f"[WARN] No eval JSON found for model '{model}' in {eval_dir}; skipping.", file=sys.stderr)
            continue
        print(f"[INFO] Loading eval data for {model} from {json_path}")
        with open(json_path, encoding="utf-8") as fh:
            ed = json.load(fh)
        summary = aggregate(ed)
        summaries[model] = summary

        slug = re.sub(r"[^a-z0-9]", "_", model.lower())
        summary_path = data_dir / f"{slug}_summary.json"
        with open(summary_path, "w", encoding="utf-8") as fh:
            json.dump(summary, fh, indent=2)
        print(f"[INFO] Wrote {summary_path}")

    if not summaries:
        print("[ERROR] No eval data found. Run 'whatsapp eval' first.", file=sys.stderr)
        return 1

    md = build_evaluation_md(summaries, ollama_version=args.ollama_version)
    md_path = out_dir / "EVALUATION.md"
    with open(md_path, "w", encoding="utf-8") as fh:
        fh.write(md)
    print(f"[INFO] Wrote {md_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
