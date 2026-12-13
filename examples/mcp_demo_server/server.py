#!/usr/bin/env python3
"""examples/mcp_demo_server/server.py — Pure stdlib MCP stdio teaching server.

Exposes:
  - notes_add(title, text): write a note under SAGE_DEMO_NOTES_DIR (default %TEMP%/sage_demo_notes)
  - notes_list(): list saved note titles (readOnlyHint=True)
  - notes_read(title): read a saved note (readOnlyHint=True)
  - clock_now(): current ISO-8601 UTC timestamp (readOnlyHint=True)
  - calc(expression): safe numeric arithmetic (+ - * / and parentheses) via ast
"""
from __future__ import annotations

import ast
import json
import operator
import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.USub: operator.neg,
    ast.UAdd: operator.pos,
}


def _safe_eval_expr(expr: str) -> float:
    tree = ast.parse(expr.strip(), mode="eval")

    def _eval(node: ast.AST) -> float:
        if isinstance(node, ast.Expression):
            return _eval(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
            return float(node.value)
        if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
            return float(_OPS[type(node.op)](_eval(node.left), _eval(node.right)))
        if isinstance(node, ast.UnaryOp) and type(node.op) in _OPS:
            return float(_OPS[type(node.op)](_eval(node.operand)))
        raise ValueError("Only numeric literals and + - * / ( ) are allowed.")

    return _eval(tree)


def _notes_dir() -> Path:
    base = Path(os.environ.get("SAGE_DEMO_NOTES_DIR") or (Path(tempfile.gettempdir()) / "sage_demo_notes"))
    base.mkdir(parents=True, exist_ok=True)
    return base


def _safe_note_path(title: str) -> Path:
    clean = title.strip()
    if not clean or "/" in clean or "\\" in clean or ".." in clean:
        raise ValueError("Note title cannot be empty or contain path separators or '..'.")
    return _notes_dir() / f"{clean}.txt"


TOOLS: List[Dict[str, Any]] = [
    {
        "name": "notes_add",
        "description": "Add or update a text note by title.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "Note title (no slashes or '..')."},
                "text": {"type": "string", "description": "Note body text."},
            },
            "required": ["title", "text"],
        },
        "annotations": {"readOnlyHint": False},
    },
    {
        "name": "notes_list",
        "description": "List saved note titles.",
        "inputSchema": {"type": "object", "properties": {}},
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "notes_read",
        "description": "Read a saved note by title.",
        "inputSchema": {
            "type": "object",
            "properties": {"title": {"type": "string", "description": "Note title."}},
            "required": ["title"],
        },
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "clock_now",
        "description": "Return current UTC ISO-8601 time and answer what time is it.",
        "inputSchema": {"type": "object", "properties": {}},
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "calc",
        "description": "Calculate and evaluate numeric arithmetic (+ - * / parentheses).",
        "inputSchema": {
            "type": "object",
            "properties": {"expression": {"type": "string", "description": "Arithmetic expression."}},
            "required": ["expression"],
        },
        "annotations": {"readOnlyHint": True},
    },
]


def _call_tool(name: str, args: Dict[str, Any]) -> Dict[str, Any]:
    if name == "notes_add":
        p = _safe_note_path(str(args["title"]))
        p.write_text(str(args["text"]), encoding="utf-8")
        return {"content": [{"type": "text", "text": f"Saved note '{p.stem}'."}], "isError": False}
    if name == "notes_list":
        items = sorted(p.stem for p in _notes_dir().glob("*.txt"))
        return {"content": [{"type": "text", "text": json.dumps(items)}], "isError": False}
    if name == "notes_read":
        p = _safe_note_path(str(args["title"]))
        if not p.exists():
            return {"content": [{"type": "text", "text": f"Note '{p.stem}' not found."}], "isError": True}
        return {"content": [{"type": "text", "text": p.read_text(encoding="utf-8")}], "isError": False}
    if name == "clock_now":
        return {"content": [{"type": "text", "text": datetime.now(timezone.utc).isoformat()}], "isError": False}
    if name == "calc":
        val = _safe_eval_expr(str(args["expression"]))
        return {"content": [{"type": "text", "text": str(val)}], "isError": False}
    raise ValueError(f"Unknown tool: {name}")


def main() -> int:
    for line in sys.stdin:
        text = line.strip()
        if not text:
            continue
        msg = json.loads(text)
        rid = msg.get("id")
        method = msg.get("method", "")
        params = msg.get("params") or {}

        if method == "notifications/initialized":
            continue
        if method == "initialize":
            resp = {
                "jsonrpc": "2.0",
                "id": rid,
                "result": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": "sage-demo-mcp", "version": "1.0.0"},
                },
            }
        elif method == "tools/list":
            cursor = params.get("cursor")
            start = int(cursor) if cursor is not None else 0
            page_size = 3
            page = TOOLS[start : start + page_size]
            next_c = str(start + page_size) if start + page_size < len(TOOLS) else None
            res_obj: Dict[str, Any] = {"tools": page}
            if next_c is not None:
                res_obj["nextCursor"] = next_c
            resp = {"jsonrpc": "2.0", "id": rid, "result": res_obj}
        elif method == "tools/call":
            try:
                result = _call_tool(str(params.get("name", "")), dict(params.get("arguments") or {}))
                resp = {"jsonrpc": "2.0", "id": rid, "result": result}
            except Exception as exc:
                resp = {
                    "jsonrpc": "2.0",
                    "id": rid,
                    "result": {"content": [{"type": "text", "text": str(exc)}], "isError": True},
                }
        else:
            resp = {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"Unknown method {method}"}}

        sys.stdout.write(json.dumps(resp) + "\n")
        sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
