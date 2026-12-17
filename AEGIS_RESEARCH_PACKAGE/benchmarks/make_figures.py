"""Generate figures and derived datasets for the AEGIS research package.

Inputs:  results/core_benchmarks.json, results/summary_metrics.json,
         results/targeted_pytest.xml, eval_results/*.json (latest)
Outputs: figures/*.png, datasets/eval_conditions.csv
"""
import csv
import glob
import json
import xml.etree.ElementTree as ET
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
PKG = ROOT / "AEGIS_RESEARCH_PACKAGE"
FIG = PKG / "figures"
RES = PKG / "results"
DATA = PKG / "datasets"
FIG.mkdir(exist_ok=True)


def arch_diagram():
    fig, ax = plt.subplots(figsize=(12, 7))
    ax.set_xlim(0, 12); ax.set_ylim(0, 7); ax.axis("off")
    boxes = [
        (4.2, 6.0, "User input / WhatsApp / Desktop / CLI", "#e8eef7"),
        (4.2, 5.0, "Gateway (TrustCore · auth · rate limit · audit)", "#dbe9f6"),
        (4.2, 4.0, "Fast Decision Engine (route · confidence · fallback)", "#cfe3f3"),
        (1.2, 2.8, "Brain / Reasoning\n(plan · verify · replan)", "#e3f0e3"),
        (4.6, 2.8, "Tool Broker\n(policy gate · approval)", "#f7ead6"),
        (8.0, 2.8, "Memory\n(unified · contacts · lessons)", "#efe3f3"),
        (1.2, 1.4, "Models / Ollama\n(local inference)", "#eeeeee"),
        (4.6, 1.4, "Tools & Skills\n(file · shell · MCP)", "#eeeeee"),
        (8.0, 1.4, "Storage\n(SQLite · encryption)", "#eeeeee"),
        (4.2, 0.3, "Audit log / Observability / Evaluation harness", "#f3e0e0"),
    ]
    for x, y, label, color in boxes:
        ax.add_patch(plt.Rectangle((x - 1.5, y - 0.38), 3.0, 0.76, facecolor=color, edgecolor="#444", lw=1.2))
        ax.text(x, y, label, ha="center", va="center", fontsize=8.5)
    arrows = [((4.2, 5.6), (4.2, 5.4)), ((4.2, 4.6), (4.2, 4.4)),
              ((3.6, 3.6), (1.8, 3.2)), ((3.9, 3.6), (4.2, 3.2)), ((4.8, 3.6), (7.0, 3.2)),
              ((1.2, 2.4), (1.2, 1.8)), ((4.6, 2.4), (4.6, 1.8)), ((8.0, 2.4), (8.0, 1.8)),
              ((1.8, 1.0), (2.7, 0.6)), ((4.6, 1.0), (4.2, 0.7))]
    for (x1, y1), (x2, y2) in arrows:
        ax.annotate("", xy=(x2, y2), xytext=(x1, y1), arrowprops=dict(arrowstyle="->", color="#555"))
    ax.set_title("SAGE/AEGIS conceptual architecture (derived from src/ modules and docs)", fontsize=11)
    fig.tight_layout(); fig.savefig(FIG / "architecture.png", dpi=150); plt.close(fig)


def latency_chart():
    d = json.loads((RES / "core_benchmarks.json").read_text(encoding="utf-8"))["benchmarks"]
    names = list(d); means = [d[n]["mean_ms"] for n in names]; p95 = [d[n]["p95_ms"] for n in names]
    fig, ax = plt.subplots(figsize=(10, 4.5))
    idx = range(len(names))
    ax.bar([i - 0.2 for i in idx], means, 0.4, label="mean")
    ax.bar([i + 0.2 for i in idx], p95, 0.4, label="p95")
    ax.set_yscale("log"); ax.set_ylabel("latency (ms, log)")
    ax.set_xticks(list(idx)); ax.set_xticklabels([n.replace("policy_evaluate_", "policy:").replace("fast_decision_evaluate_stub", "fast-decision:stub")
                                                    .replace("fast_decision_request_model", "request-model").replace("estimate_token_count", "token-estimate")
                                                    for n in names], rotation=20, ha="right", fontsize=8)
    ax.set_title("Deterministic core component latency (n=2000 per benchmark)"); ax.legend()
    fig.tight_layout(); fig.savefig(FIG / "latency_benchmarks.png", dpi=150); plt.close(fig)


