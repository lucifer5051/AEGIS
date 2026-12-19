"""Prompt 27 Phase A: web_research, make_pdf and email_send.

Everything is local: a 127.0.0.1 stub HTTP server for research, a fake SMTP
client for email, and no real network egress or email delivery.
"""

from __future__ import annotations

import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from src.manager import StateStore
from src.storage.database import initialize_runtime_database
from src.tools.assistant import (
    EMAIL_SEND_TOOL,
    MAKE_PDF_TOOL,
    WEB_RESEARCH_TOOL,
    describe_assistant_preview,
    preflight_email_args,
    resolve_pdf_path,
)
from src.tools.broker import ToolBroker
from src.tools.builtin import build_approval_preview, register_builtin_tools
from src.tools.email_sender import (
    DAILY_LIMIT,
    EmailError,
    EmailPolicy,
    EmailSender,
    RateLimiter,
    SmtpSettings,
    validate_recipients,
)
from src.tools.models import ToolResultStatus
from src.tools.pdf_writer import build_pdf, escape_pdf_text, write_pdf
from src.tools.web_research import (
    UNTRUSTED_FOOTER,
    UNTRUSTED_HEADER,
    WebResearchConfig,
    WebResearchError,
    WebResearcher,
    format_untrusted,
)
from src.trust import ActionRisk, AutonomyTier, build_trust_authority

MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "migrations"
OWNER = "owner@example.com"
PASSWORD = "smtp-pass-should-never-leak"


# ---------------------------------------------------------------------------
# Local stub HTTP server (Wikipedia API shape)
# ---------------------------------------------------------------------------
class _StubWikiHandler(BaseHTTPRequestHandler):
    pages = {"Solar_energy": "Solar energy is radiant light and heat from the Sun. " * 40}

    def log_message(self, *args):  # silence the test output
        return

    def _json(self, payload: dict) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802 - stdlib API
        if self.path.startswith("/redirect"):
            self.send_response(302)
            self.send_header("Location", "http://example.com/elsewhere")
            self.end_headers()
            return
        if self.path.startswith("/w/api.php"):
            self._json(
                {
                    "query": {
                        "search": [
                            {"title": "Solar energy"},
                            {"title": "Solar power"},
                        ]
                    }
                }
            )
            return
        if self.path.startswith("/api/rest_v1/page/summary/"):
            title = self.path.rsplit("/", 1)[-1]
            self._json(
                {
                    "title": title.replace("_", " "),
                    "extract": self.pages.get(title, "summary text"),
                    "content_urls": {
                        "desktop": {"page": f"http://127.0.0.1/wiki/{title}"}
                    },
                }
            )
            return
        self.send_response(404)
        self.end_headers()


@pytest.fixture()
def stub_wiki():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _StubWikiHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}", server
    finally:
        server.shutdown()
        server.server_close()


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------
def _setup(tmp_path: Path, monkeypatch, tier: AutonomyTier = AutonomyTier.SUPERVISED):
    monkeypatch.setenv("SAGE_HOME", str(tmp_path / "sage_home"))
    monkeypatch.setenv("SAGE_OWNER_EMAIL", OWNER)
    monkeypatch.delenv("SAGE_EMAIL_ALLOWED_RECIPIENTS", raising=False)
    monkeypatch.setenv("SAGE_SMTP_USER", OWNER)
    monkeypatch.setenv("SAGE_SMTP_PASSWORD", PASSWORD)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    conn = initialize_runtime_database(tmp_path / "phase_a.db", migrations_dir=MIGRATIONS_DIR)
    authority = build_trust_authority(conn, autonomy_tier=tier)
    broker = ToolBroker(authority)
    register_builtin_tools(broker, allowed_roots=[workspace])
    store = StateStore(conn)
    return conn, authority, broker, store, workspace


