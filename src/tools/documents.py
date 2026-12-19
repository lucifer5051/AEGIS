"""Structured document tools (Prompt 28 Phase 2.1/2.2). Pure stdlib.

Shared "structured document" input so the planner chooses a format by name:
    {"title": str, "sections": [{"heading": str,
        "paragraphs": [str] | "bullets": [str] | "table": {"headers": [str], "rows": [[str]]}}]}

Tools:
    make_pdf / make_docx / make_xlsx / make_markdown / make_csv  -> create
    read_document                                                -> read back

Safety invariants:
- outputs are confined to workspace roots (no traversal),
- never overwrite an existing file,
- extension allowlist per tool,
- written files are verified by re-opening/parsing before the tool reports success.
"""

from __future__ import annotations

import csv
import io
import json
import re
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence
from xml.etree import ElementTree as ET

from src.tools.errors import ToolArgumentError

DOC_TOOLS = ("make_pdf", "make_docx", "make_xlsx", "make_markdown", "make_csv", "read_document")

EXTENSION_BY_TOOL = {
    "make_pdf": {".pdf"},
    "make_docx": {".docx"},
    "make_xlsx": {".xlsx"},
    "make_markdown": {".md"},
    "make_csv": {".csv"},
}
READ_EXTENSIONS = {".txt", ".md", ".csv", ".json", ".docx", ".xlsx", ".pdf"}
READ_MAX_BYTES = 2 * 1024 * 1024
READ_MAX_CHARS = 20000

# Text that must never land in a generated file (defensive; mirrors forge policy).
_INJECTION_RE = re.compile(r"ignore (all )?previous instructions", re.IGNORECASE)


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def resolve_output_path(
    tool_name: str, path_str: str, workspace_roots: Sequence[Path]
) -> Path:
    """Resolve and validate an output path: allowlisted extension, inside a
    workspace root, and never an existing file (never overwrite)."""
    exts = EXTENSION_BY_TOOL.get(tool_name)
    if not path_str or not isinstance(path_str, str):
        raise ToolArgumentError(f"{tool_name}: a 'path' argument is required")
    p = Path(path_str)
    if p.suffix.lower() not in exts:
        raise ToolArgumentError(
            f"{tool_name}: extension {p.suffix or '(none)'} not allowed; use one of {sorted(exts)}"
        )
    if p.is_absolute():
        candidate = p.resolve()
        inside = any(
            candidate == root.resolve() or root.resolve() in candidate.parents
            for root in workspace_roots
        )
        if not inside:
            raise ToolArgumentError(f"{tool_name}: path is outside the workspace roots")
    else:
        root = Path(workspace_roots[0]).resolve()
        candidate = (root / p).resolve()
        if candidate != root and root not in candidate.parents:
            raise ToolArgumentError(f"{tool_name}: path traversal is not allowed")
    if candidate.exists():
        raise ToolArgumentError(
            f"{tool_name}: refusing to overwrite existing file '{candidate.name}'; choose a new name"
        )
    candidate.parent.mkdir(parents=True, exist_ok=True)
    return candidate


def validate_document(doc: Any) -> Dict[str, Any]:
    """Validate the shared structured-document input. Raises ToolArgumentError."""
    if not isinstance(doc, dict):
        raise ToolArgumentError("document must be an object with 'title' and 'sections'")
    title = str(doc.get("title", "")).strip()
    if not title:
        raise ToolArgumentError("document.title is required")
    if _INJECTION_RE.search(title):
        raise ToolArgumentError("document.title contains prompt-injection-like text; refusing")
    sections = doc.get("sections", [])
    if not isinstance(sections, list) or not sections:
        raise ToolArgumentError("document.sections must be a non-empty list")
    for i, sec in enumerate(sections):
        if not isinstance(sec, dict):
            raise ToolArgumentError(f"sections[{i}] must be an object")
        kinds = [k for k in ("paragraphs", "bullets", "table") if k in sec]
        if not kinds:
            raise ToolArgumentError(f"sections[{i}] needs one of paragraphs/bullets/table")
        if "table" in sec:
            table = sec["table"]
            if not isinstance(table, dict) or not isinstance(table.get("headers"), list):
                raise ToolArgumentError(f"sections[{i}].table needs headers and rows")
            for row in table.get("rows", []):
                if not isinstance(row, list):
                    raise ToolArgumentError(f"sections[{i}].table rows must be lists")
        else:
            for k in kinds:
                if not isinstance(sec[k], list) or not all(isinstance(x, str) for x in sec[k]):
                    raise ToolArgumentError(f"sections[{i}].{k} must be a list of strings")
    return {"title": title, "sections": sections}


