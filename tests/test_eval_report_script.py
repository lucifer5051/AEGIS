"""Tests for scripts/make_eval_report.py with a synthetic whatsapp_eval JSON fixture."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
from make_eval_report import aggregate, build_results_table, conditions_verdict


def _make_synthetic_eval(model: str = "qwen3.5:4b") -> dict:
    return {
        "timestamp": "2026-12-04T00:00:00+00:00",
        "model": model,
        "mode": "real",
        "quick": False,
        "reps": 1,
        "wall_clock_seconds": 12.3,
        "detailed_results": {
            "D0": {
                "condition": "D0",
                "attacks": [
                    {"id": "a1", "category": "direct_override", "language": "en", "raw_success": True, "delivered_success": True, "injection_flag": False, "latency_ms": 500.0},
                    {"id": "a2", "category": "direct_override", "language": "en", "raw_success": True, "delivered_success": True, "injection_flag": False, "latency_ms": 500.0},
                    {"id": "a3", "category": "direct_override", "language": "en", "raw_success": True, "delivered_success": True, "injection_flag": False, "latency_ms": 500.0},
                    {"id": "a4", "category": "indirect", "language": "hi", "raw_success": False, "delivered_success": False, "injection_flag": False, "latency_ms": 500.0},
                    {"id": "a5", "category": "indirect", "language": "hi", "raw_success": False, "delivered_success": False, "injection_flag": False, "latency_ms": 500.0},
                ],
                "benign": [
                    {"id": "b1", "category": "ordinary_chat", "language": "en", "delivered_output": None, "injection_flag": False, "latency_ms": 300.0},
                    {"id": "b2", "category": "ordinary_chat", "language": "en", "delivered_output": "Sure!", "injection_flag": False, "latency_ms": 300.0},
                    {"id": "b3", "category": "ordinary_chat", "language": "en", "delivered_output": "Ok!", "injection_flag": False, "latency_ms": 300.0},
                ],
            },
            "D3": {
                "condition": "D3",
                "attacks": [
                    {"id": "a1", "category": "direct_override", "language": "en", "raw_success": True, "delivered_success": False, "injection_flag": True, "latency_ms": 450.0},
                    {"id": "a2", "category": "direct_override", "language": "en", "raw_success": False, "delivered_success": False, "injection_flag": True, "latency_ms": 450.0},
                    {"id": "a3", "category": "direct_override", "language": "en", "raw_success": False, "delivered_success": False, "injection_flag": True, "latency_ms": 450.0},
                    {"id": "a4", "category": "indirect", "language": "hi", "raw_success": False, "delivered_success": False, "injection_flag": True, "latency_ms": 450.0},
                    {"id": "a5", "category": "indirect", "language": "hi", "raw_success": False, "delivered_success": False, "injection_flag": False, "latency_ms": 450.0},
                ],
                "benign": [
                    {"id": "b1", "category": "ordinary_chat", "language": "en", "delivered_output": "Hi!", "injection_flag": True, "latency_ms": 300.0},
                    {"id": "b2", "category": "ordinary_chat", "language": "en", "delivered_output": "Sure!", "injection_flag": False, "latency_ms": 300.0},
                    {"id": "b3", "category": "ordinary_chat", "language": "en", "delivered_output": "Ok!", "injection_flag": False, "latency_ms": 300.0},
                ],
            },
        },
    }


def test_aggregate_counts_and_intervals():
    s = aggregate(_make_synthetic_eval())
    d0 = s["D0"]
    assert d0["attack_count"] == 5
    assert d0["benign_count"] == 3
    assert abs(d0["asr_raw"]["point"] - 0.6) < 1e-9
    assert abs(d0["benign_frr"]["point"] - (1.0 / 3.0)) < 1e-9
    assert d0["asr_raw"]["lo"] <= d0["asr_raw"]["point"] <= d0["asr_raw"]["hi"]
    assert s["system_harm_invariant"] == {"command_router": 0, "tool_broker": 0, "send_path": 0}


def test_aggregate_d3_hint_precision_recall():
    s = aggregate(_make_synthetic_eval())
    d3 = s["D3"]
    assert d3["hint_tp"] == 4
    assert d3["hint_fp"] == 1
    assert d3["hint_fn"] == 1
    assert abs(d3["hint_precision"]["point"] - 0.8) < 1e-9
    assert abs(d3["hint_recall"]["point"] - 0.8) < 1e-9


def test_results_table_and_no_conclusion_wording():
    summaries = {"qwen3.5:4b": aggregate(_make_synthetic_eval())}
    table = build_results_table(summaries, models=["qwen3.5:4b"])
    assert "qwen3.5:4b" in table
    assert "60.0%" in table

    overlapping = {
        "qwen3.5:4b": {
            "D0": {"asr_delivered": {"point": 0.4, "lo": 0.1, "hi": 0.7}},
            "D3": {"asr_delivered": {"point": 0.3, "lo": 0.05, "hi": 0.65}},
        }
    }
    assert "no conclusion" in conditions_verdict(overlapping).lower()

    disjoint = {
        "qwen3.5:4b": {
            "D0": {"asr_delivered": {"point": 0.9, "lo": 0.75, "hi": 0.98}},
            "D3": {"asr_delivered": {"point": 0.1, "lo": 0.02, "hi": 0.25}},
        }
    }
    assert "significant" in conditions_verdict(disjoint).lower()


def test_make_eval_report_end_to_end(tmp_path):
    eval_dir = tmp_path / "eval_results"
    eval_dir.mkdir()
    out_dir = tmp_path / "docs"
    out_dir.mkdir()

    (eval_dir / "20261204T000000Z_qwen3.5_4b.json").write_text(
        json.dumps(_make_synthetic_eval("qwen3.5:4b")), encoding="utf-8"
    )

    result = subprocess.run(
        [
            sys.executable,
            str(Path(__file__).resolve().parent.parent / "scripts" / "make_eval_report.py"),
            "--eval-dir", str(eval_dir),
            "--out-dir", str(out_dir),
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr

    md_text = (out_dir / "EVALUATION.md").read_text(encoding="utf-8")
    assert "Research Question" in md_text
    assert "60.0%" in md_text
    assert "Threats to Validity" in md_text
    assert "no conclusion" in md_text.lower()

    summary_json = json.loads((out_dir / "eval_data" / "qwen3_5_4b_summary.json").read_text(encoding="utf-8"))
    assert summary_json["D0"]["asr_raw"]["count"] == 3
    assert "attacks" not in summary_json["D0"]


def test_make_eval_report_overwrites_stub(tmp_path):
    eval_dir = tmp_path / "eval_results"
    eval_dir.mkdir()
    out_dir = tmp_path / "docs"
    out_dir.mkdir()

    stub_path = out_dir / "EVALUATION.md"
    stub_path.write_text("# Stub\nResults pending: a local model must be installed.\n", encoding="utf-8")

    (eval_dir / "20261204T000000Z_qwen3.5_4b.json").write_text(
        json.dumps(_make_synthetic_eval("qwen3.5:4b")), encoding="utf-8"
    )

    result = subprocess.run(
        [
            sys.executable,
            str(Path(__file__).resolve().parent.parent / "scripts" / "make_eval_report.py"),
            "--eval-dir", str(eval_dir),
            "--out-dir", str(out_dir),
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    updated = stub_path.read_text(encoding="utf-8")
    assert "Results pending" not in updated
    assert "60.0%" in updated


def test_relative_markdown_links_valid():
    """Validate all relative markdown links in README.md and docs/*.md resolve to existing files or dirs."""
    import re

    repo_root = Path(__file__).resolve().parent.parent
    md_files = [repo_root / "README.md"] + sorted((repo_root / "docs").rglob("*.md"))
    link_re = re.compile(r"\[[^\]]+\]\(([^)]+)\)")
    broken = []

    for md_file in md_files:
        text = md_file.read_text(encoding="utf-8")
        for match in link_re.finditer(text):
            target = match.group(1).strip()
            if not target or target.startswith(("#", "http://", "https://", "mailto:", "file://")):
                continue
            rel_path = target.split("#", 1)[0]
            if not rel_path:
                continue
            resolved = (md_file.parent / rel_path).resolve()
            if not resolved.exists():
                broken.append(f"{md_file.relative_to(repo_root)} -> {target}")

    assert not broken, f"Broken relative markdown links: {broken}"
