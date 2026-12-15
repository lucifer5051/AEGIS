"""Tests for Prompt 19 Part C: reversible file_delete (CRITICAL, approval-gated) & file_restore."""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from src.skills.discovery import ToolDiscoveryService
from src.storage.database import initialize_runtime_database
from src.tools import builtin
from src.tools.broker import ToolBroker
from src.tools.builtin import (
    FILE_DELETE_TOOL,
    file_delete_handler,
    file_restore_handler,
    register_builtin_tools,
)
from src.tools.models import ToolResultStatus
from src.trust import build_trust_authority
from src.trust.capability import ActionRisk, ResourceScope
from src.trust.errors import ApprovalRequiredError

MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "migrations"


def _setup_env(tmp_path: Path, monkeypatch):
    sage_home = tmp_path / "sage_home"
    workspace = tmp_path / "workspace"
    sage_home.mkdir()
    workspace.mkdir()
    monkeypatch.setenv("SAGE_HOME", str(sage_home))

    conn = initialize_runtime_database(tmp_path / "test_del.db", migrations_dir=MIGRATIONS_DIR)
    ta = build_trust_authority(conn)
    broker = ToolBroker(ta)
    register_builtin_tools(broker, allowed_roots=[workspace])
    return conn, ta, broker, workspace, sage_home


def test_file_delete_requires_approval_and_moves_to_trash_and_restores(tmp_path, monkeypatch):
    conn, ta, broker, workspace, sage_home = _setup_env(tmp_path, monkeypatch)
    victim = workspace / "victim"
    victim.mkdir()
    (victim / "a.txt").write_text("keep", encoding="utf-8")

    # 1. Tool is declared CRITICAL; without approval Trust Core refuses execution
    assert FILE_DELETE_TOOL.risk == ActionRisk.CRITICAL
    res_no_approval = broker.invoke("file_delete", {"path": str(victim)}, actor="owner")
    assert res_no_approval.status != ToolResultStatus.SUCCESS
    assert victim.exists()

    scope = ResourceScope(filesystem_prefixes=frozenset([str(workspace.resolve())]))
    with pytest.raises(ApprovalRequiredError) as exc_info:
        ta.request_capability("filesystem.purge", scope, actor="owner")
    req_id = exc_info.value.request_id

    # 2. Approve via ApprovalStore -> Trust Core issues capability and file_delete moves to trash
    ta._approval_store.approve_request(req_id, actor="owner")
    cap = ta.request_capability(
        "filesystem.purge", scope, actor="owner", approval_request_id=req_id
    )
    assert cap is not None
    out = file_delete_handler({"path": str(victim)}, scope)
    assert "reversible trash" in out
    assert not victim.exists()

    trash_entries = list((sage_home / "data" / "trash").iterdir())
    assert len(trash_entries) == 1
    meta = json.loads((trash_entries[0] / "metadata.json").read_text(encoding="utf-8"))
    assert meta["name"] == "victim"
    assert (trash_entries[0] / "victim" / "a.txt").read_text(encoding="utf-8") == "keep"

    # 3. Restore via file_restore (MEDIUM risk; approve filesystem.write first)
    with pytest.raises(ApprovalRequiredError) as exc_r:
        ta.request_capability("filesystem.write", scope, actor="owner")
    ta._approval_store.approve_request(exc_r.value.request_id, actor="owner")
    cap_r = ta.request_capability(
        "filesystem.write", scope, actor="owner", approval_request_id=exc_r.value.request_id
    )
    assert cap_r is not None
    out_r = file_restore_handler({"name": "victim"}, scope)
    assert "Restored 'victim'" in out_r
    assert (victim / "a.txt").read_text(encoding="utf-8") == "keep"
    conn.close()


def test_file_delete_blocks_outside_root_traversal_and_symlinks(tmp_path, monkeypatch):
    conn, _, _, workspace, _ = _setup_env(tmp_path, monkeypatch)
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    scope = ResourceScope(filesystem_prefixes=frozenset([str(workspace.resolve())]))

    # Outside workspace root
    with pytest.raises(PermissionError):
        file_delete_handler({"path": str(outside)}, scope)
    assert outside.exists()

    # Traversal '..'
    with pytest.raises(PermissionError):
        file_delete_handler({"path": str(workspace / ".." / "outside.txt")}, scope)
    assert outside.exists()

    # Symlink (skip if OS privilege unavailable)
    link_path = workspace / "link_out.txt"
    try:
        os.symlink(outside, link_path)
    except OSError:
        pass
    else:
        with pytest.raises(PermissionError):
            file_delete_handler({"path": str(link_path)}, scope)
        assert outside.exists()

    # Drive root / home / system
    for bad in ("C:\\", str(Path.home()), "C:\\Windows"):
        with pytest.raises(PermissionError):
            file_delete_handler({"path": bad}, scope)
    conn.close()