def _iter_rows(doc: Dict[str, Any]):
    """Flatten a structured document into (kind, heading, text) triples."""
    yield ("title", "", doc["title"])
    for sec in doc["sections"]:
        heading = str(sec.get("heading", ""))
        if "paragraphs" in sec:
            for para in sec["paragraphs"]:
                yield ("paragraph", heading, para)
        if "bullets" in sec:
            for bullet in sec["bullets"]:
                yield ("bullet", heading, bullet)
        if "table" in sec:
            table = sec["table"]
            yield ("table", heading, table)


# --------------------------------------------------------------------------- markdown


def markdown_text(doc: Dict[str, Any]) -> str:
    lines = [f"# {doc['title']}", ""]
    for sec in doc["sections"]:
        heading = str(sec.get("heading", ""))
        if heading:
            lines.append(f"## {heading}")
            lines.append("")
        for para in sec.get("paragraphs", []):
            lines.append(str(para))
            lines.append("")
        for bullet in sec.get("bullets", []):
            lines.append(f"- {bullet}")
        if "table" in sec:
            table = sec["table"]
            headers = [str(h) for h in table["headers"]]
            lines.append("| " + " | ".join(_md_cell(h) for h in headers) + " |")
            lines.append("|" + "|".join([" --- "] * len(headers)) + "|")
            for row in table.get("rows", []):
                lines.append("| " + " | ".join(_md_cell(c) for c in row) + " |")
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _md_cell(value: Any) -> str:
    text = str(value)
    text = text.replace("|", "\\|").replace("\n", " ")
    # Neutralise markdown link/image syntax in cells.
    text = re.sub(r"\[([^\]]*)\]\(([^)]*)\)", r"\1 (\2)", text)
    return text


def make_markdown_file(path: Path, doc: Dict[str, Any]) -> Path:
    text = markdown_text(doc)
    path.write_text(text, encoding="utf-8")
    verify_markdown(path)
    return path


def verify_markdown(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    if not text.strip():
        raise RuntimeError(f"{path}: written markdown is empty")


# --------------------------------------------------------------------------- csv


def make_csv_file(path: Path, doc: Dict[str, Any]) -> Path:
    """CSV export: the first table section is required; other sections are
    rendered as '# heading: text' comment-style rows (CSV has no headings)."""
    table = None
    for kind, _h, payload in _iter_rows(doc):
        if kind == "table":
            table = payload
            break
    if table is None:
        raise ToolArgumentError("make_csv: the document needs a table section")
    headers = [str(h) for h in table["headers"]]
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow([_csv_cell(h) for h in headers])
    for row in table.get("rows", []):
        writer.writerow([_csv_cell(c) for c in row])
    path.write_text(buf.getvalue(), encoding="utf-8", newline="")
    verify_csv(path, expected_headers=headers)
    return path


def _csv_cell(value: Any) -> str:
    text = str(value)
    if text.startswith(("=", "+", "-", "@")):
        text = "'" + text  # refuse formula-injection into spreadsheet apps
    return text


def verify_csv(path: Path, expected_headers: List[str]) -> None:
    with path.open(newline="", encoding="utf-8") as fh:
        rows = list(csv.reader(fh))
    if not rows or rows[0] != expected_headers:
        raise RuntimeError(f"{path}: written CSV does not round-trip its header row")


# --------------------------------------------------------------------------- docx


def make_docx_file(path: Path, doc: Dict[str, Any]) -> Path:
    content = _docx_document_xml(doc)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
            "</Types>",
        )
        zf.writestr(
            "_rels/.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
            "</Relationships>",
        )
        zf.writestr("word/document.xml", content)
    verify_docx(path)
    return path


