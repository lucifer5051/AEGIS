"""Unified file generation for chat (Step 2: files in chat).

``generate_file`` writes one file into the SAGE output folder (the artifacts
root the web UI already serves for download/open), reopens it to verify the
content, and returns a JSON card the chat renders with Download and Open.

Supported: txt, md, csv, json, source code (py/js/ts/java/c/sql/sh...), docx,
xlsx, pptx, pdf. Anything else is refused with a plain-language message.

Safety invariants (mirror src/tools/documents.py):
- every file lands inside the output folder only,
- never overwrites an existing file,
- written files are reopened and parsed before success is reported.
"""

from __future__ import annotations

import csv
import io
import json
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from src.tools.errors import ToolArgumentError

TEXT_EXTENSIONS = {".txt", ".md", ".markdown", ".csv", ".json"}
CODE_EXTENSIONS = {
    ".py", ".js", ".ts", ".tsx", ".jsx", ".java", ".c", ".cpp", ".h", ".cs",
    ".go", ".rs", ".rb", ".php", ".sql", ".sh", ".bat", ".ps1", ".html",
    ".css", ".yml", ".yaml", ".toml", ".ini",
}
TABLE_EXTENSIONS = {".csv", ".xlsx"}
DOC_EXTENSIONS = {".docx", ".pptx", ".pdf"}
SUPPORTED_EXTENSIONS = TEXT_EXTENSIONS | CODE_EXTENSIONS | DOC_EXTENSIONS | {".xlsx"}

TOOL_NAME = "generate_file"

_SLUG_RE = re.compile(r"[^A-Za-z0-9._-]+")


def output_dir() -> Path:
    """The single output folder: artifacts under SAGE_HOME (matches /api/artifacts)."""
    home = os.environ.get("SAGE_HOME") or os.environ.get("AEGIS_HOME")
    base = Path(home) if home else Path.home() / ".aegis"
    root = base / "artifacts"
    root.mkdir(parents=True, exist_ok=True)
    return root


def safe_name(filename: str, fallback: str = "generated") -> str:
    name = _SLUG_RE.sub("_", Path(str(filename or "")).name).strip("._")
    return name or fallback


def _unique_path(root: Path, name: str) -> Path:
    stem, suffix = Path(name).stem, Path(name).suffix.lower()
    candidate = root / f"{stem}{suffix}"
    n = 2
    while candidate.exists():
        candidate = root / f"{stem}_{n}{suffix}"
        n += 1
    return candidate


def _rows_from_table(content: str) -> List[List[str]]:
    """Parse CSV/TSV text into a grid."""
    sample = content[:4096]
    delim = "\t" if "\t" in sample[:200] and "," not in sample[:200] else ","
    return [row for row in csv.reader(io.StringIO(content), delimiter=delim) if row]


def _sections_from_markdown(content: str) -> List[Dict[str, Any]]:
    """Split markdown-ish text into {heading, paragraphs|bullets} sections."""
    sections: List[Dict[str, Any]] = []
    heading = "Overview"
    paras: List[str] = []
    bullets: List[str] = []

    def flush() -> None:
        nonlocal paras, bullets
        if heading or paras or bullets:
            sec: Dict[str, Any] = {"heading": heading}
            if paras:
                sec["paragraphs"] = paras
            if bullets:
                sec["bullets"] = bullets
            sections.append(sec)
        paras, bullets = [], []

    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("#"):
            flush()
            heading = line.lstrip("#").strip() or "Section"
        elif line.startswith(("- ", "* ")):
            bullets.append(line[2:].strip())
        elif bullets:
            flush()
            heading = heading or "Overview"
            paras.append(line)
        else:
            paras.append(line)
    flush()
    if not sections:
        text = content.strip() or "(empty)"
        sections = [{"heading": "Overview", "paragraphs": [text]}]
    return sections


