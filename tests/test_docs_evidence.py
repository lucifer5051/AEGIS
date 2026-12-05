"""Self-checking documentation test for docs/WHATSAPP_AGENT.md § Security Claims and Their Evidence."""
from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import List, Set, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent

_CODE_REF_RE = re.compile(r"`([A-Za-z0-9_./-]+\.py):([A-Za-z_][A-Za-z0-9_.]*)`")
_TEST_REF_RE = re.compile(r"`(tests/[A-Za-z0-9_./-]+\.py)::([A-Za-z_][A-Za-z0-9_]*)`")


def _ast_symbol_exists(py_path: Path, dotted_name: str) -> bool:
    """Return True if dotted_name (e.g. Func, Class.method) exists in py_path via AST only."""
    tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
    parts = dotted_name.split(".")
    scope: List[ast.stmt] = tree.body

    for idx, part in enumerate(parts):
        is_last = idx == len(parts) - 1
        matched = None
        for node in scope:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name == part:
                matched = node
                break
        if matched is None:
            return False
        if not is_last:
            if not isinstance(matched, ast.ClassDef):
                return False
            scope = matched.body
    return True


def _ast_test_exists(py_path: Path, test_name: str) -> bool:
    """Return True if test_name exists at module level or inside any test class in py_path."""
    tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == test_name:
            return True
        if isinstance(node, ast.ClassDef):
            for sub in node.body:
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)) and sub.name == test_name:
                    return True
    return False


def validate_claims_evidence_table(md_path: Path, repo_root: Path = REPO_ROOT) -> Tuple[List[str], int]:
    """Validate § Security Claims and Their Evidence in md_path.

    Returns (errors, unverified_count).
    """
    text = md_path.read_text(encoding="utf-8")
    lines = text.splitlines()

    # Locate section header
    in_section = False
    table_rows: List[str] = []
    for line in lines:
        if re.match(r"^##+\s+.*Security Claims and Their Evidence", line, re.IGNORECASE):
            in_section = True
            continue
        if in_section:
            if re.match(r"^##+\s+", line):
                break
            stripped = line.strip()
            if stripped.startswith("|"):
                table_rows.append(stripped)

    if len(table_rows) < 3:
        return [f"{md_path}: missing or empty 'Security Claims and Their Evidence' table"], 0

    errors: List[str] = []
    unverified_count = 0

    # Skip header (0) and separator (1)
    for row in table_rows[2:]:
        cells = [c.strip() for c in row.strip("|").split("|")]
        if len(cells) < 4:
            errors.append(f"Malformed table row (<4 cells): {row}")
            continue

        claim, enforced_cell, tested_cell, residual_cell = cells[0], cells[1], cells[2], cells[3]

        if "UNVERIFIED" in row:
            unverified_count += 1

        if not residual_cell:
            errors.append(f"Row '{claim}': empty Residual risk cell")

        if "verify via grep" in row.lower():
            errors.append(f"Row '{claim}': forbidden hedging 'verify via grep'")

        # Check all code references in enforced_cell
        code_refs = _CODE_REF_RE.findall(enforced_cell)
        if not code_refs:
            errors.append(f"Row '{claim}': no `path.py:Symbol` reference in Enforced in cell")
        for rel_file, sym in code_refs:
            target = (repo_root / rel_file).resolve()
            if not target.is_file():
                errors.append(f"Row '{claim}': missing source file `{rel_file}`")
            elif not _ast_symbol_exists(target, sym):
                errors.append(f"Row '{claim}': symbol `{sym}` not found in `{rel_file}`")

        # Check all test references in tested_cell
        test_refs = _TEST_REF_RE.findall(tested_cell)
        if not test_refs:
            errors.append(f"Row '{claim}': no `tests/file.py::test_name` reference in Tested by cell")
        for rel_test, tname in test_refs:
            target = (repo_root / rel_test).resolve()
            if not target.is_file():
                errors.append(f"Row '{claim}': missing test file `{rel_test}`")
            elif not _ast_test_exists(target, tname):
                errors.append(f"Row '{claim}': test `{tname}` not found in `{rel_test}`")

    return errors, unverified_count


def test_whatsapp_agent_security_claims_table():
    md_path = REPO_ROOT / "docs" / "WHATSAPP_AGENT.md"
    errors, unverified_count = validate_claims_evidence_table(md_path, REPO_ROOT)
    print(f"Security claims table check: {unverified_count} UNVERIFIED row(s)")
    assert errors == [], "Invalid security claims citations:\n" + "\n".join(errors)


def test_docs_evidence_self_test_catches_bad_citation(tmp_path):
    bad_md = tmp_path / "BAD_DOC.md"
    bad_md.write_text(
        "## 8. Security Claims and Their Evidence\n\n"
        "| Claim | Enforced in (`file:function`) | Tested by (`test file::name`) | Residual risk |\n"
        "|---|---|---|---|\n"
        "| Fake claim | `src/gateway/gateway.py:ChannelGateway.nonexistent_fn` | "
        "`tests/test_whatsapp_urgent_messages.py::test_nonexistent_test` | Some risk |\n",
        encoding="utf-8",
    )
    errors, _ = validate_claims_evidence_table(bad_md, REPO_ROOT)
    joined = "\n".join(errors)
    assert "Fake claim" in joined
    assert "nonexistent_fn" in joined
    assert "test_nonexistent_test" in joined