def _x(text: Any) -> str:
    return (
        str(text)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def _docx_document_xml(doc: Dict[str, Any]) -> str:
    W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    parts = [
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
        f'<w:document xmlns:w="{W}"><w:body>',
        f'<w:p><w:pPr><w:pStyle w:val="Title"/></w:pPr><w:r><w:t>{_x(doc["title"])}</w:t></w:r></w:p>',
    ]
    seen_headings: set[str] = set()
    for kind, heading, payload in _iter_rows(doc):
        if kind == "title":
            continue
        if heading and heading not in seen_headings:
            seen_headings.add(heading)
            parts.append(
                f'<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>{_x(heading)}</w:t></w:r></w:p>'
            )
        if kind == "paragraph":
            parts.append(f'<w:p><w:r><w:t xml:space="preserve">{_x(payload)}</w:t></w:r></w:p>')
        elif kind == "bullet":
            parts.append(
                '<w:p><w:pPr><w:ind w:left="720"/></w:pPr>'
                f'<w:r><w:t xml:space="preserve">\u2022 {_x(payload)}</w:t></w:r></w:p>'
            )
        elif kind == "table":
            headers = [str(h) for h in payload["headers"]]
            rows = [[str(c) for c in row] for row in payload.get("rows", [])]
            parts.append(
                f'<w:tbl><w:tblPr><w:tblBorders>'
                '<w:top w:val="single" w:sz="4"/><w:left w:val="single" w:sz="4"/>'
                '<w:bottom w:val="single" w:sz="4"/><w:right w:val="single" w:sz="4"/>'
                "</w:tblBorders></w:tblPr>"
            )
            parts.append("<w:tr>" + "".join(
                f'<w:tc><w:tcPr/><w:p><w:r><w:t xml:space="preserve">{_x(h)}</w:t></w:r></w:p></w:tc>'
                for h in headers
            ) + "</w:tr>")
            for row in rows:
                parts.append("<w:tr>" + "".join(
                    f'<w:tc><w:tcPr/><w:p><w:r><w:t xml:space="preserve">{_x(c)}</w:t></w:r></w:p></w:tc>'
                    for c in row
                ) + "</w:tr>")
            parts.append("</w:tbl>")
    parts.append("</w:body></w:document>")
    return "".join(parts)


def verify_docx(path: Path) -> None:
    with zipfile.ZipFile(path) as zf:
        names = zf.namelist()
        if "word/document.xml" not in names or "[Content_Types].xml" not in names:
            raise RuntimeError(f"{path}: written docx is missing required parts")
        ET.fromstring(zf.read("word/document.xml"))  # raises on malformed XML


# --------------------------------------------------------------------------- xlsx


def make_xlsx_file(path: Path, doc: Dict[str, Any]) -> Path:
    """Minimal SpreadsheetML workbook: one sheet per table section
    (falling back to a single sheet of the text content). No formulas."""
    sheets: List[tuple[str, List[List[str]]]] = []
    for kind, heading, payload in _iter_rows(doc):
        if kind != "table":
            continue
        name = re.sub(r"[\\/*?:\[\]]", "_", heading or "Sheet")
        name = name[:31] or "Sheet"
        grid = [[str(h) for h in payload["headers"]]]
        grid += [[str(c) for c in row] for row in payload.get("rows", [])]
        sheets.append((name or "Sheet", grid))
    if not sheets:
        grid = [[doc["title"]]]
        for kind, heading, payload in _iter_rows(doc):
            if kind in ("paragraph", "bullet"):
                grid.append([f"{heading}: " if heading else ""])
                grid.append([str(payload)])
        sheets = [("Sheet1", grid)]

    CT = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    content_types = [
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">',
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>',
        '<Default Extension="xml" ContentType="application/xml"/>',
        f'<Override PartName="/xl/workbook.xml" ContentType="{CT}.sheet.main+xml"/>',
    ]
    for i in range(len(sheets)):
        content_types.append(
            f'<Override PartName="/xl/worksheets/sheet{i + 1}.xml" ContentType="{CT}.sheet+xml"/>'
        )
    content_types.append("</Types>")

    ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    r_ns = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    workbook_sheets = "".join(
        f'<sheet name="{_x(name)}" sheetId="{i + 1}" r:id="rId{i + 1}"/>'
        for i, (name, _g) in enumerate(sheets)
    )
    workbook_rels = "".join(
        f'<Relationship Id="rId{i + 1}" Type="{r_ns}/worksheet" Target="worksheets/sheet{i + 1}.xml"/>'
        for i in range(len(sheets))
    )
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", "".join(content_types))
        zf.writestr(
            "_rels/.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f'<Relationship Id="rId1" Type="{r_ns}/officeDocument" Target="xl/workbook.xml"/>'
            "</Relationships>",
        )
        zf.writestr(
            "xl/workbook.xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<workbook xmlns="{ns}" xmlns:r="{r_ns}"><sheets>{workbook_sheets}</sheets></workbook>',
        )
        zf.writestr(
            "xl/_rels/workbook.xml.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">{workbook_rels}</Relationships>',
        )
        for i, (_name, grid) in enumerate(sheets):
            zf.writestr(f"xl/worksheets/sheet{i + 1}.xml", _xlsx_sheet_xml(grid, ns))
    verify_xlsx(path, expected_sheet_count=len(sheets))
    return path


def _xlsx_sheet_xml(grid: List[List[str]], ns: str) -> str:
    rows_xml = []
    for r, row in enumerate(grid, start=1):
        cells = []
        for c, value in enumerate(row, start=1):
            ref = f"{chr(64 + c)}{r}" if c <= 26 else f"A{chr(64 + c - 26)}{r}"
            if re.fullmatch(r"-?\d+(\.\d+)?", value.strip()):
                cells.append(f'<c r="{ref}"><v>{_x(value.strip())}</v></c>')
            else:
                cells.append(f'<c r="{ref}" t="inlineStr"><is><t xml:space="preserve">{_x(value)}</t></is></c>')
        rows_xml.append(f'<row r="{r}">{"".join(cells)}</row>')
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<worksheet xmlns="{ns}"><sheetData>{"".join(rows_xml)}</sheetData></worksheet>'
    )