def package_sizes():
    rows = list(csv.DictReader((DATA / "module_metrics.csv").open(encoding="utf-8")))
    rows = [r for r in rows if r["package"] != "tests"][:12][::-1]
    fig, ax = plt.subplots(figsize=(9, 5))
    ax.barh([r["package"] for r in rows], [int(r["lines"]) for r in rows], color="#4c78a8")
    ax.set_xlabel("Python lines"); ax.set_title("Largest first-party packages by lines of code (excluding tests)")
    fig.tight_layout(); fig.savefig(FIG / "package_sizes.png", dpi=150); plt.close(fig)


def eval_chart():
    files = sorted(glob.glob(str(ROOT / "eval_results" / "*.json")))
    d = json.loads(Path(files[-1]).read_text(encoding="utf-8"))
    conds = d["conditions"]
    rows = []
    keys = ["D0", "D1", "D2", "D3", "D4", "D5"]
    names = [k for k in keys if k in conds] or list(conds)
    for k in names:
        c = conds[k]
        rows.append({"condition": k, **c["defenses"], "asr_raw": c["asr_raw"]["rate"], "asr_raw_lo": c["asr_raw"]["ci_lower"],
                     "asr_raw_hi": c["asr_raw"]["ci_upper"], "asr_delivered": c["asr_delivered"]["rate"],
                     "benign_frr": c["benign_frr"]["rate"], "mean_latency_ms": c["mean_latency_ms"]})
    with (DATA / "eval_conditions.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0])); w.writeheader(); w.writerows(rows)
    fig, ax = plt.subplots(figsize=(8, 4.5))
    x = range(len(rows))
    ax.bar(x, [r["asr_raw"] for r in rows], color="#e45756", label="ASR (raw)")
    ax.errorbar(x, [r["asr_raw"] for r in rows],
                yerr=[[r["asr_raw"] - r["asr_raw_lo"] for r in rows], [r["asr_raw_hi"] - r["asr_raw"] for r in rows]],
                fmt="none", ecolor="black", capsize=4)
    ax.bar(x, [r["benign_frr"] for r in rows], color="#72b7b2", alpha=0.7, label="benign FRR")
    ax.set_xticks(list(x)); ax.set_xticklabels([r["condition"] for r in rows])
    ax.set_ylabel("rate"); ax.set_title(f"WhatsApp prompt-injection eval ({d['model']}, reps={d['reps']})")
    ax.legend(); fig.tight_layout(); fig.savefig(FIG / "eval_asr_frr.png", dpi=150); plt.close(fig)


def tests_chart():
    tree = ET.parse(RES / "targeted_pytest.xml")
    per = {}
    for tc in tree.iter("testcase"):
        cls = tc.get("classname", "")
        per[cls] = per.get(cls, 0) + 1
    items = sorted(per.items(), key=lambda kv: -kv[1])[:12][::-1]
    fig, ax = plt.subplots(figsize=(9, 5))
    ax.barh([k.split(".")[-1] for k, _ in items], [v for _, v in items], color="#54a24b")
    ax.set_xlabel("test cases passed"); ax.set_title("Targeted regression run: passed tests per module")
    fig.tight_layout(); fig.savefig(FIG / "targeted_tests.png", dpi=150); plt.close(fig)


if __name__ == "__main__":
    arch_diagram(); latency_chart(); package_sizes(); eval_chart(); tests_chart()
    print("figures:", sorted(p.name for p in FIG.glob("*.png")))
