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

# Loopback Ollama must never go through a system/env proxy.
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_IMAGE_MAGIC = (b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n", b"GIF8", b"RIFF")


def _valid_image_bytes(raw: Optional[bytes]) -> bool:
    return bool(raw) and any(raw.startswith(magic) for magic in _IMAGE_MAGIC)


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
        self._vision_cache: Dict[str, bool] = {}
        self._num_ctx_cache: Dict[str, int] = {}
        self._context_limit_cache: Dict[str, Optional[int]] = {}

    def _num_ctx(self, model: str) -> int:
        """Real context length from /api/show, clamped; cached per model."""
        if model in self._num_ctx_cache:
            return self._num_ctx_cache[model]
        from src.agent.context_window import read_model_context_limit, resolve_num_ctx

        if model in self._context_limit_cache:
            limit = self._context_limit_cache[model]
        else:
            limit = read_model_context_limit(model, base_url=f"http://{self.host}")
            self._context_limit_cache[model] = limit
        value = resolve_num_ctx(model_limit=limit)
        self._num_ctx_cache[model] = value
        return value

    # -- capability checks -------------------------------------------------

    def installed_models(self) -> List[str]:
        try:
            with _OPENER.open(f"http://{self.host}/api/tags", timeout=10) as f:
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
            with _OPENER.open(req, timeout=30) as f:
                data = json.load(f)
        except (urllib.error.URLError, OSError, ValueError) as exc:
            raise LocalModelError(f"could not query model {name}: {exc}") from exc
        caps = data.get("capabilities") or []
        vision = "vision" in caps
        self._vision_cache[name] = vision
        from src.agent.context_window import read_model_context_limit

        self._context_limit_cache[name] = read_model_context_limit(
            name, caller=lambda _path, _payload: data
        )
        return {"model": name, "capabilities": caps,
                "vision": vision, "tools": "tools" in caps}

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

        raw_images = [raw for raw in
                      ([image_jpeg] if image_jpeg is not None else []) + list(images or [])]
        valid_images = [raw for raw in raw_images if _valid_image_bytes(raw)]
        if len(valid_images) != len(raw_images):
            logger.warning(
                "skipping %d empty or corrupt image(s) before Ollama generate",
                len(raw_images) - len(valid_images))
        if valid_images:
            vision = self._vision_cache.get(self.model)
            if vision is None:
                try:
                    vision = bool(self.model_capabilities(self.model)["vision"])
                except LocalModelError as exc:
                    logger.warning("could not check vision capability, skipping images: %s", exc)
                    vision = False
            if not vision:
                logger.warning("model %s has no vision capability; skipping %d image(s)",
                               self.model, len(valid_images))
                valid_images = []
        imgs: List[str] = [base64.b64encode(raw).decode() for raw in valid_images]
        payload: Dict[str, Any] = {
            "model": self.model,
            "stream": False,
            "system": system,
            "prompt": prompt,
            "think": False,
            "options": {"num_ctx": self._num_ctx(self.model)},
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
            with _OPENER.open(req, timeout=self.timeout) as f:
                data = json.load(f)
        except urllib.error.HTTPError as exc:
            body = ""
            try:
                body = exc.read().decode("utf-8", "replace")[:500]
            except Exception:
                pass
            logger.warning("Ollama generate rejected request fields=%s: HTTP %s body=%s",
                           sorted(k for k in payload if k != "prompt"), exc.code, body)
            raise LocalModelError(
                f"Ollama generate failed: HTTP {exc.code}: {body or exc.reason}") from exc
        except (urllib.error.URLError, OSError, ValueError) as exc:
            raise LocalModelError(f"Ollama generate failed: {exc}") from exc
        return ModelReply(
            text=str(data.get("response", "")).strip(),
            model=self.model,
            latency_s=round(_time.time() - started, 2),
            prompt_tokens=int(data.get("prompt_eval_count", 0) or 0),
            eval_tokens=int(data.get("eval_count", 0) or 0),
        )
