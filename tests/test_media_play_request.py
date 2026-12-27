"""Play requests: yt-dlp search only, then open the watch URL (item 3).

The rules these pin down:
* a play request is recognised from an imperative opening word, not a question;
* the top hit's watch URL comes from yt-dlp search output — no download;
* the turn it produces is one open-URL action in the named browser;
* nothing on this path reaches a snapshot, screen or window-control tool, and
  every failure is a sentence the user can act on.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import src.agent.media_search as media
import src.ui.routes as routes
from src.runtime import SageApplication
from src.ui.server import create_app

TOKEN = "test-token-play"
HEADERS = {"X-SAGE-Token": TOKEN}

FLAT_PAYLOAD = {
    "_type": "playlist",
    "entries": [
        {
            "id": "dQw4w9WgXcQ",
            "title": "Rick Astley - Never Gonna Give You Up",
            "duration": 213,
            "channel": "Rick Astley",
            "url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        }
    ],
}


def _runner(payload):
    calls = []

    def run(query, **kwargs):
        calls.append(query)
        return payload

    run.calls = calls  # type: ignore[attr-defined]
    return run


def test_play_words_are_recognised():
    for text in ("play despacito", "Play lofi beats.", "put on some jazz", "watch the trailer"):
        assert media.parse_play_request(text) is not None, text


def test_question_about_playing_is_not_a_request():
    assert media.parse_play_request("how do I play a video in SAGE?") is None
    assert media.parse_play_request("what is playing tonight") is None


def test_browser_is_taken_from_the_end_of_the_request():
    request = media.parse_play_request("play lofi beats in firefox")

    assert request is not None
    assert request.query == "lofi beats"
    assert request.browser == "firefox"
    assert request.explicit_browser is True


def test_youtube_phrase_is_stripped_and_targets_youtube():
    request = media.parse_play_request("play black in black in youtube by acdc")

    assert request is not None
    assert request.query == "black in black by acdc"
    assert request.site == "youtube"
    assert request.browser == "browser"


def test_browser_and_youtube_phrase_are_both_taken_out_of_the_query():
    request = media.parse_play_request("play lofi beats on youtube in firefox")

    assert request is not None
    assert request.query == "lofi beats"
    assert request.site == "youtube"
    assert request.browser == "firefox"
    assert request.explicit_browser is True


def test_default_browser_when_none_is_named():
    request = media.parse_play_request("play despacito")

    assert request is not None
    assert request.browser == "browser"
    assert request.explicit_browser is False


def test_top_result_becomes_a_watch_url_without_downloading():
    runner = _runner(FLAT_PAYLOAD)

    result = media.search_top_video("rick astley", runner=runner)

    assert result.ok
    assert result.url == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
    assert result.title.startswith("Rick Astley")
    assert result.duration == 213
    assert result.channel == "Rick Astley"
    assert runner.calls == ["rick astley"]


def test_search_command_is_search_only():
    cmd = []
    captured = {}

    def fake_run(command, **kwargs):
        cmd.extend(command)
        captured.update(kwargs)
        return SimpleNamespace(returncode=0, stdout=json.dumps(FLAT_PAYLOAD), stderr="")

    real_run = media.subprocess.run
    media.subprocess.run = fake_run
    try:
        media.search_top_video("anything")
    finally:
        media.subprocess.run = real_run

    assert any(part.startswith("ytsearch1:") for part in cmd)
    assert "--dump-single-json" in cmd
    assert not any(flag in cmd for flag in ("--format", "-f", "--download", "-x"))
    assert captured["timeout"] == media.SEARCH_TIMEOUT_SECONDS


def test_watch_url_is_built_when_the_entry_only_has_an_id():
    payload = {"entries": [{"id": "abc123", "title": "Clip"}]}

    result = media.search_top_video("clip", runner=_runner(payload))

    assert result.url == "https://www.youtube.com/watch?v=abc123"


def test_no_result_is_a_sentence_not_a_crash():
    result = media.search_top_video("nothing matches this", runner=_runner({"entries": []}))

    assert not result.ok
    assert "No video found" in result.error


def test_timeout_and_missing_tool_are_reported():
    def timeout(query, **kwargs):
        raise subprocess.TimeoutExpired(cmd="yt-dlp", timeout=1)

    def missing(query, **kwargs):
        raise FileNotFoundError("yt_dlp")

    assert "timed out" in media.search_top_video("x", runner=timeout).error
    assert "not installed" in media.search_top_video("x", runner=missing).error


def test_instruction_opens_the_url_in_the_named_browser_and_forbids_screen_control():
    result = media.resolve_play_request(
        "play lofi beats in neo",
        runner=_runner(FLAT_PAYLOAD),
    )

    assert result is not None and result.ok
    text = media.play_instruction(result)
    assert text == f"Open this page in neo: {result.url}"
    assert "snapshot" not in text.lower()
    assert "screen" not in text.lower()


@pytest.mark.parametrize("browser", ["browser", "neo", "Google Chrome", "Brave"])
def test_instruction_stays_one_open_action_for_the_request_brief(browser: str):
    from src.agent.request_brief import PartCategory, build_brief

    result = media.PlayResult(
        request=media.PlayRequest(original="play it", query="it", browser=browser),
        url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        title="Clip",
    )

    brief = build_brief(media.play_instruction(result), allow_model=False)

    assert len(brief.parts) == 1
    assert brief.parts[0].category == PartCategory.APP


def test_non_play_message_resolves_to_nothing():
    assert media.resolve_play_request("what is on my calendar") is None


def test_module_never_calls_a_desktop_snapshot_or_screen_tool():
    source = Path(media.__file__).read_text(encoding="utf-8")
    lowered = source.lower()

    assert "windows.snapshot" not in lowered
    assert "screenshot" not in lowered
    assert "click" not in lowered.replace("clicking around", "")


class _Chunk:
    def __init__(self, text: str) -> None:
        self.content_delta = text
        self.model_id = "qwen3.5:4b"


class _Gateway:
    def generate(self, request):
        return SimpleNamespace(content="not json")

    def generate_stream(self, request):
        yield _Chunk("Done.")

    def list_models(self, local_only: bool = False):
        return []


class _Supervisor:
    def __init__(self) -> None:
        self.goals: list = []
        self._store = None

    def execute_goal(self, text, actor: str = "", session_id: str = ""):
        self.goals.append(text)
        task = SimpleNamespace(task_id="task-play", state="DONE", error_summary=None)
        return SimpleNamespace(success=True, synthesis="Opened the page.", task_record=task)


@pytest.fixture()
def sage(tmp_path):
    app = SageApplication(db_path=tmp_path / "play.db", model_gateway=_Gateway())
    app.start()
    client = TestClient(create_app(app, session_token=TOKEN))
    try:
        yield app, client
    finally:
        app.stop()
        try:
            app.connection.close()
        except Exception:
            pass


def _read_sse(client, payload: dict):
    events = []
    with client.stream("POST", "/api/chat/stream", json=payload, headers=HEADERS) as response:
        assert response.status_code == 200
        event = None
        for line in response.iter_lines():
            if not line:
                continue
            if line.startswith("event: "):
                event = line[7:].strip()
            elif line.startswith("data: "):
                events.append((event, json.loads(line[6:])))
    return events


def test_play_turn_reaches_the_supervisor_as_one_open_url_action(sage, monkeypatch):
    app, client = sage
    supervisor = _Supervisor()
    app._supervisor = supervisor

    def fake_resolve(text, runner=None):
        return media.PlayResult(
            request=media.PlayRequest(original=text, query="lofi beats", browser="firefox"),
            url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            title="Lofi Beats",
        )

    monkeypatch.setattr(routes, "resolve_play_request", fake_resolve)

    events = _read_sse(client, {"text": "play lofi beats in firefox", "agent_id": "friday"})
    done = next(payload for kind, payload in events if kind == "done")

    assert done.get("question") is not True
    assert supervisor.goals, "the turn never reached the supervisor"
    goal = supervisor.goals[0]
    assert goal == "Open this page in firefox: https://www.youtube.com/watch?v=dQw4w9WgXcQ"
    assert "snapshot" not in goal.lower()


def test_play_turn_keeps_the_video_id_case_all_the_way_to_the_routed_action(sage, monkeypatch):
    app, client = sage
    supervisor = _Supervisor()
    app._supervisor = supervisor
    url = "https://www.youtube.com/watch?v=pAgnJDJN4VA"

    def fake_resolve(text, runner=None):
        return media.PlayResult(
            request=media.PlayRequest(original=text, query="black in black by acdc", browser="browser", site="youtube"),
            url=url,
            title="AC/DC - Back In Black",
        )

    monkeypatch.setattr(routes, "resolve_play_request", fake_resolve)

    events = _read_sse(client, {"text": "play black in black in youtube by acdc", "agent_id": "friday"})
    done = next(payload for kind, payload in events if kind == "done")

    assert done.get("question") is not True
    assert supervisor.goals[0] == f"Open this page in browser: {url}"
    from src.agent.command_router import route_clear_command
    routed = route_clear_command(supervisor.goals[0])
    assert routed is not None
    assert routed.arguments["path"] == url


def test_play_failure_is_a_clear_message_and_runs_nothing(sage, monkeypatch):
    app, client = sage
    supervisor = _Supervisor()
    app._supervisor = supervisor

    def fake_resolve(text, runner=None):
        return media.PlayResult(
            request=media.PlayRequest(original=text, query="nothing"),
            error='No video found for "nothing".',
        )

    monkeypatch.setattr(routes, "resolve_play_request", fake_resolve)

    response = client.post("/api/chat/stream", json={"text": "play nothing", "agent_id": "friday"}, headers=HEADERS)

    assert response.status_code == 422
    assert "No video found" in response.json()["detail"]
    assert supervisor.goals == []
