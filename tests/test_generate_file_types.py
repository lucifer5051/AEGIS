"""Every document type the chat offers really produces an openable file."""
from __future__ import annotations

import csv
import zipfile
from pathlib import Path

import pytest

from src.tools.errors import ToolArgumentError
from src.tools.generate import generate_file

CONTENT = """# Launch plan

## Summary

Ship the onboarding redesign in two waves.

## Steps

- Finalise copy
- Enable for 10% of users
- Review metrics after a week
"""


def _opens(path: Path) -> bool:
    """A file is openable when its container parses."""
    suffix = path.suffix.lower()
    if suffix in (".docx", ".xlsx", ".pptx"):
        with zipfile.ZipFile(path) as zf:
            assert zf.testzip() is None
            assert any(n.startswith("word/") or n.startswith("xl/") or n.startswith("ppt/") for n in zf.namelist())
        return True
    if suffix == ".pdf":
        head = path.read_bytes()[:5]
        assert head == b"%PDF-"
        return True
    if suffix == ".csv":
        with path.open(newline="", encoding="utf-8") as fh:
            rows = list(csv.reader(fh))
        assert rows
        return True
    return bool(path.read_text(encoding="utf-8").strip())


@pytest.mark.parametrize(
    "filename,content",
    [
        ("launch-plan.docx", CONTENT),
        ("launch-plan.xlsx", "Item,Owner,Status\nCopy,Ana,Done\nRollout,Ben,Next\n"),
        ("launch-plan.pptx", CONTENT),
        ("launch-plan.pdf", CONTENT),
        ("launch-plan.csv", "Item,Owner\nCopy,Ana\nRollout,Ben\n"),
        ("launch-plan.md", CONTENT),
    ],
)
def test_supported_types_write_and_open(tmp_path, filename, content):
    result = generate_file(filename, content, root=tmp_path)
    path = Path(result["path"])
    assert path.exists()
    assert path.stat().st_size > 0
    assert result["verified"] is True
    assert result["type"] == path.suffix.lstrip(".")
    assert _opens(path)


def test_unsupported_type_is_refused_with_the_list(tmp_path):
    with pytest.raises(ToolArgumentError) as exc:
        generate_file("launch-plan.pages", "hello", root=tmp_path)
    message = str(exc.value)
    assert "not supported" in message
    assert "docx" in message
    assert not any(tmp_path.iterdir())


def test_empty_content_is_refused(tmp_path):
    with pytest.raises(ToolArgumentError):
        generate_file("launch-plan.md", "   ", root=tmp_path)
    assert not any(tmp_path.iterdir())


def test_existing_name_is_not_overwritten(tmp_path):
    first = generate_file("notes.md", "one", root=tmp_path)
    second = generate_file("notes.md", "two", root=tmp_path)
    assert first["path"] != second["path"]
    assert Path(first["path"]).read_text(encoding="utf-8") == "one"


def test_path_traversal_stays_inside_output_root(tmp_path):
    result = generate_file("../../escape.md", "hello", root=tmp_path)
    path = Path(result["path"]).resolve()
    assert tmp_path.resolve() in path.parents
