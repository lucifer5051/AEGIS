"""Tests for Prompt 19 Part A: /api/chat + think=false default for all Ollama callers."""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from src.models.adapters.ollama import OllamaProviderAdapter
from src.models.domain import ModelRequest, TaskCategory
from src.models.gateway import ModelGateway
from src.models.provider_adapter import GatewayReasoningProvider
from src.models.registry import ModelRegistry
from src.models.router import ModelRouter
from src.reasoning.models import ReasoningRequest


def _start_stub(handler_cls):
    srv = HTTPServer(("127.0.0.1", 0), handler_cls)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, f"http://127.0.0.1:{srv.server_port}"


def test_default_chat_and_planning_defaults():
    recorded = []

    class StubHandler(BaseHTTPRequestHandler):
        def do_POST(self):
            ln = int(self.headers.get("Content-Length", 0))
            payload = json.loads(self.rfile.read(ln).decode("utf-8")) if ln else {}
            recorded.append((self.path, payload))
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            if self.path == "/api/show":
                caps = ["completion", "thinking"] if "qwen3" in payload.get("model", "") else ["completion"]
                self.wfile.write(json.dumps({"capabilities": caps}).encode())
            else:
                self.wfile.write(json.dumps({"message": {"role": "assistant", "content": "<think>x</think>OK"}, "done": True}).encode())

        def log_message(self, *args):
            pass

    srv, url = _start_stub(StubHandler)
    try:
        adapter = OllamaProviderAdapter(base_url=url, default_model="qwen3.5:4b")
        # 1. Chat default
        r_chat = adapter.generate(ModelRequest(prompt="Hi", model_id="qwen3.5:4b", task_category=TaskCategory.GENERAL_CHAT))
        assert r_chat.content == "OK"
        chat_reqs = [p for path, p in recorded if path == "/api/chat"]
        assert chat_reqs[-1]["think"] is False
        # Chat answers were capped at 256 tokens, which cut long replies off;
        # the requested fix raises the default to 1024.
        assert chat_reqs[-1]["options"]["num_predict"] == 1024
        # num_ctx defaults to the deliberate 8192 (DEFAULT_NUM_CTX in
        # context_window.py) until /api/show reports the model's real limit.
        assert chat_reqs[-1]["options"]["num_ctx"] == 8192
        assert chat_reqs[-1]["keep_alive"] == "60m"

        # 2. Planning default (num_predict=512, cached /api/show)
        show_before = sum(1 for path, _ in recorded if path == "/api/show")
        adapter.generate(ModelRequest(prompt="Plan", model_id="qwen3.5:4b", task_category=TaskCategory.REASONING))
        show_after = sum(1 for path, _ in recorded if path == "/api/show")
        assert show_after == show_before  # cached!
        assert [p for path, p in recorded if path == "/api/chat"][-1]["options"]["num_predict"] == 512

        # 3. Non-thinking model from /api/show omits think
        adapter.generate(ModelRequest(prompt="Hi", model_id="llama3:8b"))
        assert "think" not in [p for path, p in recorded if path == "/api/chat"][-1]

        # 4. reasoning=True override
        adapter.generate(ModelRequest(prompt="Deep", model_id="qwen3.5:4b", metadata={"reasoning": True}))
        last = [p for path, p in recorded if path == "/api/chat"][-1]
        assert last["think"] is True
        assert last["options"]["num_predict"] >= 2048
    finally:
        srv.shutdown()
        srv.server_close()


