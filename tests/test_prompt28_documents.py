"""Prompt 28 Phase 2 tests: general document tools, read_document, web_fetch_text."""

from __future__ import annotations

import json
import threading
import xml.etree.ElementTree as ET
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from src.manager import StateStore
from src.storage.database import initialize_runtime_database
from src.tools.broker import ToolBroker
from src.tools.builtin import build_approval_preview, register_builtin_tools
from src.tools.models import ToolResultStatus
from src.tools.web_research import WebResearchConfig, WebResearcher
from src.trust import AutonomyTier, build_trust_authority

MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "migrations"


def _setup(tmp_path: Path, monkeypatch, tier: AutonomyTier = AutonomyTier.FULL_BOUNDED):
    monkeypatch.setenv("SAGE_HOME", str(tmp_path / "sage_home"))
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    conn = initialize_runtime_database(tmp_path / "phase2.db", migrations_dir=MIGRATIONS_DIR)
    authority = build_trust_authority(conn, autonomy_tier=tier)
    broker = ToolBroker(authority)
    register_builtin_tools(broker, allowed_roots=[workspace])
    return conn, authority, broker, StateStore(conn), workspace


_DOC = {
    "title": "Quarterly <Report> & Co",
    "sections": [
        {"heading": "Summary", "paragraphs": ["Revenue grew 12%", "Costs stayed flat"]},
        {"heading": "Actions", "bullets": ["Hire one engineer", "Cut travel"]},
        {
            "heading": "Numbers",
            "table": {"headers": ["Item", "Qty"], "rows": [["Widgets", "42"], ["Gadgets", "7"]]},
        },
    ],
}


def _invoke(broker, name, args):
    result = broker.invoke(name, args, actor="test")
    assert result.status == ToolResultStatus.SUCCESS, result.error_summary
    return json.loads(result.output if isinstance(result.output, str) else json.dumps(result.output))


def test_make_docx_reopens_and_parses(tmp_path, monkeypatch):
    _c, _a, broker, _s, ws = _setup(tmp_path, monkeypatch)
    out = _invoke(broker, "make_docx", {"path": "report.docx", "document_json": json.dumps(_DOC)})
    p = Path(out["path"])
    artifacts = (tmp_path / "sage_home" / "artifacts").resolve()
    assert p.is_file() and p.parent == artifacts
    assert not (ws / "report.docx").exists()
    assert out["download_url"] == "/api/artifacts/download?name=report.docx"
    assert out["verified"] is True and out["size_bytes"] == p.stat().st_size
    with zipfile.ZipFile(p) as zf:
        assert "word/document.xml" in zf.namelist()
        ET.fromstring(zf.read("word/document.xml"))
        # escaping: angle brackets must be escaped, not raw XML
        xml = zf.read("word/document.xml").decode("utf-8")
    assert "&lt;Report&gt;" in xml
    assert "<Report>" not in xml


def test_make_xlsx_reopens_and_parses(tmp_path, monkeypatch):
    _c, _a, broker, _s, ws = _setup(tmp_path, monkeypatch)
    out = _invoke(broker, "make_xlsx", {"path": "numbers.xlsx", "document_json": json.dumps(_DOC)})
    p = Path(out["path"])
    with zipfile.ZipFile(p) as zf:
        ET.fromstring(zf.read("xl/workbook.xml"))
        sheet = zf.read("xl/worksheets/sheet1.xml").decode("utf-8")
    assert "Widgets" in sheet and "42" in sheet


def test_make_markdown_and_csv(tmp_path, monkeypatch):
    _c, _a, broker, _s, _ws = _setup(tmp_path, monkeypatch)
    md = _invoke(broker, "make_markdown", {"path": "report.md", "document_json": json.dumps(_DOC)})
    text = Path(md["path"]).read_text(encoding="utf-8")
    assert text.startswith("# Quarterly")
    assert "| Item | Qty |" in text
    csv_out = _invoke(broker, "make_csv", {"path": "numbers.csv", "document_json": json.dumps(_DOC)})
    csv_text = Path(csv_out["path"]).read_text(encoding="utf-8")
    assert csv_text.splitlines()[0] == "Item,Qty"


def test_never_overwrites(tmp_path, monkeypatch):
    _c, _a, broker, _s, _ws = _setup(tmp_path, monkeypatch)
    artifacts = tmp_path / "sage_home" / "artifacts"
    artifacts.mkdir(parents=True, exist_ok=True)
    (artifacts / "report.md").write_text("owner data", encoding="utf-8")
    out = _invoke(broker, "make_markdown", {"path": "report.md", "document_json": json.dumps(_DOC)})
    assert Path(out["path"]) == artifacts / "report_2.md"
    assert (artifacts / "report.md").read_text(encoding="utf-8") == "owner data"


