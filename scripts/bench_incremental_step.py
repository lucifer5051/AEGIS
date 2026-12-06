#!/usr/bin/env python3
"""Benchmark single-step incremental format on real qwen3.5:4b (think=false)."""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any, Dict, List

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from src.models.adapters.ollama import OllamaProviderAdapter
from src.models.domain import ModelRequest

MINIMAL_STEP_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "anyOf": [
        {
            "type": "object",
            "properties": {
                "tool": {"type": "string"},
                "arguments": {"type": "object"},
            },
            "required": ["tool", "arguments"],
            "additionalProperties": False,
        },
        {
            "type": "object",
            "properties": {
                "final": {"type": "string"},
            },
            "required": ["final"],
            "additionalProperties": False,
        },
    ],
}

SYSTEM_PROMPT = (
    "You are SAGE's step-by-step planner. Decide ONLY the single next action.\n"
    "Available tools:\n"
    "- file_read(path): Read a file\n"
    "- file_write(path, content): Write or overwrite a file\n"
    "- file_list(path): List files in a directory\n"
    "- file_delete(path): Move a file to trash\n"
    "- file_restore(trash_id): Restore a trashed file\n\n"
    "Reply with EITHER:\n"
    '  {"tool": "<tool_name>", "arguments": {...}}\n'
    "OR, when the goal is complete:\n"
    '  {"final": "<concise answer>"}\n'
    "Output ONLY raw JSON."
)

PROMPTS: List[str] = [
    "Goal: List all files in C:\\sandbox\\demo",
    "Goal: Read C:\\sandbox\\notes.txt",
    "Goal: Create C:\\sandbox\\hello.txt containing 'Hello SAGE'",
    "Goal: Delete C:\\sandbox\\old.txt",
    "Goal: Restore trashed item tr-123",
    "Goal: Read C:\\sandbox\\a.txt and summarize it.\nHistory:\n1. file_read -> 'Alpha beta gamma'",
    "Goal: Check what is in C:\\sandbox and then read readme.md.\nHistory:\n1. file_list -> '[\"readme.md\", \"todo.txt\"]'",
    "Goal: Append 'done' to C:\\sandbox\\log.txt.\nHistory:\n1. file_read -> 'start\\n'",
    "Goal: Write 'ok' to C:\\sandbox\\status.txt.\nHistory:\n1. file_write -> 'Wrote 2 bytes'",
    "Goal: Tell me what files exist in C:\\sandbox\\empty.\nHistory:\n1. file_list -> '[]'",
]


def is_schema_valid(obj: Any) -> bool:
    if not isinstance(obj, dict):
        return False
    if set(obj.keys()) == {"tool", "arguments"}:
        return isinstance(obj["tool"], str) and bool(obj["tool"]) and isinstance(obj["arguments"], dict)
    if set(obj.keys()) == {"final"}:
        return isinstance(obj["final"], str) and bool(obj["final"].strip())
    return False


def run_mode(adapter: OllamaProviderAdapter, use_schema: bool) -> Dict[str, Any]:
    json_valid = 0
    schema_valid = 0
    latencies: List[float] = []
    details: List[Dict[str, Any]] = []

    for idx, prompt in enumerate(PROMPTS, 1):
        meta: Dict[str, Any] = {"use_chat": True, "think": False}
        resp_fmt: Dict[str, Any] = (
            {"type": "json_object", "schema": MINIMAL_STEP_SCHEMA}
            if use_schema
            else {"type": "json_object"}
        )
        req = ModelRequest(
            prompt=prompt,
            system_prompt=SYSTEM_PROMPT,
            temperature=0.0,
            max_tokens=256,
            response_format=resp_fmt,
            metadata=meta,
        )
        t0 = time.perf_counter()
        resp = adapter.generate(req)
        dt = time.perf_counter() - t0
        latencies.append(dt)
        raw = resp.content.strip()
        j_ok = False
        s_ok = False
        try:
            obj = json.loads(raw)
            j_ok = True
            s_ok = is_schema_valid(obj)
        except Exception:
            pass
        if j_ok:
            json_valid += 1
        if s_ok:
            schema_valid += 1
        details.append({"idx": idx, "dt": round(dt, 2), "json": j_ok, "schema": s_ok, "raw": raw[:120]})
        print(f"  [{ 'schema' if use_schema else 'plain' }] {idx}/10 dt={dt:.2f}s json={j_ok} schema={s_ok}", file=sys.stderr, flush=True)

    return {
        "mode": "minimal_schema" if use_schema else "plain_json",
        "total": len(PROMPTS),
        "json_valid": json_valid,
        "schema_valid": schema_valid,
        "mean_latency_s": round(sum(latencies) / len(latencies), 2),
        "details": details,
    }


def main() -> None:
    adapter = OllamaProviderAdapter(
        base_url="http://127.0.0.1:11434",
        provider_id="ollama",
        default_model="qwen3.5:4b",
        timeout_seconds=120.0,
    )
    # Warm up model load so cold-start doesn't skew latency
    adapter.generate(
        ModelRequest(
            prompt="Reply {}",
            temperature=0.0,
            max_tokens=16,
            response_format={"type": "json_object"},
            metadata={"use_chat": True, "think": False},
        )
    )
    res_plain = run_mode(adapter, use_schema=False)
    res_schema = run_mode(adapter, use_schema=True)
    print(json.dumps({"plain_json": res_plain, "minimal_schema": res_schema}, indent=2))


if __name__ == "__main__":
    main()