def test_empty_after_thinking_retries_once_with_think_false(caplog):
    recorded = []

    class EmptyThinkOnceHandler(BaseHTTPRequestHandler):
        def do_POST(self):
            ln = int(self.headers.get("Content-Length", 0))
            payload = json.loads(self.rfile.read(ln).decode("utf-8")) if ln else {}
            recorded.append((self.path, payload))
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            if self.path == "/api/show":
                self.wfile.write(json.dumps({"capabilities": ["thinking"]}).encode())
            else:
                chat_n = sum(1 for p, _ in recorded if p == "/api/chat")
                if chat_n == 1:
                    self.wfile.write(json.dumps({"message": {"role": "assistant", "content": "", "thinking": "long thought"}, "done": True}).encode())
                else:
                    self.wfile.write(json.dumps({"message": {"role": "assistant", "content": "Recovered answer"}, "done": True}).encode())

        def log_message(self, *args):
            pass

    srv, url = _start_stub(EmptyThinkOnceHandler)
    try:
        adapter = OllamaProviderAdapter(base_url=url, default_model="qwen3.5:4b")
        with caplog.at_level("WARNING"):
            resp = adapter.generate(ModelRequest(prompt="Hello", model_id="qwen3.5:4b", metadata={"reasoning": True}))
        assert resp.content == "Recovered answer"
        assert "EMPTY_AFTER_THINKING" in caplog.text
        chats = [p for path, p in recorded if path == "/api/chat"]
        assert len(chats) == 2
        assert chats[0]["think"] is True
        assert chats[1]["think"] is False
    finally:
        srv.shutdown()
        srv.server_close()


def test_supervisor_gateway_reasoning_uses_chat_think_false():
    recorded = []

    class StubHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps({"models": [{"name": "qwen3.5:4b"}]}).encode())

        def do_POST(self):
            ln = int(self.headers.get("Content-Length", 0))
            payload = json.loads(self.rfile.read(ln).decode("utf-8")) if ln else {}
            recorded.append((self.path, payload))
            self.send_response(200)
            self.end_headers()
            if self.path == "/api/show":
                self.wfile.write(json.dumps({"capabilities": ["thinking"]}).encode())
            else:
                self.wfile.write(json.dumps({"message": {"role": "assistant", "content": "{}"}, "done": True}).encode())

        def log_message(self, *args):
            pass

    srv, url = _start_stub(StubHandler)
    try:
        reg = ModelRegistry()
        adapter = OllamaProviderAdapter(base_url=url, default_model="qwen3.5:4b")
        reg.register_provider(adapter)
        reg.set_alias("reasoning", "qwen3.5:4b")
        gw = ModelGateway(registry=reg, router=ModelRouter(registry=reg))
        rp = GatewayReasoningProvider(gateway=gw, preferred_model_or_alias="reasoning")
        resp = rp.reason(ReasoningRequest(prompt="Plan", system_prompt="JSON", response_format={"type": "json_object"}))
        assert resp.content == "{}"
        chats = [p for path, p in recorded if path == "/api/chat"]
        assert len(chats) == 1
        assert chats[0]["think"] is False
        assert chats[0]["options"]["num_predict"] == 512
        assert chats[0]["format"] == "json"
    finally:
        srv.shutdown()
        srv.server_close()


def test_desktop_local_model_uses_think_false_and_bounded_timeout():
    from src.desktop import local_model

    assert local_model.REQUEST_TIMEOUT <= 60
    captured = {}

    class StubHandler(BaseHTTPRequestHandler):
        def do_POST(self):
            ln = int(self.headers.get("Content-Length", 0))
            captured["payload"] = json.loads(self.rfile.read(ln).decode("utf-8"))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps({"response": '{"action": "done"}'}).encode())

        def log_message(self, *args):
            pass

    srv, url = _start_stub(StubHandler)
    try:
        client = local_model.OllamaClient(host=url.replace("http://", ""), model="qwen3.5:4b")
        reply = client.generate("sys", "open calc")
        assert reply.text == '{"action": "done"}'
        assert captured["payload"]["think"] is False
    finally:
        srv.shutdown()
        srv.server_close()


