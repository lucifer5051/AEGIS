"""Checkpoint 1 (Round 14): routing, shortlisting, neo-only browser launch, real errors."""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any, Dict, List

import pytest

import src.desktop.action_adapter as action_adapter_mod
import src.desktop.browser_resolver as resolver_mod
from src.agent.command_router import route_clear_command
from src.desktop.action_adapter import DesktopActionAdapter, resolve_allowlisted_executable
from src.desktop.config import WindowsMCPConfig
from src.desktop.control_worker import DesktopControlWorker
from src.desktop.errors import DesktopSecurityError
from src.desktop.local_model import LocalModelError
from src.desktop.policy import WindowsDesktopToolPolicy
from src.manager.supervisor import Supervisor
from src.skills.discovery import ToolDiscoveryService
from src.tools.models import ParamType, ToolDefinition, ToolParameterSchema
from src.trust.capability import ActionRisk, ResourceScope

ROOT = Path(__file__).resolve().parents[1]
_ALIAS_SOURCE: Dict[str, Any] = json.loads(
    (ROOT / "data" / "browser_aliases.json").read_text(encoding="utf-8")
)


def _tool(name: str, description: str) -> ToolDefinition:
    return ToolDefinition(
        name=name,
        action_name=name.replace(".", "_"),
        risk=ActionRisk.MEDIUM,
        description=description,
        parameters=(
            ToolParameterSchema(name="path", param_type=ParamType.STRING, required=False),
        ),
        scope=ResourceScope(),
    )


def _catalog() -> Dict[str, ToolDefinition]:
    tools = [
        _tool("windows.new_document", "Create a new empty document in the active editor."),
        _tool(
            "windows.open_local_file",
            "Open a website (http/https URL) in BrowserOS neo, or open a local file in an application.",
        ),
        _tool("windows.save_document_as", "Save the current document or file as a new file."),
        _tool("windows.launch_app", "Launch an installed desktop application by name."),
        _tool("windows.type", "Type text into the active window."),
        _tool("repo_map", "Summarize languages and entry points of the repository."),
        _tool("dev_runner", "Run the project dev server in the background."),
        _tool("file_write", "Write a text file inside the workspace."),
    ]
    return {tool.name: tool for tool in tools}


# -- shortlisting (root cause a) ---------------------------------------------


def test_website_request_shortlists_page_opener_not_repo_tools():
    shortlist = ToolDiscoveryService().filter_tools(
        _catalog(),
        intent="open youtube in broser and also choose which broser accout",
        top_k=8,
        min_score=0.1,
    )
    names = [tool.name for tool in shortlist]
    assert "windows.open_local_file" in names
    # A website is not an application: the launcher stays out.
    assert "windows.launch_app" not in names
    assert names[0] == "windows.open_local_file"


@pytest.mark.parametrize(
    "goal",
    ["open notepad", "notpad kholo", "open note pad", "launch notepad app", "notepad khol do"],
)
def test_open_app_request_shortlists_launcher(goal: str):
    shortlist = ToolDiscoveryService().filter_tools(_catalog(), intent=goal, top_k=8, min_score=0.1)
    assert shortlist, goal
    names = [tool.name for tool in shortlist]
    assert "windows.launch_app" in names


def test_planner_selection_sees_full_catalog_not_truncated_shortlist():
    supervisor = object.__new__(Supervisor)
    ranked = {name: tool for name, tool in _catalog().items()}
    picked = supervisor._select_planner_tools("open youtube in broser", ranked, max_tools=8)
    assert "windows.open_local_file" in picked
    picked_app = supervisor._select_planner_tools("notpad kholo", ranked, max_tools=8)
    assert "windows.launch_app" in picked_app


# -- deterministic command router --------------------------------------------


@pytest.mark.parametrize(
    ("goal", "url"),
    [
        ("open youtube in broser and also choose which broser accout", "https://www.youtube.com"),
        ("open youtube", "https://www.youtube.com"),
        ("youtube kholo", "https://www.youtube.com"),
        ("yotube khol do", "https://www.youtube.com"),
        ("open https://example.com/page", "https://example.com/page"),
        ("github kholo", "https://github.com"),
    ],
)
def test_website_opens_in_neo_via_page_tool(goal: str, url: str):
    routed = route_clear_command(goal)
    assert routed is not None and routed.kind == "run"
    assert routed.tool == "windows.open_local_file"
    assert dict(routed.arguments) == {"path": url, "app": "browser"}


@pytest.mark.parametrize(
    "url",
    [
        "https://www.youtube.com/watch?v=pAgnJDJN4VA",
        "https://example.com/Case/Path?ID=AbC&x=Y",
        "https://en.wikipedia.org/wiki/Tokenization_(lexical_analysis)",
    ],
)
def test_url_is_copied_with_its_original_case(url: str):
    routed = route_clear_command(f"Open this page in browser: {url}")
    assert routed is not None and routed.kind == "run"
    assert routed.arguments["path"] == url


def test_profile_question_is_asked_in_chat_and_never_reads_credentials():
    routed = route_clear_command("open youtube in broser and also choose which broser accout")
    assert routed.follow_up and "profile" in routed.follow_up.lower()
    assert "password" in routed.follow_up.lower()
    ask = route_clear_command("which browser account should i use")
    assert ask is not None and ask.kind == "ask"
    assert "profile" in (ask.question or "").lower()
    for d in (routed.follow_up.lower(), (ask.question or "").lower()):
        assert "cookie" in d