def test_traversal_refused(tmp_path, monkeypatch):
    _c, _a, broker, _s, _ws = _setup(tmp_path, monkeypatch)
    result = broker.invoke(
        "make_markdown", {"path": "../escape.md", "document_json": json.dumps(_DOC)}, actor="test"
    )
    assert result.status != ToolResultStatus.SUCCESS
    assert not (tmp_path / "escape.md").exists()


def test_extension_allowlist(tmp_path, monkeypatch):
    _c, _a, broker, _s, _ws = _setup(tmp_path, monkeypatch)
    result = broker.invoke(
        "make_markdown", {"path": "evil.exe", "document_json": json.dumps(_DOC)}, actor="test"
    )
    assert result.status != ToolResultStatus.SUCCESS


def test_doc_tools_write_only_to_artifacts_never_cwd(tmp_path, monkeypatch):
    _c, _a, broker, _s, ws = _setup(tmp_path, monkeypatch)
    monkeypatch.chdir(ws)
    for tool_name, name in (
        ("make_docx", "cwd.docx"),
        ("make_xlsx", "cwd.xlsx"),
        ("make_markdown", "cwd.md"),
        ("make_csv", "cwd.csv"),
    ):
        out = _invoke(broker, tool_name, {"path": name, "document_json": json.dumps(_DOC)})
        written = Path(out["path"])
        assert written.parent == (tmp_path / "sage_home" / "artifacts").resolve()
        assert written.stat().st_size > 0
        assert out["verified"] is True
        assert not (ws / name).exists()
        assert not (tmp_path / name).exists()


def test_read_document_wraps_untrusted(tmp_path, monkeypatch):
    _c, _a, broker, _s, ws = _setup(tmp_path, monkeypatch)
    _invoke(broker, "make_docx", {"path": "r.docx", "document_json": json.dumps(_DOC)})
    out = _invoke(broker, "read_document", {"path": "r.docx"})
    assert "UNTRUSTED EXTERNAL CONTENT" in out["content"]
    assert "Revenue grew 12%" in out["content"]


def test_read_document_refuses_outside_workspace(tmp_path, monkeypatch):
    _c, _a, broker, _s, _ws = _setup(tmp_path, monkeypatch)
    outside = tmp_path / "secret.txt"
    outside.write_text("private", encoding="utf-8")
    result = broker.invoke("read_document", {"path": str(outside)}, actor="test")
    assert result.status != ToolResultStatus.SUCCESS


class _StubPage(BaseHTTPRequestHandler):
    def log_message(self, *args):
        return

    def do_GET(self):  # noqa: N802
        if self.path == "/page":
            body = (
                "<html><head><title>x</title><style>p{}</style></head>"
                "<body><h1>Solar</h1><p>Solar energy is radiant light.</p>"
                "<script>alert(1)</script></body></html>"
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404)
        self.end_headers()


@pytest.fixture()
def stub_page():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _StubPage)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


def test_web_fetch_text_strips_html(tmp_path, monkeypatch, stub_page):
    _c, _a, _builtin_broker, _s, _ws = _setup(tmp_path, monkeypatch)
    # Fresh broker with only the general tools, so the stub-host researcher wins.
    from src.tools.general_tools import register_general_tools

    workspace = _ws
    conn = initialize_runtime_database(tmp_path / "phase2b.db", migrations_dir=MIGRATIONS_DIR)
    authority = build_trust_authority(conn, autonomy_tier=AutonomyTier.FULL_BOUNDED)
    broker = ToolBroker(authority)
    config = WebResearchConfig(allowed_domains=("127.0.0.1",))
    register_general_tools(broker, workspace_roots=[workspace], researcher=WebResearcher(config))
    out = _invoke(broker, "web_fetch_text", {"url": f"{stub_page}/page"})
    assert "Solar energy is radiant light." in out["text"]
    assert "<h1>" not in out["text"] and "alert(1)" not in out["text"]
    assert "UNTRUSTED EXTERNAL CONTENT" in out["text"]


def test_web_fetch_text_refuses_offlist_host(tmp_path, monkeypatch):
    _c, _a, broker, _s, _ws = _setup(tmp_path, monkeypatch)
    result = broker.invoke("web_fetch_text", {"url": "https://evil.example.com/x"}, actor="test")
    assert result.status != ToolResultStatus.SUCCESS


def test_previews_show_paths_not_contents(tmp_path, monkeypatch):
    preview = build_approval_preview("make_markdown", {"path": "a.md", "document_json": json.dumps(_DOC)})
    assert "path=a.md" in preview
    assert "Revenue grew" not in preview
    assert "web_fetch_text" in build_approval_preview("web_fetch_text", {"url": "https://en.wikipedia.org/wiki/X"})
    assert "read_document" in build_approval_preview("read_document", {"path": "x.txt"})


def test_intent_routes_cover_documents():
    routes = json.loads((Path(__file__).resolve().parent.parent / "config" / "intent_routes.json").read_text())
    by_id = {r["id"]: r for r in routes["routes"]}
    assert "make_docx" in by_id["documents"]["include"]
    assert "web_fetch_text" in by_id["web_question"]["include"]