# ---------------------------------------------------------------------------
# A1: web research
# ---------------------------------------------------------------------------
def test_web_research_returns_wrapped_untrusted_sources(stub_wiki):
    base, _server = stub_wiki
    config = WebResearchConfig(allowed_domains=("127.0.0.1",), wikipedia_base=base)
    results = WebResearcher(config).search("solar energy", 2)
    assert [r["title"] for r in results] == ["Solar energy", "Solar power"]
    text = format_untrusted(results)
    assert text.startswith(UNTRUSTED_HEADER)
    assert text.endswith(UNTRUSTED_FOOTER)
    assert "Solar energy" in text
    assert "http://127.0.0.1/wiki/Solar_energy" in text
    # capped for the planner
    assert len(text) <= 4200


def test_web_research_caps_text_at_4000_chars():
    results = [{"title": "T", "url": "u", "text": "x" * 50_000}]
    text = format_untrusted(results)
    assert len(text) <= 4100


def test_web_research_refuses_hosts_outside_the_allowlist():
    researcher = WebResearcher(WebResearchConfig(allowed_domains=("en.wikipedia.org",)))
    with pytest.raises(WebResearchError) as excinfo:
        researcher.fetch("https://evil.example.com/page")
    assert excinfo.value.code == "WEB_HOST_DENIED"


def test_web_research_refuses_userinfo_and_plain_http():
    researcher = WebResearcher(WebResearchConfig(allowed_domains=("en.wikipedia.org",)))
    with pytest.raises(WebResearchError) as excinfo:
        researcher.fetch("https://user:pass@en.wikipedia.org/wiki/X")
    assert excinfo.value.code == "WEB_URL_DENIED"
    with pytest.raises(WebResearchError) as excinfo:
        researcher.fetch("http://en.wikipedia.org/wiki/X")
    assert excinfo.value.code == "WEB_URL_DENIED"


def test_web_research_refuses_redirect_to_another_host(stub_wiki):
    base, _server = stub_wiki
    config = WebResearchConfig(allowed_domains=("127.0.0.1",), wikipedia_base=base)
    researcher = WebResearcher(config)
    with pytest.raises(WebResearchError) as excinfo:
        researcher.fetch(f"{base}/redirect")
    assert excinfo.value.code in ("WEB_HOST_DENIED", "WEB_FETCH_FAILED")


def test_web_research_tool_runs_through_the_broker(tmp_path, monkeypatch, stub_wiki):
    base, _server = stub_wiki
    conn, _authority, broker, _store, _workspace = _setup(
        tmp_path, monkeypatch, AutonomyTier.FULL_BOUNDED
    )
    # Re-register the research tool against the stub server.
    from src.tools.assistant import replace_assistant_tools

    config = WebResearchConfig(allowed_domains=("127.0.0.1",), wikipedia_base=base)
    replace_assistant_tools(
        broker, workspace_roots=[_workspace], researcher=WebResearcher(config)
    )
    # FULL_BOUNDED auto-allows HIGH, so the research call runs inline.
    result = broker.invoke("web_research", {"query": "solar"}, actor="test")
    assert result.status == ToolResultStatus.SUCCESS, result.error_summary
    assert UNTRUSTED_HEADER in result.output
    conn.close()


# ---------------------------------------------------------------------------
# A2: PDF
# ---------------------------------------------------------------------------
def test_pdf_structure_and_escaping():
    data = build_pdf("Report (draft) \\ final", "héllo 世界 (body)")
    assert data.startswith(b"%PDF-1.4")
    assert data.rstrip().endswith(b"%%EOF")
    assert b"/Type /Catalog" in data
    assert b"/BaseFont /Helvetica" in data
    assert b"Report \\(draft\\) \\\\ final" in data
    # non-Latin-1 characters are replaced, never emitted raw, and parentheses in
    # the body stay escaped (an unescaped ')' would terminate the PDF string).
    assert b"\xe4\xb8\x96" not in data
    assert b"(h\xe9llo ?? \\(body\\))" in data
    assert escape_pdf_text("a(b)c\\d") == "a\\(b\\)c\\\\d"


def test_pdf_pages_automatically():
    data = build_pdf("Long", ("para " * 40 + "\n") * 120)
    assert data.count(b"/Type /Page ") >= 3
    assert b"/Count " in data


def test_write_pdf_refuses_overwrite(tmp_path):
    target = tmp_path / "doc.pdf"
    write_pdf(target, "T", "body")
    with pytest.raises(FileExistsError):
        write_pdf(target, "T", "body")