def test_file_delete_inside_repository_root_after_approval(tmp_path, monkeypatch):
    """Regression: a file at the repo root (the agent's cwd) is deletable once approved.

    The repository-root guard protects the root directory itself, not every file inside it;
    previously the over-broad check made every approval-gated delete inside the repo fail
    with PermissionError and leave the file in place.
    """
    conn, ta, broker, workspace, sage_home = _setup_env(tmp_path, monkeypatch)
    repo_root = Path(__file__).resolve().parent.parent
    target = repo_root / f"_regression_delete_{os.getpid()}_{id(tmp_path)}.txt"
    target.write_text("disposable", encoding="utf-8")
    scope = ResourceScope(filesystem_prefixes=frozenset([str(repo_root.resolve())]))
    try:
        # Without approval the file stays untouched.
        res_no_approval = broker.invoke("file_delete", {"path": str(target)}, actor="owner")
        assert res_no_approval.status != ToolResultStatus.SUCCESS
        assert target.exists()

        # Approve, then the inline handler (as used by the UI) removes the file.
        with pytest.raises(ApprovalRequiredError) as exc_info:
            ta.request_capability("filesystem.purge", scope, actor="owner")
        ta._approval_store.approve_request(exc_info.value.request_id, actor="owner")
        cap = ta.request_capability(
            "filesystem.purge", scope, actor="owner", approval_request_id=exc_info.value.request_id
        )
        assert cap is not None
        out = file_delete_handler({"path": str(target)}, scope)
        assert "reversible trash" in out
        assert not target.exists()

        trash_entries = list((sage_home / "data" / "trash").iterdir())
        assert any((entry / target.name).exists() for entry in trash_entries)

        # The repository root itself remains protected.
        with pytest.raises(PermissionError):
            file_delete_handler({"path": str(repo_root)}, scope)
        assert repo_root.exists()
    finally:
        target.unlink(missing_ok=True)
        conn.close()


def test_shortlist_ranks_file_delete_first_for_delete_query(tmp_path, monkeypatch):
    conn, _, broker, _, _ = _setup_env(tmp_path, monkeypatch)
    disc = ToolDiscoveryService()
    res = disc.filter_tools(broker.list_tools(), intent="delete the folder test", top_k=5)
    assert len(res) >= 1
    assert res[0].name == "file_delete"
    conn.close()


def _make_fake_repo(tmp_path: Path, monkeypatch) -> Path:
    """Throwaway repo tree with the protected cores plus ordinary files; no real project path."""
    fake_repo = tmp_path / "fake_repo"
    for rel in (
        ".git/config",
        "src/tools/builtin.py",
        "tests/test_sample.py",
        "config/sage.yaml",
        "migrations/001_init.sql",
        "scripts/run_tests.py",
        "bridge/index.js",
        "web/package.json",
        ".env",
        ".env.local",
        "data/aegis.db",
        "demo_note.txt",
        "notes/todo.txt",
    ):
        p = fake_repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("disposable", encoding="utf-8")
    monkeypatch.setattr(builtin, "get_repo_root", lambda: fake_repo.resolve())
    return fake_repo


def _scope(root: Path) -> ResourceScope:
    return ResourceScope(filesystem_prefixes=frozenset([str(root.resolve())]))


def _make_dir_link(target: Path, link: Path) -> bool:
    """Junction on Windows (needs no privilege), symlink as the fallback. True if created."""
    if os.name == "nt":
        proc = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True, text=True
        )
        if proc.returncode == 0 and link.exists():
            return True
    try:
        os.symlink(target, link, target_is_directory=True)
    except (OSError, NotImplementedError):
        return False
    return link.exists()


PROTECTED_PATHS = (
    ".git/config",
    "src/tools/builtin.py",
    "tests/test_sample.py",
    "config/sage.yaml",
    "migrations/001_init.sql",
    "scripts/run_tests.py",
    "bridge/index.js",
    "web/package.json",
    ".env",
    ".env.local",
    "data/aegis.db",
    "src",
    "tests",
    "config",
    "migrations",
    "scripts",
    "bridge",
    "web",
)


