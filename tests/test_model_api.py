from __future__ import annotations

import json
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from test_foundry.adapters.crypto import KeyVault
from test_foundry.adapters.model_api import ModelError, OpenAICompatibleClient


class Handler(BaseHTTPRequestHandler):
    hits: list[dict[str, object]] = []
    mode = "ok"

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length).decode("utf-8")
        Handler.hits.append(
            {"path": self.path, "authorization": self.headers.get("Authorization"), "body": body}
        )
        if Handler.mode == "redirect":
            self.send_response(307)
            self.send_header("Location", "/capture")
            self.end_headers()
            return
        if Handler.mode == "auth":
            self.send_response(401)
            self.end_headers()
            return
        if Handler.mode == "rate":
            self.send_response(429)
            self.end_headers()
            return
        if Handler.mode == "bad":
            payload = {"choices": [{"message": {"content": "not-json"}}]}
        else:
            payload = {"choices": [{"message": {"content": json.dumps({"ok": True})}}]}
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, format, *args):
        return


@contextmanager
def model_server(mode: str):
    Handler.hits = []
    Handler.mode = mode
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", server
    finally:
        server.shutdown()
        thread.join(timeout=2)
        server.server_close()


def client_for(base_url: str) -> OpenAICompatibleClient:
    return OpenAICompatibleClient(base_url=base_url, model="demo", api_key="sk-secret")


def test_valid_openai_compatible_response():
    with model_server("ok") as (base_url, _):
        result = client_for(base_url).complete_json(
            messages=[{"role": "user", "content": "hello"}], schema_name="x"
        )
    assert result == {"ok": True}
    assert Handler.hits[0]["path"] == "/chat/completions"
    assert Handler.hits[0]["authorization"] == "Bearer sk-secret"


def test_redirect_is_not_followed_and_key_is_not_replayed():
    with model_server("redirect") as (base_url, _), pytest.raises(ModelError, match="重定向"):
        client_for(base_url).complete_json(messages=[], schema_name="x")
    assert len(Handler.hits) == 1
    assert Handler.hits[0]["path"] == "/chat/completions"


def test_auth_and_rate_errors_are_readable():
    with model_server("auth") as (base_url, _), pytest.raises(ModelError, match="鉴权"):
        client_for(base_url).complete_json(messages=[], schema_name="x")
    with model_server("rate") as (base_url, _), pytest.raises(ModelError, match="限流"):
        client_for(base_url).complete_json(messages=[], schema_name="x")


def test_invalid_json_content_is_schema_error():
    with model_server("bad") as (base_url, _), pytest.raises(ModelError, match="JSON"):
        client_for(base_url).complete_json(messages=[], schema_name="x")


def test_base_url_validation_rejects_embedded_credentials():
    with pytest.raises(ModelError, match="账号密码"):
        OpenAICompatibleClient(base_url="https://user:pass@example.com/v1", model="x", api_key="k")


def test_key_vault_round_trip_and_mask(tmp_path: Path):
    vault = KeyVault(tmp_path)
    ciphertext = vault.encrypt("sk-123456789")
    assert "sk-123456789" not in ciphertext
    assert vault.decrypt(ciphertext) == "sk-123456789"
    assert vault.mask(ciphertext) == "sk-••••789"
    reloaded = KeyVault(tmp_path)
    assert reloaded.decrypt(ciphertext) == "sk-123456789"