_FULL_REPORT = (
    "Introduction\n\n"
    + ("Solar power converts sunlight into electricity with steadily falling costs. " * 90)
    + "\n\nFindings\n\n"
    + "Sources: https://en.wikipedia.org/wiki/Solar_energy "
    + "https://www.iea.org/energy-system/renewables/solar-pv "
    + "https://www.nrel.gov/research/re-photovoltaics.html\n"
)


def test_make_pdf_writes_only_to_artifacts_never_cwd(tmp_path, monkeypatch):
    # Round 5: make_pdf must write into SAGE_HOME/artifacts regardless of the
    # process cwd; the repo/workspace must stay clean and the card must carry
    # the download payload.
    conn, _authority, broker, _store, workspace = _setup(
        tmp_path, monkeypatch, AutonomyTier.FULL_BOUNDED
    )
    import os

    monkeypatch.chdir(workspace)  # cwd must be irrelevant
    result = broker.invoke(
        "make_pdf",
        {"title": "Solar Power Report", "text": _FULL_REPORT, "filename": "solar.pdf"},
        actor="test",
    )
    assert result.status == ToolResultStatus.SUCCESS, result.error_summary
    artifacts = tmp_path / "sage_home" / "artifacts"
    written = artifacts / "solar.pdf"
    assert written.exists()
    assert written.stat().st_size > 0
    assert written.read_bytes().startswith(b"%PDF-")
    assert not (workspace / "solar.pdf").exists()
    payload = json.loads(result.output)
    assert payload["download_url"] == "/api/artifacts/download?name=solar.pdf"
    assert payload["verified"] is True
    assert payload["size_bytes"] == written.stat().st_size
    # second write must pick a unique name, not overwrite and not crash
    again = broker.invoke(
        "make_pdf",
        {"title": "Solar Power Report", "text": _FULL_REPORT, "filename": "solar.pdf"},
        actor="test",
    )
    assert again.status == ToolResultStatus.SUCCESS, again.error_summary
    second_path = json.loads(again.output)["path"]
    assert Path(second_path) == artifacts / "solar_2.pdf"
    assert Path(second_path).exists()
    conn.close()


