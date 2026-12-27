"""SAGE Model Gateway -- Ollama Local REST API Adapter.

Canonical Reference:
    docs/specifications/AEGIS_TECHNICAL_FOUNDATION_SPECIFICATION.md § 13
"""

from __future__ import annotations

import json
import logging
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Dict, Iterator, List, Optional

from src.models.adapters.base import BaseModelProvider
from src.models.domain import (
    ModelCapabilities,
    ModelDescriptor,
    ModelRequest,
    ModelResponse,
    ModelStreamChunk,
    ModelUsage,
    ProviderHealth,
    ProviderHealthStatus,
    ProviderType,
    TaskCategory,
)
from src.models.errors import (
    ModelGatewayError,
    ModelProviderUnavailableError,
    ModelTimeoutError,
)


logger = logging.getLogger(__name__)

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_THINKING_MODEL_PREFIXES = ("qwen3", "qwen3.5")
_THINK_TAG_RE = re.compile(r"<think\b[^>]*>.*?(?:</think\s*>|\Z)", re.IGNORECASE | re.DOTALL)


def _strip_thinking_tags(text: str) -> str:
    return _THINK_TAG_RE.sub("", text or "").strip()


def open_loopback_aware(req: urllib.request.Request, timeout: float):
    """Open a urllib Request, bypassing proxy env/system settings for loopback hosts."""
    hostname = (urllib.parse.urlparse(req.full_url).hostname or "").lower()
    if hostname in _LOOPBACK_HOSTS:
        return _NO_PROXY_OPENER.open(req, timeout=timeout)
    return urllib.request.urlopen(req, timeout=timeout)