def test_desktop_local_model_skips_empty_or_corrupt_images_that_ollama_400s_on():
    """Recorded real 400 body: {"error":"Failed to load image or audio file"}."""
    from src.desktop import local_model

    requests = []

    class StubHandler(BaseHTTPRequestHandler):
        def do_POST(self):
            ln = int(self.headers.get("Content-Length", 0))
            payload = json.loads(self.rfile.read(ln).decode("utf-8"))
            requests.append((self.path, payload))
            if self.path == "/api/show":
                body = {"capabilities": ["completion", "vision"]}
                self.send_response(200)
            elif payload.get("images"):
                body = {"error": "Failed to load image or audio file"}
                self.send_response(400)
            else:
                body = {"response": '{"action": "done"}'}
                self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps(body).encode())

        def log_message(self, *args):
            pass

    srv, url = _start_stub(StubHandler)
    try:
        client = local_model.OllamaClient(host=url.replace("http://", ""), model="qwen3.5:4b")
        reply = client.generate("sys", "open calc", image_jpeg=b"", images=[b"not-an-image"])
        assert reply.text == '{"action": "done"}'
        generate_calls = [p for path, p in requests if path == "/api/generate"]
        assert len(generate_calls) == 1
        assert "images" not in generate_calls[0]
        assert generate_calls[0]["think"] is False
        assert generate_calls[0]["format"] == "json"
    finally:
        srv.shutdown()
        srv.server_close()


def test_desktop_local_model_does_not_send_images_to_non_vision_model():
    from src.desktop import local_model

    requests = []

    class StubHandler(BaseHTTPRequestHandler):
        def do_POST(self):
            ln = int(self.headers.get("Content-Length", 0))
            payload = json.loads(self.rfile.read(ln).decode("utf-8"))
            requests.append((self.path, payload))
            if self.path == "/api/show":
                body = {"capabilities": ["completion"]}
            else:
                body = {"response": '{"action": "done"}'}
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps(body).encode())

        def log_message(self, *args):
            pass

    srv, url = _start_stub(StubHandler)
    try:
        client = local_model.OllamaClient(host=url.replace("http://", ""), model="text-only")
        client.generate("sys", "open calc", image_jpeg=b"\xff\xd8\xff\xe0fakejpeg")
        paths = [path for path, _ in requests]
        assert paths == ["/api/show", "/api/generate"]
        generate_payload = requests[1][1]
        assert "images" not in generate_payload
        assert generate_payload["model"] == "text-only"
    finally:
        srv.shutdown()
        srv.server_close()


def test_recorded_ollama_400_body_is_logged_and_surfaced_cleanly(caplog):
    """Real Ollama rejected an unreadable image with HTTP 400 and body
    {"error":"Failed to load image or audio file"}. The raw body goes to the
    server log; the UI gets a clean human message only."""
    from src.desktop import local_model
    from src.desktop.control_worker import DesktopControlWorker

    recorded_body = {"error": "Failed to load image or audio file"}

    class StubHandler(BaseHTTPRequestHandler):
        def do_POST(self):
            ln = int(self.headers.get("Content-Length", 0))
            payload = json.loads(self.rfile.read(ln).decode("utf-8"))
            if self.path == "/api/show":
                body = {"capabilities": ["completion", "vision"]}
                self.send_response(200)
            else:
                body = recorded_body
                self.send_response(400)
            self.end_headers()
            self.wfile.write(json.dumps(body).encode())

        def log_message(self, *args):
            pass

    srv, url = _start_stub(StubHandler)
    try:
        caplog.set_level("WARNING")
        client = local_model.OllamaClient(host=url.replace("http://", ""), model="qwen3.5:4b")
        with pytest.raises(local_model.LocalModelError) as excinfo:
            client.generate("sys", "open calc", image_jpeg=b"\xff\xd8\xff\xe0fakejpeg")
        assert "Failed to load image or audio file" in caplog.text

        worker = DesktopControlWorker(
            broker=object(), model=client, execute_fn=lambda cmd: {"ok": True})
        run = worker.run_sync("open the calculator window")
        assert run.status == "failed"
        assert "HTTP" not in run.message
        assert "400" not in run.message
        assert "Failed to load image" not in run.message
        assert "Traceback" not in run.message
        assert run.message == (
            "Desktop control could not start: Ollama rejected the request because "
            "the attached image could not be read. Check that the configured model "
            "accepts images, then try again.")
    finally:
        srv.shutdown()
        srv.server_close()