def test_make_pdf_refuses_traversal_and_bad_names(tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    for bad in ("../escape.pdf", "sub/dir.pdf", ".hidden.pdf", "notes.txt", "bad|name.pdf"):
        with pytest.raises(ValueError):
            resolve_pdf_path(bad, [root])
    assert resolve_pdf_path("ok name-1.pdf", [root]).parent == root.resolve()


def test_make_pdf_respects_the_filesystem_policy(tmp_path, monkeypatch):
    conn, _authority, broker, _store, _workspace = _setup(
        tmp_path, monkeypatch, AutonomyTier.FULL_BOUNDED
    )
    result = broker.invoke(
        "make_pdf", {"title": "T", "text": "body", "filename": "../../evil.pdf"}, actor="test"
    )
    assert result.status == ToolResultStatus.ERROR
    conn.close()


def test_make_pdf_never_reports_success_on_unwritable_folder(tmp_path, monkeypatch):
    # SAGE_HOME points at a plain file, so artifacts/ cannot be created there:
    # the tool must fail loudly, never claim success.
    blocker = tmp_path / "blocked_home"
    blocker.write_text("not a directory", encoding="utf-8")
    conn, _authority, broker, _store, _workspace = _setup(
        tmp_path, monkeypatch, AutonomyTier.FULL_BOUNDED
    )
    monkeypatch.setenv("SAGE_HOME", str(blocker))
    result = broker.invoke(
        "make_pdf", {"title": "T", "text": "body", "filename": "t.pdf"}, actor="test"
    )
    assert result.status == ToolResultStatus.ERROR, result.output
    conn.close()


# ---------------------------------------------------------------------------
# A3: email
# ---------------------------------------------------------------------------
class FakeSMTP:
    instances: list = []

    def __init__(self, host, port, context=None, timeout=None):
        self.host = host
        self.port = port
        self.context = context
        self.timeout = timeout
        self.logged_in = None
        self.messages = []
        FakeSMTP.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False

    def login(self, user, password):
        self.logged_in = (user, password)

    def send_message(self, message):
        self.messages.append(message)


@pytest.fixture()
def fake_smtp(monkeypatch):
    import src.tools.email_sender as sender_module

    FakeSMTP.instances = []
    monkeypatch.setattr(sender_module.smtplib, "SMTP_SSL", FakeSMTP)
    return FakeSMTP


def _sender(tmp_path: Path, monkeypatch, workspace: Path, limit: int = DAILY_LIMIT) -> EmailSender:
    monkeypatch.setenv("SAGE_SMTP_USER", OWNER)
    monkeypatch.setenv("SAGE_SMTP_PASSWORD", PASSWORD)
    return EmailSender(
        policy=EmailPolicy(allowed_recipients=(OWNER,)),
        smtp=SmtpSettings(host="smtp.example.com", port=465),
        workspace_roots=[workspace],
        limiter=RateLimiter(tmp_path / "rate.json", limit=limit),
    )


def test_email_success_with_attachment(tmp_path, monkeypatch, fake_smtp):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    pdf = workspace / "summary.pdf"
    write_pdf(pdf, "Solar", "body")
    sender = _sender(tmp_path, monkeypatch, workspace)
    result = sender.send(OWNER, "Solar summary", "Here is the summary.", str(pdf))
    assert result["status"] == "sent"
    assert result["attachment"] == "summary.pdf"
    client = fake_smtp.instances[0]
    assert client.host == "smtp.example.com" and client.port == 465
    assert client.timeout == 20.0
    assert client.context is not None  # ssl.create_default_context()
    assert client.logged_in == (OWNER, PASSWORD)
    message = client.messages[0]
    assert message["To"] == OWNER
    assert message["Subject"] == "Solar summary"
    attachments = [part.get_filename() for part in message.walk() if part.get_filename()]
    assert attachments == ["summary.pdf"]


def test_email_recipient_denied_before_approval(tmp_path, monkeypatch):
    conn, _authority, broker, _store, workspace = _setup(tmp_path, monkeypatch)
    result = broker.invoke(
        "email_send",
        {"to": "stranger@example.com", "subject": "hi", "body": "b"},
        actor="test",
    )
    assert result.status == ToolResultStatus.DENIED
    assert result.error_summary.startswith("EMAIL_RECIPIENT_DENIED")
    # No approval card was created for a disallowed recipient.
    assert result.approval_request_id is None
    count = conn.execute("SELECT COUNT(*) FROM approval_requests;").fetchone()[0]
    assert count == 0
    conn.close()


def test_email_rejects_header_injection(tmp_path, monkeypatch):
    conn, _authority, broker, _store, _workspace = _setup(tmp_path, monkeypatch)
    injected = broker.invoke(
        "email_send",
        {
            "to": OWNER,
            "subject": "hello\nBcc: attacker@example.com",
            "body": "b",
        },
        actor="test",
    )
    assert injected.status == ToolResultStatus.DENIED
    assert injected.error_summary.startswith("EMAIL_HEADER_INVALID")
    assert injected.approval_request_id is None
    to_injected = broker.invoke(
        "email_send",
        {"to": f"{OWNER}\nBcc: attacker@example.com", "subject": "s", "body": "b"},
        actor="test",
    )
    assert to_injected.status == ToolResultStatus.DENIED
    assert to_injected.approval_request_id is None
    conn.close()


def test_email_rejects_oversize_and_outside_workspace_attachments(tmp_path, monkeypatch):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    sender = _sender(tmp_path, monkeypatch, workspace)
    big = workspace / "big.pdf"
    big.write_bytes(b"%PDF-1.4" + b"0" * (5 * 1024 * 1024 + 10))
    with pytest.raises(EmailError) as excinfo:
        sender.send(OWNER, "s", "b", str(big))
    assert excinfo.value.code == "EMAIL_ATTACHMENT_DENIED"

    outside = tmp_path / "outside.pdf"
    outside.write_bytes(b"%PDF-1.4\n")
    with pytest.raises(EmailError) as excinfo:
        sender.send(OWNER, "s", "b", str(outside))
    assert excinfo.value.code == "EMAIL_ATTACHMENT_DENIED"

    wrong_type = workspace / "notes.exe"
    wrong_type.write_bytes(b"MZ")
    with pytest.raises(EmailError) as excinfo:
        sender.send(OWNER, "s", "b", str(wrong_type))
    assert excinfo.value.code == "EMAIL_ATTACHMENT_DENIED"


def test_email_daily_rate_limit(tmp_path, monkeypatch, fake_smtp):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    sender = _sender(tmp_path, monkeypatch, workspace, limit=1)
    sender.send(OWNER, "one", "body")
    with pytest.raises(EmailError) as excinfo:
        sender.send(OWNER, "two", "body")
    assert excinfo.value.code == "EMAIL_RATE_LIMITED"


def test_email_missing_credentials_reports_clearly(tmp_path, monkeypatch):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    monkeypatch.delenv("SAGE_SMTP_PASSWORD", raising=False)
    sender = EmailSender(
        policy=EmailPolicy(allowed_recipients=(OWNER,)),
        workspace_roots=[workspace],
        limiter=None,
    )
    with pytest.raises(EmailError) as excinfo:
        sender.send(OWNER, "s", "b")
    assert excinfo.value.code == "EMAIL_CREDENTIALS_MISSING"
    assert PASSWORD not in str(excinfo.value)


def test_email_password_never_in_logs(tmp_path, monkeypatch, fake_smtp, caplog):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    pdf = workspace / "s.pdf"
    write_pdf(pdf, "Solar", "body")
    sender = _sender(tmp_path, monkeypatch, workspace)
    with caplog.at_level(logging.DEBUG):
        sender.send(OWNER, "Solar", "body", str(pdf))
    for record in caplog.records:
        assert PASSWORD not in record.getMessage()
        assert PASSWORD not in str(record.args)


def test_email_allowlist_defaults_to_owner_and_rejects_others(monkeypatch):
    monkeypatch.setenv("SAGE_OWNER_EMAIL", OWNER)
    monkeypatch.delenv("SAGE_EMAIL_ALLOWED_RECIPIENTS", raising=False)
    policy = EmailPolicy.from_env()
    assert policy.allowed_recipients == (OWNER,)
    with pytest.raises(EmailError) as excinfo:
        validate_recipients("other@example.com", policy)
    assert excinfo.value.code == "EMAIL_RECIPIENT_DENIED"
    assert validate_recipients(OWNER.upper(), policy) == [OWNER.upper()]
    with pytest.raises(EmailError):
        validate_recipients("a@b.com,c@d.com,e@f.com,g@h.com", policy)


def test_email_preflight_returns_reason_without_contacting_network(tmp_path, monkeypatch):
    monkeypatch.setenv("SAGE_OWNER_EMAIL", OWNER)
    monkeypatch.delenv("SAGE_EMAIL_ALLOWED_RECIPIENTS", raising=False)
    reason = preflight_email_args({"to": "x@example.com", "subject": "s", "body": "b"})
    assert reason is not None and reason.startswith("EMAIL_RECIPIENT_DENIED")


def test_email_approval_preview_is_honest(tmp_path, monkeypatch):
    conn, _authority, broker, _store, workspace = _setup(tmp_path, monkeypatch)
    pdf = workspace / "summary.pdf"
    write_pdf(pdf, "Solar", "body")
    preview = build_approval_preview(
        "email_send",
        {
            "to": OWNER,
            "subject": "Solar summary",
            "body": "word " * 200,
            "attachment_path": str(pdf),
        },
    )
    assert f"To: {OWNER}" in preview
    assert "Subject: Solar summary" in preview
    assert "summary.pdf" in preview and str(pdf.stat().st_size) in preview
    assert "content may include text from the web" in preview
    body_line = [line for line in preview.splitlines() if line.startswith("Body (first 300 chars)")][0]
    assert len(body_line) <= len("Body (first 300 chars): ") + 301
    assert PASSWORD not in preview
    conn.close()


def test_email_send_is_critical_and_always_asks(tmp_path, monkeypatch):
    assert EMAIL_SEND_TOOL.risk == ActionRisk.CRITICAL
    assert MAKE_PDF_TOOL.risk == ActionRisk.MEDIUM
    assert WEB_RESEARCH_TOOL.risk == ActionRisk.LOW
    conn, _authority, broker, _store, workspace = _setup(
        tmp_path, monkeypatch, AutonomyTier.FULL_BOUNDED
    )
    pdf = workspace / "summary.pdf"
    write_pdf(pdf, "Solar", "body")
    result = broker.invoke(
        "email_send",
        {"to": OWNER, "subject": "s", "body": "b", "attachment_path": str(pdf)},
        actor="test",
    )
    assert result.status == ToolResultStatus.DENIED
    assert result.error_summary == "ApprovalRequiredError"
    assert result.approval_request_id is not None
    conn.close()


def test_intent_routes_cover_research_pdf_email():
    table = json.loads(
        (Path(__file__).resolve().parent.parent / "config" / "intent_routes.json").read_text(
            encoding="utf-8"
        )
    )
    routes = table["routes"]
    research = next(
        route
        for route in routes
        if any("research" in phrase for phrase in route["phrases"])
    )
    for tool in ("web_research", "make_pdf", "email_send"):
        assert tool in research["prefer"]
    assert any(tool.startswith("windows.") for tool in research.get("exclude", []))


def test_make_pdf_quality_gate_rejects_thin_report_and_accepts_complete_one(tmp_path, monkeypatch):
    from src.tools.assistant import pdf_quality_gaps

    assert "a real descriptive title" in pdf_quality_gaps("", "body")
    gaps = pdf_quality_gaps("Solar Power Report", "Summary body")
    assert any("600 words" in g for g in gaps)
    assert any("3 distinct cited" in g for g in gaps)
    assert any("section headings" in g for g in gaps)
    assert pdf_quality_gaps("Solar Power Report", _FULL_REPORT) == []

    conn, _authority, broker, _store, _workspace = _setup(
        tmp_path, monkeypatch, AutonomyTier.FULL_BOUNDED
    )
    result = broker.invoke(
        "make_pdf",
        {"title": "Solar Power Report", "text": "Summary body", "filename": "thin.pdf"},
        actor="test",
    )
    assert result.status == ToolResultStatus.ERROR
    assert "600 words" in (result.error_summary or "")
    conn.close()


def test_compose_research_report_builds_a_cited_gate_passing_pdf_text():
    from src.tools.assistant import compose_research_report, parse_research_sources, pdf_quality_gaps

    raw = (
        "--- BEGIN UNTRUSTED EXTERNAL CONTENT ---\n"
        "[1] Abacus <https://en.wikipedia.org/wiki/Abacus>\n"
        + ("An abacus is a hand-operated calculating tool. " * 40)
        + "\n[2] Roman abacus <https://en.wikipedia.org/wiki/Roman_abacus>\n"
        + ("Romans used portable counting boards. " * 40)
        + "\n[3] Suanpan <https://en.wikipedia.org/wiki/Suanpan>\n"
        + ("The suanpan is a Chinese abacus. " * 40)
    )
    assert len(parse_research_sources(raw)) == 3
    title, report = compose_research_report(
        "make a pdf about the history of the abacus and give it here", [raw]
    )
    assert title == "The history of the abacus"
    assert pdf_quality_gaps(title, report) == []
    assert "https://en.wikipedia.org/wiki/Suanpan" in report


def test_reconcile_appended_fetched_pages_for_thin_extracts():
    from src.tools.assistant import compose_research_report, parse_research_sources, pdf_quality_gaps

    extracts = "[1] Abacus <https://en.wikipedia.org/wiki/Abacus>\nShort extract."
    pages = [
        f"[{i}] Source {i} <https://en.wikipedia.org/wiki/Topic_{i}>\n" + ("Long page text. " * 80)
        for i in range(1, 4)
    ]
    assert len(parse_research_sources(extracts)) == 1
    title, report = compose_research_report(
        "make a pdf about the abacus", [extracts, *pages], fallback_title="History of the Abacus"
    )
    assert title == "History of the Abacus"
    assert pdf_quality_gaps(title, report) == []