class OllamaProviderAdapter(BaseModelProvider):
    """Adapter communicating with local Ollama daemon via REST endpoints."""

    DEFAULT_BASE_URL = "http://127.0.0.1:11434"

    def __init__(
        self,
        base_url: str = DEFAULT_BASE_URL,
        provider_id: str = "ollama",
        default_model: str = "llama3:8b",
        http_client: Optional[Callable[[str, Optional[Dict[str, Any]], float], Dict[str, Any]]] = None,
        timeout_seconds: float = 30.0,
    ) -> None:
        super().__init__(
            provider_id=provider_id,
            provider_type=ProviderType.LOCAL,
            base_url=base_url.rstrip("/"),
            timeout_seconds=timeout_seconds,
        )
        self.default_model = default_model
        self._http_client = http_client
        self._thinking_support_cache: Dict[str, bool] = {}
        self._num_ctx_cache: Dict[str, int] = {}

    def _num_ctx(self, model: str) -> int:
        """Real context length from /api/show, clamped; cached per model (Phase 4.1)."""
        if model in self._num_ctx_cache:
            return self._num_ctx_cache[model]
        try:
            from src.agent.context_window import read_model_context_limit, resolve_num_ctx

            limit = read_model_context_limit(
                model, base_url=self.base_url, caller=lambda ep, payload: self._request(ep, payload, 3.0)
            )
            value = resolve_num_ctx(model_limit=limit)
        except Exception:
            from src.agent.context_window import resolve_num_ctx

            value = resolve_num_ctx()
        self._num_ctx_cache[model] = value
        return value

    def _supports_thinking(self, model: str) -> bool:
        """Detect via /api/show capabilities (cached per model), falling back to prefix list."""
        if model in self._thinking_support_cache:
            return self._thinking_support_cache[model]

        supported: Optional[bool] = None
        try:
            info = self._request("/api/show", {"model": model}, timeout=3.0)
            caps = info.get("capabilities")
            if isinstance(caps, list):
                supported = any(str(c).lower() == "thinking" for c in caps)
        except Exception:
            supported = None

        if supported is None:
            m_lower = model.lower()
            supported = any(m_lower.startswith(p) for p in _THINKING_MODEL_PREFIXES)

        self._thinking_support_cache[model] = supported
        return supported

    def _request(
        self,
        endpoint: str,
        payload: Optional[Dict[str, Any]] = None,
        timeout: Optional[float] = None,
    ) -> Dict[str, Any]:
        req_timeout = timeout if timeout is not None else self.timeout_seconds
        if self._http_client:
            return self._http_client(endpoint, payload, req_timeout)

        url = f"{self.base_url}{endpoint}"
        data = json.dumps(payload).encode("utf-8") if payload else None
        req = urllib.request.Request(
            url,
            data=data,
            headers={"Content-Type": "application/json"} if data else {},
            method="POST" if data else "GET",
        )
        try:
            with open_loopback_aware(req, timeout=req_timeout) as resp:
                body = resp.read().decode("utf-8")
                return json.loads(body)
        except urllib.error.URLError as exc:
            raise ModelProviderUnavailableError(
                f"Ollama daemon unreachable at {self.base_url}: {exc}",
                provider_id=self.provider_id,
            ) from exc
        except TimeoutError as exc:
            raise ModelTimeoutError(
                f"Ollama request timed out after {req_timeout}s",
                provider_id=self.provider_id,
            ) from exc

    def list_models(self) -> List[ModelDescriptor]:
        try:
            data = self._request("/api/tags")
            models = []
            for item in data.get("models", []):
                name = item.get("name", "unknown")
                models.append(
                    ModelDescriptor(
                        model_id=name,
                        provider_id=self.provider_id,
                        display_name=f"Ollama: {name}",
                        provider_type=ProviderType.LOCAL,
                        capabilities=ModelCapabilities(
                            text_generation=True,
                            streaming=True,
                            tool_calling="tools" in item.get("details", {}).get("families", []),
                            structured_output=True,
                            vision="clip" in item.get("details", {}).get("families", []),
                            reasoning="deepseek" in name.lower() or "qwq" in name.lower(),
                            context_window=item.get("details", {}).get("context_window", 8192),
                        ),
                        is_available=True,
                    )
                )
            if not models:
                models.append(self._default_descriptor())
            return models
        except Exception:
            return [self._default_descriptor()]

    def _default_descriptor(self) -> ModelDescriptor:
        return ModelDescriptor(
            model_id=self.default_model,
            provider_id=self.provider_id,
            display_name=f"Ollama: {self.default_model}",
            provider_type=ProviderType.LOCAL,
            capabilities=ModelCapabilities(
                text_generation=True,
                streaming=True,
                tool_calling=True,
                structured_output=True,
                context_window=8192,
            ),
            is_available=True,
        )

    def generate(self, request: ModelRequest) -> ModelResponse:
        model = request.model_id or self.default_model
        meta = request.metadata or {}
        timeout = meta.get("timeout_seconds")
        reasoning_override = bool(meta.get("reasoning") is True)
        is_planning = (
            request.task_category == TaskCategory.REASONING
            or request.response_format is not None
        )

        messages = []
        if request.system_prompt:
            messages.append({"role": "system", "content": request.system_prompt})
        messages.append({"role": "user", "content": request.prompt})

        requested_predict = request.max_tokens or 0
        if reasoning_override:
            default_predict = max(requested_predict, 2048)
            timeout = max(float(timeout) if timeout is not None else 0.0, 180.0)
        elif is_planning:
            # Planning stays capped at 512, but a smaller explicit request wins.
            default_predict = min(requested_predict, 512) if requested_predict else 512
            timeout = min(float(timeout), 60.0) if timeout is not None else 60.0
        else:
            default_predict = max(requested_predict, 1024)

        options: Dict[str, Any] = {
            "temperature": request.temperature,
            "top_p": request.top_p,
            "num_predict": default_predict,
            "num_ctx": self._num_ctx(model),
            "stop": request.stop_sequences,
        }
        if isinstance(meta.get("options"), dict):
            options.update(meta["options"])

        chat_payload: Dict[str, Any] = {
            "model": model,
            "messages": messages,
            "stream": False,
            "keep_alive": meta.get("keep_alive", "60m"),
            "options": options,
        }

        if "think" in meta:
            chat_payload["think"] = meta["think"]
        elif reasoning_override:
            chat_payload["think"] = True
        elif self._supports_thinking(model):
            chat_payload["think"] = False

        if request.response_format:
            if "schema" in request.response_format:
                chat_payload["format"] = request.response_format["schema"]
            elif request.response_format.get("type") == "json_object":
                chat_payload["format"] = "json"

        start = time.perf_counter()
        data = self._request("/api/chat", chat_payload, timeout=timeout)
        msg = data.get("message", {}) if isinstance(data.get("message"), dict) else {}
        raw_content = msg.get("content", "")
        content = _strip_thinking_tags(raw_content)
        thinking_text = msg.get("thinking") or data.get("thinking") or ""
        done_reason = str(data.get("done_reason") or "").lower()
        finish_reason = (
            "length" if done_reason == "length" or not data.get("done") else "stop"
        )

        if not content and thinking_text:
            logger.warning(
                "EMPTY_AFTER_THINKING for model '%s'; retrying once with think=False.",
                model,
            )
            retry_payload = dict(chat_payload)
            retry_payload["think"] = False
            data = self._request("/api/chat", retry_payload, timeout=timeout)
            msg = data.get("message", {}) if isinstance(data.get("message"), dict) else {}
            content = _strip_thinking_tags(msg.get("content", ""))
            if not content:
                finish_reason = "EMPTY_AFTER_THINKING"

        elapsed_ms = (time.perf_counter() - start) * 1000.0
        prompt_tokens = data.get("prompt_eval_count", 0)
        eval_tokens = data.get("eval_count", 0)

        return ModelResponse(
            content=content,
            model_id=model,
            provider_id=self.provider_id,
            request_id=request.request_id,
            finish_reason=finish_reason,
            usage=ModelUsage(
                prompt_tokens=prompt_tokens,
                completion_tokens=eval_tokens,
                total_tokens=prompt_tokens + eval_tokens,
            ),
            execution_duration_ms=elapsed_ms,
        )

    def generate_stream(self, request: ModelRequest) -> Iterator[ModelStreamChunk]:
        # For simplicity and offline reproducibility, stream yields word-based chunks from generate
        resp = self.generate(request)
        words = resp.content.split(" ")
        for i, word in enumerate(words):
            chunk_text = word if i == 0 else " " + word
            is_final = (i == len(words) - 1)
            yield ModelStreamChunk(
                content_delta=chunk_text,
                chunk_index=i,
                is_final=is_final,
                finish_reason=resp.finish_reason if is_final else None,
                usage=resp.usage if is_final else None,
            )

    def check_health(self) -> ProviderHealth:
        start = time.perf_counter()
        try:
            self._request("/api/version")
            elapsed_ms = (time.perf_counter() - start) * 1000.0
            return ProviderHealth(
                provider_id=self.provider_id,
                status=ProviderHealthStatus.HEALTHY,
                latency_ms=elapsed_ms,
            )
        except Exception as exc:
            elapsed_ms = (time.perf_counter() - start) * 1000.0
            return ProviderHealth(
                provider_id=self.provider_id,
                status=ProviderHealthStatus.UNAVAILABLE,
                latency_ms=elapsed_ms,
                error_message=str(exc),
            )
