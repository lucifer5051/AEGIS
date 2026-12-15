"""Model-aware context length (Prompt 28 Phase 4.1).

The model's real limit is READ from Ollama's /api/show, never assumed. The owner
sets ``num_ctx``; it is clamped to ``min(model_limit, MAX_NUM_CTX)``.
"""

from __future__ import annotations

import json
import os
import urllib.request
from typing import Any, Callable, Dict, Optional

DEFAULT_BASE_URL = "http://127.0.0.1:11434"
#: One value everywhere: the chat prompt, the draft provider and the task
#: pipeline all use it. qwen3.5:4b trains at 262144; 8192 fits the 6 GB GPU
#: alongside the 3.1 GB weights, and 16384 remains the hard owner ceiling.
DEFAULT_NUM_CTX = 8192
MAX_NUM_CTX = 16384
WARN_ABOVE = 8192
#: Share of the context window one chat prompt may spend on memory, turns and
#: the new message; the rest stays for the model's reply.
PROMPT_BUDGET_SHARE = 0.75

# arch key -> suffix used by Ollama's /api/show model_info payload
_CONTEXT_KEYS = ("context_length", "context_size")


def _model_info_limit(info: Dict[str, Any]) -> Optional[int]:
    """Pull the largest context_length out of a /api/show payload."""
    candidates = []
    for section in ("model_info", "details"):
        block = info.get(section)
        if isinstance(block, dict):
            for key, value in block.items():
                if isinstance(value, int) and isinstance(key, str) and any(
                    key.endswith(k) for k in _CONTEXT_KEYS
                ):
                    candidates.append(value)
    if candidates:
        return max(candidates)

    params = info.get("parameters")
    if isinstance(params, str):
        for line in params.splitlines():
            parts = line.split()
            if len(parts) == 2 and parts[0] == "num_ctx":
                try:
                    return int(parts[1])
                except ValueError:
                    return None
    return None


def read_model_context_limit(
    model: str,
    base_url: str = DEFAULT_BASE_URL,
    caller: Optional[Callable[[str, Dict[str, Any]], Dict[str, Any]]] = None,
    timeout: float = 3.0,
) -> Optional[int]:
    """Ask Ollama for the model's real context length. None when unknown."""
    payload = {"model": model}
    try:
        if caller is not None:
            info = caller("/api/show", payload)
        else:
            req = urllib.request.Request(
                f"{base_url.rstrip('/')}/api/show",
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                info = json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception:
        return None
    if not isinstance(info, dict):
        return None
    return _model_info_limit(info)


def configured_num_ctx() -> int:
    """Owner-configured num_ctx (env SAGE_NUM_CTX), default 8192."""
    raw = os.environ.get("SAGE_NUM_CTX", "").strip()
    if raw:
        try:
            value = int(raw)
            if value > 0:
                return value
        except ValueError:
            pass
    return DEFAULT_NUM_CTX


def resolve_num_ctx(configured: Optional[int] = None, model_limit: Optional[int] = None) -> int:
    """Clamp the configured value to min(model limit, 16384)."""
    value = configured if configured is not None else configured_num_ctx()
    try:
        value = int(value)
    except (TypeError, ValueError):
        value = DEFAULT_NUM_CTX
    if value <= 0:
        value = DEFAULT_NUM_CTX
    ceiling = MAX_NUM_CTX
    if isinstance(model_limit, int) and model_limit > 0:
        ceiling = min(ceiling, model_limit)
    return max(512, min(value, ceiling))


def prompt_token_budget(configured: Optional[int] = None, model_limit: Optional[int] = None) -> int:
    """Tokens one chat prompt may spend on memory, turns and the new message.

    Measured against the num_ctx the model actually reports, not a constant, so
    a model with a smaller real window gets a smaller prompt budget.
    """
    return int(resolve_num_ctx(configured, model_limit) * PROMPT_BUDGET_SHARE)


def context_report(model: str, base_url: str = DEFAULT_BASE_URL, caller=None) -> Dict[str, Any]:
    """What `sage doctor` prints: real limit, configured value, effective value, WARN."""
    limit = read_model_context_limit(model, base_url=base_url, caller=caller)
    configured = configured_num_ctx()
    effective = resolve_num_ctx(configured, limit)
    notes = []
    if limit is None:
        notes.append("model limit unknown (Ollama /api/show unreadable) - using configured value unclamped")
    elif configured > limit:
        notes.append(f"configured {configured} exceeds the model limit {limit}; clamped to {effective}")
    if effective > WARN_ABOVE:
        notes.append(
            f"num_ctx {effective} > {WARN_ABOVE}: expect high GPU memory use and slower tokens on a 6 GB GPU"
        )
    return {
        "model": model,
        "model_limit": limit,
        "configured": configured,
        "effective": effective,
        "warn": effective > WARN_ABOVE,
        "notes": notes,
    }
