"""SAGE Local Model Client -- Ollama-only, with vision support check.

Talks to the local Ollama daemon (127.0.0.1) only. There is no cloud fallback:
if Ollama is not running or the model is missing, the caller gets an error and
the desktop-control loop asks the owner instead of guessing.
"""

from __future__ import annotations

import base64
import json
import logging
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence

logger = logging.getLogger(__name__)

DEFAULT_HOST = "127.0.0.1:11434"
DEFAULT_MODEL = "qwen3.5:4b"
REQUEST_TIMEOUT = 60


class LocalModelError(RuntimeError):
    """Ollama is unreachable, the model is missing, or the call failed."""


@dataclass(frozen=True)
class ModelReply:
    text: str
    model: str
    latency_s: float
    prompt_tokens: int
    eval_tokens: int


class OllamaClient:
    """Minimal Ollama chat client (local only, images supported)."""

    def __init__(self, host: str = DEFAULT_HOST, model: str = DEFAULT_MODEL,
                 timeout: float = REQUEST_TIMEOUT) -> None:
        self.host = host.strip("/").replace("http://", "").replace("https://", "")
        if not self.host.startswith("127.0.0.1") and not self.host.startswith("localhost"):
            raise LocalModelError("refusing non-local Ollama host")
        self.model = model
        self.timeout = timeout

    # -- capability checks -------------------------------------------------

    def installed_models(self) -> List[str]:
        try:
            with urllib.request.urlopen(f"http://{self.host}/api/tags", timeout=10) as f:
                data = json.load(f)
        except (urllib.error.URLError, OSError, ValueError) as exc:
            raise LocalModelError(f"Ollama not reachable at {self.host}: {exc}") from exc
        return [m.get("name", "") for m in data.get("models", [])]

    def model_capabilities(self, model: Optional[str] = None) -> Dict[str, Any]:
        """Return the model's declared capabilities (vision, tools, ...)."""
        name = model or self.model
        payload = json.dumps({"model": name}).encode()
        req = urllib.request.Request(
            f"http://{self.host}/api/show", data=payload,
            headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=30) as f:
                data = json.load(f)
        except (urllib.error.URLError, OSError, ValueError) as exc:
            raise LocalModelError(f"could not query model {name}: {exc}") from exc
        caps = data.get("capabilities") or []
        return {"model": name, "capabilities": caps,
                "vision": "vision" in caps, "tools": "tools" in caps}

    def require_vision(self, model: Optional[str] = None) -> Dict[str, Any]:
        caps = self.model_capabilities(model)
        if not caps["vision"]:
            raise LocalModelError(
                f"model {caps['model']} does not accept images; "
                "desktop control needs a vision-capable local model")
        return caps

    # -- generation ---------------------------------------------------------

    def generate(self, system: str, prompt: str,
                 image_jpeg: Optional[bytes] = None,
                 images: Optional[Sequence[bytes]] = None,
                 expect_json: bool = True) -> ModelReply:
        import time as _time

        imgs: List[str] = []
        for raw in ([image_jpeg] if image_jpeg is not None else []) + list(images or []):
            imgs.append(base64.b64encode(raw).decode())
        payload: Dict[str, Any] = {
            "model": self.model,
            "stream": False,
            "system": system,
            "prompt": prompt,
            "think": False,
        }
        if imgs:
            payload["images"] = imgs
        if expect_json:
            payload["format"] = "json"
        req = urllib.request.Request(
            f"http://{self.host}/api/generate", data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"}, method="POST")
        started = _time.time()
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(req, timeout=self.timeout) as f:
                data = json.load(f)
        except (urllib.error.URLError, OSError, ValueError) as exc:
            raise LocalModelError(f"Ollama generate failed: {exc}") from exc
        return ModelReply(
            text=str(data.get("response", "")).strip(),
            model=self.model,
            latency_s=round(_time.time() - started, 2),
            prompt_tokens=int(data.get("prompt_eval_count", 0) or 0),
            eval_tokens=int(data.get("eval_count", 0) or 0),
        )