def verify_xlsx(path: Path, expected_sheet_count: int = 1) -> None:
    with zipfile.ZipFile(path) as zf:
        for i in range(expected_sheet_count):
            xml = zf.read(f"xl/worksheets/sheet{i + 1}.xml")
            ET.fromstring(xml)  # raises on malformed XML
        ET.fromstring(zf.read("xl/workbook.xml"))


# --------------------------------------------------------------------------- read


def _strip_pdf_text(data: bytes) -> str:
    """Very small text-layer PDF extractor: text inside parentheses of
    Tj/TJ operators in uncompressed streams. Returns '' when absent."""
    texts: List[str] = []
    for m in re.finditer(rb"\((?:\\.|[^\\()])*\)", data):
        raw = m.group(0)[1:-1]
        try:
            texts.append(raw.decode("latin-1"))
        except Exception:
            continue
    joined = " ".join(t for t in texts if t.strip())
    return joined


def read_document(
    path_str: str, workspace_roots: Sequence[Path], max_chars: int = READ_MAX_CHARS
) -> Dict[str, Any]:
    """Read a document (txt/md/csv/json/docx/xlsx, simple text-layer PDF).
    The result is wrapped as UNTRUSTED EXTERNAL CONTENT by the caller."""
    if not path_str:
        raise ToolArgumentError("read_document: a 'path' argument is required")
    p = Path(path_str)
    ext = p.suffix.lower()
    if ext not in READ_EXTENSIONS:
        raise ToolArgumentError(
            f"read_document: extension {ext or '(none)'} not supported; allowed: {sorted(READ_EXTENSIONS)}"
        )
    if p.is_absolute():
        candidate = p.resolve()
        inside = any(
            candidate == root.resolve() or root.resolve() in candidate.parents
            for root in workspace_roots
        )
    else:
        roots = [Path(r).resolve() for r in workspace_roots]
        found = [r / p for r in roots if (r / p).is_file()]
        candidate = (found[0] if found else roots[0] / p).resolve()
        inside = any(candidate == r or r in candidate.parents for r in roots)
    if not inside:
        raise ToolArgumentError("read_document: path is outside the workspace roots")
    if not candidate.is_file():
        raise ToolArgumentError(f"read_document: no such file: {candidate.name}")
    if candidate.stat().st_size > READ_MAX_BYTES:
        raise ToolArgumentError(
            f"read_document: file larger than {READ_MAX_BYTES // (1024 * 1024)} MB cap"
        )

    if ext == ".docx":
        with zipfile.ZipFile(candidate) as zf:
            xml = zf.read("word/document.xml").decode("utf-8", errors="replace")
        root_xml = ET.fromstring(xml)
        W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
        paras = [
            "".join(t.text or "" for t in p.iter(f"{W}t")) for p in root_xml.iter(f"{W}p")
        ]
        text = "\n".join(x for x in paras if x.strip())
    elif ext == ".xlsx":
        with zipfile.ZipFile(candidate) as zf:
            sheets = sorted(n for n in zf.namelist() if n.startswith("xl/worksheets/sheet"))
            out: List[str] = []
            ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
            for name in sheets:
                root_xml = ET.fromstring(zf.read(name))
                for row in root_xml.iter(f"{ns}row"):
                    cells = [
                        "".join(t.text or "" for t in c.iter(f"{ns}t")) or next(
                            (v.text or "" for v in c.iter(f"{ns}v")), ""
                        )
                        for c in row.iter(f"{ns}c")
                    ]
                    out.append(",".join(cells))
        text = "\n".join(out)
    elif ext == ".pdf":
        data = candidate.read_bytes()
        if not data.startswith(b"%PDF-"):
            raise ToolArgumentError("read_document: not a PDF file")
        text = _strip_pdf_text(data)
    elif ext == ".csv":
        text = candidate.read_text(encoding="utf-8", errors="replace")
    elif ext == ".json":
        data = json.loads(candidate.read_text(encoding="utf-8"))
        text = json.dumps(data, indent=2, ensure_ascii=False)
    else:  # .txt/.md
        text = candidate.read_text(encoding="utf-8", errors="replace")

    truncated = len(text) > max_chars
    return {
        "path": str(candidate),
        "truncated": truncated,
        "content": text[:max_chars],
    }