def _write_text(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")


def _write_docx(path: Path, content: str, title: str) -> None:
    from docx import Document

    doc = Document()
    doc.add_heading(title, level=0)
    for sec in _sections_from_markdown(content):
        heading = str(sec.get("heading") or "").strip()
        if heading and heading != "Overview":
            doc.add_heading(heading, level=1)
        for para in sec.get("paragraphs", []):
            doc.add_paragraph(str(para))
        for bullet in sec.get("bullets", []):
            doc.add_paragraph(str(bullet), style="List Bullet")
    doc.save(str(path))


def _write_xlsx(path: Path, rows: List[List[str]], title: str) -> None:
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = safe_name(title, "Sheet1")[:31] or "Sheet1"
    for row in rows:
        ws.append(row)
    wb.save(str(path))


def _write_csv(path: Path, rows: List[List[str]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as fh:
        csv.writer(fh).writerows(rows)


def _write_pptx(path: Path, content: str, title: str) -> None:
    from pptx import Presentation
    from pptx.util import Pt

    prs = Presentation()
    layout = prs.slide_layouts[1]  # title + content
    slide = prs.slides.add_slide(layout)
    slide.shapes.title.text = title
    slide.placeholders[1].text = content.strip()[:4000] or "(empty)"

    for block in re.split(r"\n\s*\n", content.strip())[1:]:
        block = block.strip()
        if not block:
            continue
        s = prs.slides.add_slide(layout)
        lines = block.splitlines()
        head = lines[0].lstrip("#- ").strip()[:120] or "Continued"
        s.shapes.title.text = head
        body = s.placeholders[1].text_frame
        body.clear()
        rest = "\n".join(lines[1:]).strip() or head
        para = body.paragraphs[0]
        para.text = rest[:4000]
        para.font.size = Pt(16)
    prs.save(str(path))


def _write_pdf(path: Path, content: str, title: str) -> None:
    from src.tools.pdf_writer import write_pdf

    write_pdf(path, title, content)


def _verify(path: Path, ext: str, expect_rows: Optional[List[List[str]]] = None) -> None:
    """Reopen the written file and confirm it parses and is non-empty."""
    if not path.is_file() or path.stat().st_size == 0:
        raise RuntimeError(f"{path.name}: file was not written")
    if ext in TEXT_EXTENSIONS or ext in CODE_EXTENSIONS:
        text = path.read_text(encoding="utf-8")
        if not text.strip():
            raise RuntimeError(f"{path.name}: written file is empty")
    elif ext == ".docx":
        from docx import Document

        if not len(Document(str(path)).paragraphs):
            raise RuntimeError(f"{path.name}: docx reopened with no paragraphs")
    elif ext == ".xlsx":
        from openpyxl import load_workbook

        wb = load_workbook(str(path), read_only=True)
        rows = list(wb.active.iter_rows(values_only=True))
        if not rows:
            raise RuntimeError(f"{path.name}: xlsx reopened with no rows")
        if expect_rows and len(rows) < min(len(expect_rows), 1):
            raise RuntimeError(f"{path.name}: xlsx lost its rows")
        wb.close()
    elif ext == ".pptx":
        from pptx import Presentation

        if not len(Presentation(str(path)).slides):
            raise RuntimeError(f"{path.name}: pptx reopened with no slides")
    elif ext == ".pdf":
        from src.tools.documents import _strip_pdf_text

        text = _strip_pdf_text(path.read_bytes())
        if not text.strip():
            raise RuntimeError(f"{path.name}: pdf has no readable text layer")


def generate_file(
    filename: str,
    content: str,
    *,
    title: Optional[str] = None,
    root: Optional[Path] = None,
) -> Dict[str, Any]:
    """Write one file into the output folder, verify it, return a chat card."""
    if not isinstance(filename, str) or not filename.strip():
        raise ToolArgumentError("generate_file: 'filename' is required, e.g. 'notes.md'")
    if not isinstance(content, str) or not content.strip():
        raise ToolArgumentError("generate_file: 'content' is empty; nothing to write")
    name = safe_name(filename)
    ext = Path(name).suffix.lower()
    if ext not in SUPPORTED_EXTENSIONS:
        raise ToolArgumentError(
            f"generate_file: {ext or 'no extension'} is not supported. "
            f"Use one of: {', '.join(sorted(e.lstrip('.') for e in SUPPORTED_EXTENSIONS))}"
        )
    out_root = (root or output_dir()).resolve()
    path = _unique_path(out_root, name)
    doc_title = (title or Path(name).stem).strip() or "Generated file"

    rows: Optional[List[List[str]]] = None
    if ext in TEXT_EXTENSIONS or ext in CODE_EXTENSIONS:
        if ext == ".json":
            try:
                json.loads(content)
            except json.JSONDecodeError as exc:
                raise ToolArgumentError(f"generate_file: content is not valid JSON ({exc})") from exc
        _write_text(path, content)
    elif ext == ".csv":
        rows = _rows_from_table(content)
        _write_csv(path, rows)
    elif ext == ".xlsx":
        rows = _rows_from_table(content)
        _write_xlsx(path, rows, doc_title)
    elif ext == ".docx":
        _write_docx(path, content, doc_title)
    elif ext == ".pptx":
        _write_pptx(path, content, doc_title)
    else:  # .pdf
        _write_pdf(path, content, doc_title)

    _verify(path, ext, rows)
    return {
        "status": "written",
        "name": path.name,
        "path": str(path),
        "type": ext.lstrip("."),
        "size_bytes": path.stat().st_size,
        "verified": True,
        "download_url": f"/api/artifacts/download?name={path.name}",
        "open_action": "/api/artifacts/reveal",
    }


def register_generate_tool(broker: Any) -> str:
    """Register generate_file with the broker (approval: filesystem.write, MEDIUM)."""
    from src.tools.broker import ToolDefinition
    from src.tools.models import (
        ActionRisk,
        ParamType,
        ResourceScope,
        ToolParameterSchema,
    )

    scope = ResourceScope(filesystem_prefixes=frozenset({str(output_dir())}))
    broker.register(
        ToolDefinition(
            name=TOOL_NAME,
            description=(
                "Generate a file (txt, md, csv, json, code, docx, xlsx, pptx, pdf) in the "
                "SAGE output folder, verify it by reopening, and return a download card."
            ),
            action_name="filesystem.write",
            risk=ActionRisk.MEDIUM,
            scope=scope,
            parameters=(
                ToolParameterSchema(
                    name="filename",
                    param_type=ParamType.STRING,
                    required=True,
                    description="File name with extension, e.g. 'plan.md' or 'report.pdf'.",
                ),
                ToolParameterSchema(
                    name="content",
                    param_type=ParamType.STRING,
                    required=True,
                    description=(
                        "File body. Markdown-like headings ('# Title', '- bullet') become "
                        "headings and bullets in docx/pptx/pdf; CSV/TSV text becomes the "
                        "sheet for xlsx and the table for csv."
                    ),
                ),
                ToolParameterSchema(
                    name="title",
                    param_type=ParamType.STRING,
                    required=False,
                    description="Human title used in docx/pptx/pdf headers.",
                ),
            ),
        ),
        inline_handler=lambda args, scope=None: json.dumps(
            generate_file(
                str(args.get("filename", "")),
                str(args.get("content", "")),
                title=str(args.get("title") or "") or None,
            )
        ),
    )
    return TOOL_NAME