@pytest.mark.parametrize(
    ("goal", "app"),
    [
        ("open notepad", "notepad.exe"),
        ("notpad kholo", "notepad.exe"),
        ("open file explorer", "explorer.exe"),
        ("open browser", "browser"),
        ("chrome kholo", "browser"),
        ("msedge kholo", "browser"),
    ],
)
def test_open_app_or_browser_routes_to_launcher(goal: str, app: str):
    routed = route_clear_command(goal)
    assert routed is not None and routed.kind == "run"
    assert routed.tool == "windows.launch_app"
    assert routed.arguments["app_name"] == app


@pytest.mark.parametrize(
    "goal",
    ["write a file called report.txt", "summarize the repo", "explain what you did yesterday"],
)
def test_unclear_requests_go_to_the_model(goal: str):
    assert route_clear_command(goal) is None


# -- browser-only launch evidence --------------------------------------------


def _touch(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"MZ")
    return path


@pytest.fixture()
def fake_neo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Dict[str, Path]:
    google = _touch(tmp_path / "Program Files" / "Google" / "Chrome" / "Application" / "chrome.exe")
    edge = _touch(tmp_path / "Program Files (x86)" / "Microsoft" / "Edge" / "Application" / "msedge.exe")
    neo = _touch(tmp_path / "Local" / "BrowserClaw" / "Application" / "chrome.exe")
    alias_file = tmp_path / "browser_aliases.json"
    alias_file.write_text(
        json.dumps(
            {
                "generic": list(_ALIAS_SOURCE["generic"]),
                "default": [str(neo)],
                "names": {name: [str(neo)] for name in _ALIAS_SOURCE["names"]},
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(resolver_mod, "ALIAS_FILE", alias_file)
    monkeypatch.setattr(resolver_mod, "_CACHE", None)
    resolve_allowlisted_executable.cache_clear()
    yield {"google": google, "edge": edge, "neo": neo}
    resolve_allowlisted_executable.cache_clear()


def _policy() -> WindowsDesktopToolPolicy:
    cfg = WindowsMCPConfig(
        enabled=True,
        allowed_applications=["notepad.exe", "explorer.exe", "msedge.exe", "chrome.exe"],
    )
    return WindowsDesktopToolPolicy(cfg)


def test_allowlist_and_messages_never_name_browser_exes(fake_neo: Dict[str, Path]):
    policy = _policy()
    assert policy.allowed_applications == ["explorer.exe", "notepad.exe"]
    with pytest.raises(DesktopSecurityError) as exc:
        policy.validate_application_launch("youtube")
    message = str(exc.value)
    assert "['explorer.exe', 'notepad.exe']" in message
    assert "msedge.exe" not in message
    assert "'chrome.exe'" not in message and "msedge.exe]" not in message


def test_real_browser_install_paths_are_refused(fake_neo: Dict[str, Path]):
    policy = _policy()
    for key in ("google", "edge"):
        with pytest.raises(DesktopSecurityError):
            policy.validate_application_launch(str(fake_neo[key]))
        assert resolver_mod.browser_launch_target(str(fake_neo[key])) is None


def test_name_only_browser_exes_resolve_to_neo_by_full_path(fake_neo: Dict[str, Path]):
    neo = os.path.normcase(os.path.abspath(str(fake_neo["neo"])))
    for word in ("msedge.exe", "chrome.exe", "chrome", "edge", "browser", "browser.exe"):
        target = resolve_allowlisted_executable(word)
        assert target is not None and os.path.normcase(os.path.abspath(target)) == neo, word


def test_launch_of_browser_words_starts_only_neo(
    fake_neo: Dict[str, Path], monkeypatch: pytest.MonkeyPatch
):
    calls: List[List[str]] = []

    class _Proc:
        pid = 4321

    def fake_popen(args: Any, *a: Any, **k: Any) -> Any:
        calls.append(list(args) if isinstance(args, (list, tuple)) else [str(args)])
        return _Proc()

    monkeypatch.setattr(action_adapter_mod.subprocess, "Popen", fake_popen)
    adapter = DesktopActionAdapter(client=object(), policy=_policy())
    neo = os.path.normcase(os.path.abspath(str(fake_neo["neo"])))
    for word in ("msedge.exe", "chrome.exe", "chrome", "edge", "browser"):
        result = adapter.launch_app(word)
        assert result["launched"]
        assert os.path.normcase(os.path.abspath(result["launched"])) == neo
    assert len(calls) == 5
    assert {os.path.normcase(os.path.abspath(c[0])) for c in calls} == {neo}


# -- real error cause (root cause e) -----------------------------------------


def test_desktop_control_reports_real_vision_cause_not_ollama_down():
    class _NoVision:
        def require_vision(self) -> Dict[str, Any]:
            raise LocalModelError(
                "model qwen3.5:4b does not accept images; "
                "desktop control needs a vision-capable local model"
            )

    worker = object.__new__(DesktopControlWorker)
    worker._lock = threading.Lock()
    worker._runs = []
    worker._model = _NoVision()
    worker._end_escape_watcher = lambda: None
    worker._persist_result = lambda result: None
    result = worker._run("run-1", "open youtube")
    assert result.status == "failed"
    assert "does not accept images" in result.message
    assert "Make sure Ollama is running" not in result.message
