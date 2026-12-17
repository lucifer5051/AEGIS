"""Collect static size/complexity metrics for the SAGE/AEGIS repository.

Outputs:
  AEGIS_RESEARCH_PACKAGE/datasets/module_metrics.csv  (per src subpackage)
  AEGIS_RESEARCH_PACKAGE/datasets/file_inventory.csv  (per first-party file)
  AEGIS_RESEARCH_PACKAGE/results/summary_metrics.json
"""
import ast
import csv
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT_DATA = ROOT / "AEGIS_RESEARCH_PACKAGE" / "datasets"
OUT_RES = ROOT / "AEGIS_RESEARCH_PACKAGE" / "results"
SKIP_DIRS = {"node_modules", ".git", "__pycache__", "dist", "build", ".venv", "venv", "AEGIS_RESEARCH_PACKAGE"}


def count_py(path):
    try:
        src = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    lines = src.count("\n") + 1
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return {"lines": lines, "classes": 0, "functions": 0}
    classes = sum(isinstance(n, ast.ClassDef) for n in ast.walk(tree))
    funcs = sum(isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) for n in ast.walk(tree))
    return {"lines": lines, "classes": classes, "functions": funcs}


def main():
    OUT_DATA.mkdir(parents=True, exist_ok=True)
    OUT_RES.mkdir(parents=True, exist_ok=True)
    packages = {}
    files = []
    for p in sorted(ROOT.rglob("*.py")):
        rel = p.relative_to(ROOT)
        if any(part in SKIP_DIRS for part in rel.parts):
            continue
        m = count_py(p)
        if m is None:
            continue
        top = rel.parts[0] if len(rel.parts) > 1 else "(root)"
        if rel.parts[0] == "src" and len(rel.parts) > 2:
            top = "src/" + rel.parts[1]
        files.append({"path": rel.as_posix(), "top": top, **m})
        agg = packages.setdefault(top, {"package": top, "files": 0, "lines": 0, "classes": 0, "functions": 0})
        agg["files"] += 1
        agg["lines"] += m["lines"]
        agg["classes"] += m["classes"]
        agg["functions"] += m["functions"]

    with (OUT_DATA / "file_inventory.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["path", "top", "lines", "classes", "functions"])
        w.writeheader()
        w.writerows(files)
    rows = sorted(packages.values(), key=lambda r: -r["lines"])
    with (OUT_DATA / "module_metrics.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["package", "files", "lines", "classes", "functions"])
        w.writeheader()
        w.writerows(rows)

    md = [p for p in ROOT.rglob("*.md")
          if "node_modules" not in p.parts and "AEGIS_RESEARCH_PACKAGE" not in p.parts
          and ".pytest_cache" not in p.parts and "__pycache__" not in p.parts]
    tests = list((ROOT / "tests").glob("test_*.py"))
    summary = {
        "python_files": len(files),
        "python_lines": sum(r["lines"] for r in files),
        "classes": sum(r["classes"] for r in files),
        "functions": sum(r["functions"] for r in files),
        "packages": len(rows),
        "first_party_markdown_files": len(md),
        "test_files": len(tests),
    }
    (OUT_RES / "summary_metrics.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(json.dumps(summary, indent=2))
    for r in rows[:12]:
        print(r)


if __name__ == "__main__":
    main()
