"""Regression tests: the desktop Ollama client sends options.num_ctx."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

from src.agent.context_window import DEFAULT_NUM_CTX
from src.desktop import local_model


def _start_stub(handler_cls):
    srv = HTTPServer(("127.0.0.1", 0), handler_cls)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, f"http://127.0.0.1:{srv.server_port}"


def test_generate_sends_options_num_ctx(tmp_path, monkeypatch):
    monkeypatch.delenv("SAGE_NUM_CTX", raising=False)
    requests = []

    class StubHandler(BaseHTTPRequestHandler):
        def do_POST(self):
            ln = int(self.headers.get("Content-Length", 0))
            payload = json.loads(self.rfile.read(ln).decode("utf-8"))
            requests.append((self.path, payload))
            self.send_response(200)
            self.end_headers()
            if self.path == "/api/show":
                body = {"capabilities": ["completion"], "model_info": {"general.context_length": 4096}}
            else:
                body = {"response": '{"action": "done"}', "prompt_eval_count": 120, "eval_count": 12}
            self.wfile.write(json.dumps(body).encode())

        def log_message(self, *args):
            pass

    srv, url = _start_stub(StubHandler)
    try:
        client = local_model.OllamaClient(host=url.replace("http://", ""), model="qwen3.5:4b")
        reply = client.generate("sys", "hi")
        payload = [p for path, p in requests if path == "/api/generate"][-1]
        assert payload["options"]["num_ctx"] == 4096
        assert reply.prompt_tokens == 120
        # Second call reuses the cached context limit.
        client.generate("sys", "hi again")
        shows = [p for path, p in requests if path == "/api/show"]
        assert len(shows) == 1
    finally:
        srv.shutdown()
        srv.server_close()


def test_generate_num_ctx_uses_configured_default_and_env(monkeypatch):
    monkeypatch.delenv("SAGE_NUM_CTX", raising=False)
    requests = []

    class StubHandler(BaseHTTPRequestHandler):
        def do_POST(self):
            ln = int(self.headers.get("Content-Length", 0))
            payload = json.loads(self.rfile.read(ln).decode("utf-8"))
            requests.append((self.path, payload))
            self.send_response(200)
            self.end_headers()
            if self.path == "/api/show":
                body = {"capabilities": ["completion"]}
            else:
                body = {"response": "ok"}
            self.wfile.write(json.dumps(body).encode())

        def log_message(self, *args):
            pass

    srv, url = _start_stub(StubHandler)
    try:
        client = local_model.OllamaClient(host=url.replace("http://", ""), model="text-only")
        client.generate("sys", "hi")
        first = [p for path, p in requests if path == "/api/generate"][-1]
        assert first["options"]["num_ctx"] == DEFAULT_NUM_CTX
        assert first["options"]["num_ctx"] > 4096

        monkeypatch.setenv("SAGE_NUM_CTX", "6144")
        client2 = local_model.OllamaClient(host=url.replace("http://", ""), model="text-only")
        client2.generate("sys", "hi")
        second = [p for path, p in requests if path == "/api/generate"][-1]
        assert second["options"]["num_ctx"] == 6144
    finally:
        srv.shutdown()
        srv.server_close()