def test_file_delete_refuses_protected_core_paths(tmp_path, monkeypatch):
    """Source, tests, .git, config/policy, .env, database and the repo root stay put."""
    conn, _, _, _, sage_home = _setup_env(tmp_path, monkeypatch)
    fake = _make_fake_repo(tmp_path, monkeypatch)
    scope = _scope(fake)

    for rel in PROTECTED_PATHS + ("",):
        target = fake / rel if rel else fake
        with pytest.raises(PermissionError):
            file_delete_handler({"path": str(target)}, scope)
        assert target.exists(), rel or "<repo root>"

    assert not (sage_home / "data" / "trash").exists()

    # A parent folder that contains a protected path is refused as well (the parent of SAGE_HOME).
    with pytest.raises(PermissionError):
        file_delete_handler({"path": str(tmp_path)}, _scope(tmp_path))
    assert tmp_path.exists()
    conn.close()


def test_file_delete_refuses_build_and_ci_directories(tmp_path, monkeypatch):
    """migrations/, scripts/, bridge/ and web/ are refused like src/, even after approval."""
    conn, _, _, _, sage_home = _setup_env(tmp_path, monkeypatch)
    fake = _make_fake_repo(tmp_path, monkeypatch)
    scope = _scope(fake)

    for rel in (
        "migrations",
        "scripts",
        "bridge",
        "web",
        "migrations/001_init.sql",
        "scripts/run_tests.py",
        "bridge/index.js",
        "web/package.json",
    ):
        with pytest.raises(PermissionError):
            file_delete_handler({"path": str(fake / rel)}, scope)
        assert (fake / rel).exists(), rel

    # The protection is repo-scoped: a same-named folder elsewhere stays ordinary.
    outside = tmp_path / "elsewhere" / "scripts"
    outside.mkdir(parents=True)
    (outside / "keep.txt").write_text("disposable", encoding="utf-8")
    assert builtin._is_protected_core_path(outside.resolve()) is False

    assert not (sage_home / "data" / "trash").exists()
    conn.close()


def test_file_delete_refuses_protected_paths_by_case_traversal_and_link(tmp_path, monkeypatch):
    conn, _, _, _, _ = _setup_env(tmp_path, monkeypatch)
    fake = _make_fake_repo(tmp_path, monkeypatch)
    scope = _scope(fake)

    # Windows paths are case-insensitive: differently-cased spellings must not slip through.
    if os.name == "nt":
        for raw in (
            str(fake / "SRC" / "tools" / "builtin.py"),
            str(fake / "Src"),
            str(fake / "CONFIG" / "sage.yaml"),
            str(fake / "Data" / "Aegis.db"),
            str(fake / "WEB" / "package.json"),
            str(fake / "Scripts"),
            str(fake / "Migrations" / "001_init.sql"),
            str(fake / "Bridge" / "index.js"),
        ):
            with pytest.raises(PermissionError):
                file_delete_handler({"path": raw}, scope)
        assert (fake / "src" / "tools" / "builtin.py").exists()

    # '..' segments are rejected outright.
    with pytest.raises(PermissionError):
        file_delete_handler(
            {"path": str(fake / "notes" / ".." / "src" / "tools" / "builtin.py")}, scope
        )
    with pytest.raises(PermissionError):
        file_delete_handler({"path": str(fake / "notes" / ".." / "src")}, scope)
    assert (fake / "src" / "tools" / "builtin.py").exists()

    # A junction/symlink to a protected folder resolves to that folder and is refused.
    link = fake / "linked_src"
    if _make_dir_link(fake / "src", link):
        with pytest.raises(PermissionError):
            file_delete_handler({"path": str(link)}, scope)
        with pytest.raises(PermissionError):
            file_delete_handler({"path": str(link / "tools" / "builtin.py")}, scope)
        assert (fake / "src" / "tools" / "builtin.py").exists()
    conn.close()


def test_file_delete_allows_ordinary_files_after_approval(tmp_path, monkeypatch):
    """Ordinary files (repo-root demo_note.txt, notes) stay deletable once approved."""
    conn, ta, _, _, sage_home = _setup_env(tmp_path, monkeypatch)
    fake = _make_fake_repo(tmp_path, monkeypatch)
    scope = _scope(fake)

    for rel in ("demo_note.txt", "notes/todo.txt"):
        target = fake / rel
        with pytest.raises(ApprovalRequiredError) as exc_info:
            ta.request_capability("filesystem.purge", scope, actor="owner")
        ta._approval_store.approve_request(exc_info.value.request_id, actor="owner")
        cap = ta.request_capability(
            "filesystem.purge", scope, actor="owner", approval_request_id=exc_info.value.request_id
        )
        assert cap is not None
        out = file_delete_handler({"path": str(target)}, scope)
        assert "reversible trash" in out
        assert not target.exists()

    trashed = [
        p.name for entry in (sage_home / "data" / "trash").iterdir() for p in entry.iterdir()
    ]
    assert "demo_note.txt" in trashed and "todo.txt" in trashed
    conn.close()
