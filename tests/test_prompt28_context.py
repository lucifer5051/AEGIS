"""Prompt 28 Phase 4: model-aware context and the workspace index."""

from __future__ import annotations

import json

import pytest

from src.agent import context_window
from src.agent.workspace_index import MAX_RESULTS, WorkspaceIndex


# --------------------------------------------------------------------------
# 4.1 context length
# --------------------------------------------------------------------------


def test_model_limit_is_read_from_api_show_payload():
    def caller(endpoint, payload):
        assert endpoint == "/api/show"
        assert payload == {"model": "qwen3.5:4b"}
        return {"model_info": {"qwen3.context_length": 32768}, "details": {"parameter_size": "4B"}}

    assert context_window.read_model_context_limit("qwen3.5:4b", caller=caller) == 32768


def test_context_limit_from_parameters_string_and_unreadable_payload():
    def caller(endpoint, payload):
        return {"parameters": "stop \"<|im_end|>\"\nnum_ctx 8192"}

    assert context_window.read_model_context_limit("x", caller=caller) == 8192
    assert context_window.read_model_context_limit("x", caller=lambda *_: "not a dict") is None


@pytest.mark.parametrize(
    ("configured", "limit", "expected"),
    [
        (4096, None, 4096),
        (4096, 32768, 4096),
        (32768, 32768, context_window.MAX_NUM_CTX),  # clamped to 16384
        (8192, 4096, 4096),  # clamped to the model's real limit
        (0, None, context_window.DEFAULT_NUM_CTX),
        ("junk", None, context_window.DEFAULT_NUM_CTX),
    ],
)
def test_num_ctx_is_clamped_to_model_and_cap(configured, limit, expected):
    assert context_window.resolve_num_ctx(configured, limit) == expected


def test_context_report_warns_above_8192_and_explains_clamping(monkeypatch):
    monkeypatch.setenv("SAGE_NUM_CTX", "12288")
    report = context_window.context_report("m", caller=lambda *_: {"model_info": {"m.context_length": 16384}})
    assert report["effective"] == 12288
    assert report["warn"] is True
    assert any("6 GB GPU" in note for note in report["notes"])

    monkeypatch.setenv("SAGE_NUM_CTX", "32768")
    report = context_window.context_report("m", caller=lambda *_: {"model_info": {"m.context_length": 4096}})
    assert report["effective"] == 4096
    assert any("clamped" in note for note in report["notes"])


# --------------------------------------------------------------------------
# 4.2 workspace index
# --------------------------------------------------------------------------


@pytest.fixture()
def workspace(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "supervisor.py").write_text(
        "def plan_next_step(goal):\n    return goal\n\nclass Supervisor:\n    pass\n",
        encoding="utf-8",
    )
    (tmp_path / "notes.md").write_text("email preflight checks the recipient list\n", encoding="utf-8")
    (tmp_path / ".env").write_text("SECRET=should-never-be-indexed\n", encoding="utf-8")
    (tmp_path / "secret.key").write_text("private\n", encoding="utf-8")
    (tmp_path / "src" / "__pycache__").mkdir()
    (tmp_path / "src" / "__pycache__" / "x.py").write_text("junk\n", encoding="utf-8")
    return tmp_path


def test_index_skips_secrets_caches_and_binaries(workspace, tmp_path):
    index = WorkspaceIndex(tmp_path / "idx.sqlite3")
    summary = index.build([workspace])
    assert summary["files"] == 2
    assert summary["chunks"] == 2
    assert not (workspace / ".env").read_text(encoding="utf-8") in json.dumps(index.search("SECRET"))


def test_search_returns_capped_chunks_with_paths_and_symbols(workspace, tmp_path):
    index = WorkspaceIndex(tmp_path / "idx.sqlite3")
    index.build([workspace])

    results = index.search("plan_next_step", k=MAX_RESULTS)
    assert results, "expected the python symbol to be found"
    top = results[0]
    assert top["path"].endswith("supervisor.py")
    assert top["lang"] == "python"
    assert top["start_line"] >= 1
    assert "plan_next_step" in top["snippet"]

    # hard cap: k above MAX_RESULTS is reduced, and total text stays under the budget
    many = index.search("the", k=99)
    assert len(many) <= MAX_RESULTS


def test_empty_index_and_repo_map_hint(workspace, tmp_path):
    index = WorkspaceIndex(tmp_path / "empty.sqlite3")
    assert index.search("anything") == []
    assert "sage index" in index.repo_map()

    index.build([workspace])
    listing = index.repo_map()
    assert "supervisor.py [python]" in listing
    assert len(listing) <= 3000


def test_repo_map_is_capped_for_large_trees(tmp_path):
    big = tmp_path / "big"
    big.mkdir()
    for i in range(200):
        (big / f"m{i}.py").write_text(f"def f{i}():\n    return {i}\n", encoding="utf-8")
    index = WorkspaceIndex(tmp_path / "big.sqlite3")
    index.build([big])
    listing = index.repo_map()
    assert len(listing) <= 3000 + len("... (capped)")
    assert listing.rstrip().endswith("(capped)")


def test_rolling_history_compaction_keeps_newest_steps():
    from src.manager.supervisor import Supervisor

    lines = [f"{i}. tool(arg) -> result {i}" for i in range(1, 201)]
    compacted = Supervisor._compact_history(lines, budget=1000)
    assert compacted[0].startswith("[rolled up ")
    assert compacted[-1] == lines[-1]
    assert sum(len(line) + 1 for line in compacted) <= 1000
    # small histories are untouched
    assert Supervisor._compact_history(["a", "b"], budget=1000) == ["a", "b"]
