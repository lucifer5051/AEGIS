"""Launcher helpers — offline tests (no server, no Ollama, no model)."""

from __future__ import annotations

import json
import os
import socket

import pytest

from src import launcher


def test_pick_port_returns_a_bindable_port() -> None:
    port = launcher._pick_port()
    assert isinstance(port, int) and port > 0
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", port))


def test_pick_port_falls_back_when_preferred_is_taken() -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen(1)
        taken = busy.getsockname()[1]
        fallback = launcher._pick_port(taken)
        assert fallback != taken
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", fallback))


def test_pid_alive_distinguishes_this_process_from_a_dead_pid() -> None:
    assert launcher._pid_alive(os.getpid()) is True
    assert launcher._pid_alive(999_999_999) is False
    assert launcher._pid_alive(0) is False


def test_health_is_false_for_a_closed_port() -> None:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    assert launcher._health(port, "token") is False


def test_existing_instance_ignores_a_stale_lock(tmp_path, monkeypatch) -> None:
    lock = tmp_path / "sage.lock"
    lock.write_text(json.dumps({"pid": 999_999_999, "port": 1, "token": "t"}), encoding="utf-8")
    monkeypatch.setattr(launcher, "_lock_path", lambda: lock)
    monkeypatch.setattr(launcher, "_health", lambda port, token: True)
    assert launcher._existing_instance() is None


def test_existing_instance_returns_a_live_healthy_lock(tmp_path, monkeypatch) -> None:
    lock = tmp_path / "sage.lock"
    payload = {"pid": os.getpid(), "port": 43210, "token": "secret-token"}
    lock.write_text(json.dumps(payload), encoding="utf-8")
    monkeypatch.setattr(launcher, "_lock_path", lambda: lock)
    monkeypatch.setattr(launcher, "_health", lambda port, token: token == "secret-token")
    assert launcher._existing_instance() == payload


def test_existing_instance_rejects_a_malformed_lock(tmp_path, monkeypatch) -> None:
    lock = tmp_path / "sage.lock"
    lock.write_text("{not json", encoding="utf-8")
    monkeypatch.setattr(launcher, "_lock_path", lambda: lock)
    assert launcher._existing_instance() is None


def test_ollama_tags_handles_missing_and_present_payloads(monkeypatch) -> None:
    monkeypatch.setattr(launcher, "_http_json", lambda *a, **k: None)
    assert launcher._ollama_tags() is None
    monkeypatch.setattr(launcher, "_http_json", lambda *a, **k: {"models": [{"name": "qwen3.5:4b"}]})
    assert launcher._ollama_tags() == [{"name": "qwen3.5:4b"}]
    monkeypatch.setattr(launcher, "_http_json", lambda *a, **k: {"unexpected": True})
    assert launcher._ollama_tags() == []


def test_launcher_refuses_to_guess_a_pid_for_garbage_input() -> None:
    assert launcher._pid_alive(-1) is False


def test_run_help_exits_zero(capsys) -> None:
    with pytest.raises(SystemExit) as excinfo:
        launcher.run(["--help"])
    assert excinfo.value.code == 0
    assert "--no-browser" in capsys.readouterr().out
