"""Searchable workspace/code index (Prompt 28 Phase 4.2).

SQLite FTS5 when the build has it, otherwise a plain inverted-index table - both
live in one local file. The index is read-only input to the model: it lists paths,
languages, symbols and short line-ranged chunks, never whole files.

Secret files are never indexed (the same deny list the read tools use), and search
results are capped so a 4B model never receives the whole repo.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence

DEFAULT_INDEX_DIRNAME = "workspace_index"
CHUNK_LINES = 40
MAX_CHUNK_CHARS = 1200
MAX_FILE_BYTES = 512_000
DEFAULT_RESULTS = 5
MAX_RESULTS = 5
SEARCH_CHAR_BUDGET = 3000
REPO_MAP_CHAR_BUDGET = 3000

SKIP_DIRS = {
    ".git",
    ".hg",
    ".svn",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".venv",
    "venv",
    "env",
    "node_modules",
    "dist",
    "build",
    ".idea",
    ".vscode",
    "data",
    "logs",
}

SKIP_SUFFIXES = {
    ".pyc",
    ".pyo",
    ".exe",
    ".dll",
    ".so",
    ".dylib",
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".ico",
    ".pdf",
    ".zip",
    ".gz",
    ".7z",
    ".sqlite",
    ".sqlite3",
    ".db",
    ".pem",
    ".key",
    ".der",
    ".p12",
    ".pfx",
}

SKIP_NAMES = {
    ".env",
    ".env.local",
    ".env.production",
    "id_rsa",
    "id_ed25519",
    "credentials",
    "credentials.json",
    "secrets.json",
}

LANG_BY_SUFFIX = {
    ".py": "python",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".java": "java",
    ".kt": "kotlin",
    ".go": "go",
    ".rs": "rust",
    ".c": "c",
    ".h": "c",
    ".cc": "cpp",
    ".cpp": "cpp",
    ".hpp": "cpp",
    ".cs": "csharp",
    ".rb": "ruby",
    ".php": "php",
    ".sh": "shell",
    ".bash": "shell",
    ".ps1": "powershell",
    ".sql": "sql",
    ".html": "html",
    ".css": "css",
    ".json": "json",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".toml": "toml",
    ".md": "markdown",
    ".txt": "text",
}

_SYMBOL_PATTERNS = (
    re.compile(r"^(?:async\s+)?def\s+(\w+)"),
    re.compile(r"^class\s+(\w+)"),
    re.compile(r"^(?:export\s+)?(?:async\s+)?function\s+(\w+)"),
    re.compile(r"^(?:export\s+)?(?:const|let|var)\s+(\w+)\s*=\s*(?:async\s*)?\("),
    re.compile(r"^(?:public|private|protected)?\s*(?:static\s+)?(?:class|interface|enum)\s+(\w+)"),
    re.compile(r"^\s*(?:public|private|protected)?\s*(?:static\s+)?(?:void|int|string|bool)\s+(\w+)\s*\("),
)


def default_index_path() -> Path:
    base = os.environ.get("SAGE_HOME")
    root = Path(base) / "data" if base else Path.home() / ".sage"
    return root / DEFAULT_INDEX_DIRNAME / "index.sqlite3"


@dataclass(frozen=True)
class Chunk:
    path: str
    lang: str
    start_line: int
    end_line: int
    symbols: str
    text: str


def _is_secret(name: str) -> bool:
    lowered = name.lower()
    if lowered in SKIP_NAMES:
        return True
    return lowered.startswith(".env.") or lowered.endswith(".pem") or lowered.endswith(".key")


def iter_source_files(roots: Sequence[Path]) -> Iterable[Path]:
    for root in roots:
        root = Path(root).expanduser()
        if not root.exists():
            continue
        if root.is_file():
            yield root
            continue
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith("."))
            for name in sorted(filenames):
                if name in SKIP_NAMES or _is_secret(name):
                    continue
                path = Path(dirpath) / name
                if path.suffix.lower() in SKIP_SUFFIXES:
                    continue
                yield path


def _symbols_for_line(line: str) -> Optional[str]:
    stripped = line.strip()
    for pattern in _SYMBOL_PATTERNS:
        match = pattern.match(stripped)
        if match:
            return match.group(1)
    return None


def chunk_file(path: Path, rel_root: Optional[Path] = None) -> List[Chunk]:
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            return []
        raw = path.read_text(encoding="utf-8", errors="replace")
    except (OSError, ValueError):
        return []
    if "\x00" in raw:
        return []
    lang = LANG_BY_SUFFIX.get(path.suffix.lower(), "text")
    try:
        rel = str(path.relative_to(rel_root)) if rel_root else path.name
    except ValueError:
        rel = str(path)
    lines = raw.splitlines()
    chunks: List[Chunk] = []
    for start in range(0, len(lines), CHUNK_LINES):
        block = lines[start : start + CHUNK_LINES]
        if not any(line.strip() for line in block):
            continue
        text = "\n".join(block)
        if len(text) > MAX_CHUNK_CHARS:
            text = text[:MAX_CHUNK_CHARS]
        symbols = []
        for line in block:
            sym = _symbols_for_line(line)
            if sym:
                symbols.append(sym)
        chunks.append(
            Chunk(
                path=rel,
                lang=lang,
                start_line=start + 1,
                end_line=start + len(block),
                symbols=" ".join(symbols),
                text=text,
            )
        )
    return chunks


class WorkspaceIndex:
    """Build, persist and query the local index."""

    def __init__(self, db_path: Optional[Path] = None) -> None:
        self.db_path = Path(db_path) if db_path else default_index_path()
        self._fts = True

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path))
        conn.execute(
            "CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)"
        )
        try:
            conn.execute(
                "CREATE VIRTUAL TABLE IF NOT EXISTS chunks USING fts5("
                "path, lang, symbols, text, start_line, end_line)"
            )
            self._fts = True
        except sqlite3.OperationalError:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS chunks (path TEXT, lang TEXT, symbols TEXT, "
                "text TEXT, start_line INTEGER, end_line INTEGER)"
            )
            self._fts = False
        return conn

    def build(self, roots: Sequence[Path], exclude: Sequence[Path] = ()) -> Dict[str, Any]:
        roots = [Path(r) for r in roots]
        excluded = {str(Path(e).resolve()) for e in exclude}
        try:
            db_resolved = str(self.db_path.resolve())
        except OSError:
            db_resolved = str(self.db_path)
        conn = self._connect()
        try:
            conn.execute("DELETE FROM chunks")
            files = 0
            chunks = 0
            for path in iter_source_files(roots):
                try:
                    resolved = str(path.resolve())
                except OSError:
                    continue
                if resolved in excluded or resolved == db_resolved:
                    continue
                rel_root = next((r for r in roots if r.is_dir() and _is_under(path, r)), None)
                file_chunks = chunk_file(path, rel_root)
                if not file_chunks:
                    continue
                files += 1
                conn.executemany(
                    "INSERT INTO chunks (path, lang, symbols, text, start_line, end_line) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    [
                        (c.path, c.lang, c.symbols, c.text, c.start_line, c.end_line)
                        for c in file_chunks
                    ],
                )
                chunks += len(file_chunks)
            conn.execute(
                "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
                ("last_build", json.dumps({"roots": [str(r) for r in roots], "files": files, "chunks": chunks})),
            )
            conn.commit()
        finally:
            conn.close()
        return {"files": files, "chunks": chunks, "fts": self._fts, "db": str(self.db_path)}

    def search(self, query: str, k: int = DEFAULT_RESULTS, char_budget: int = SEARCH_CHAR_BUDGET) -> List[Dict[str, Any]]:
        query = (query or "").strip()
        if not query:
            return []
        k = max(1, min(int(k or DEFAULT_RESULTS), MAX_RESULTS))
        if not self.db_path.exists():
            return []
        conn = self._connect()
        try:
            rows = self._query(conn, query, k)
        finally:
            conn.close()
        results = []
        used = 0
        for row in rows:
            path, lang, symbols, text, start_line, end_line = row
            snippet = text.strip()[:600]
            block = f"{path}:{start_line}-{end_line} [{lang}] {symbols}\n{snippet}"
            if used + len(block) > char_budget:
                break
            used += len(block)
            results.append(
                {
                    "path": path,
                    "lang": lang,
                    "symbols": symbols,
                    "start_line": start_line,
                    "end_line": end_line,
                    "snippet": snippet,
                }
            )
        return results

    def _query(self, conn: sqlite3.Connection, query: str, k: int) -> List[Any]:
        if self._fts:
            terms = re.findall(r"\w+", query)[:8]
            if terms:
                match = " OR ".join(f'"{t}"' for t in terms)
                try:
                    return conn.execute(
                        "SELECT path, lang, symbols, text, start_line, end_line FROM chunks "
                        "WHERE chunks MATCH ? ORDER BY rank LIMIT ?",
                        (match, k),
                    ).fetchall()
                except sqlite3.OperationalError:
                    pass
        like = f"%{query}%"
        return conn.execute(
            "SELECT path, lang, symbols, text, start_line, end_line FROM chunks "
            "WHERE text LIKE ? OR symbols LIKE ? OR path LIKE ? LIMIT ?",
            (like, like, like, k),
        ).fetchall()

    def repo_map(self, char_budget: int = REPO_MAP_CHAR_BUDGET) -> str:
        if not self.db_path.exists():
            return "(workspace is not indexed yet - run: sage index <folder>)"
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT path, lang, symbols FROM chunks ORDER BY path, start_line"
            ).fetchall()
        finally:
            conn.close()
        by_file: Dict[str, Dict[str, Any]] = {}
        for path, lang, symbols in rows:
            entry = by_file.setdefault(path, {"lang": lang, "symbols": []})
            for sym in (symbols or "").split():
                if sym not in entry["symbols"]:
                    entry["symbols"].append(sym)
        out: List[str] = []
        used = 0
        for path, entry in by_file.items():
            syms = entry["symbols"][:12]
            line = f"{path} [{entry['lang']}]" + (f": {', '.join(syms)}" if syms else "")
            if used + len(line) + 1 > char_budget:
                out.append("... (capped)")
                break
            used += len(line) + 1
            out.append(line)
        return "\n".join(out) if out else "(index is empty)"


def _is_under(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False
