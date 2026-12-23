"""Spec LLM-1/LLM-2: real provider adapters over their HTTP protocols."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest
from pydantic import SecretStr

from vigil.config import Settings
from vigil.llm import FakeLLM, LLMError, build_llm


@contextmanager
def stub_provider(response_body: dict[str, Any]) -> Iterator[tuple[str, list[dict[str, Any]]]]:
    """A tiny HTTP server that records requests and returns one canned response."""
    requests: list[dict[str, Any]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers.get("content-length", "0"))
            raw = self.rfile.read(length) if length else b"{}"
            requests.append(
                {
                    "path": self.path,
                    "headers": {key.lower(): value for key, value in self.headers.items()},
                    "body": json.loads(raw.decode("utf-8")),
                }
            )
            payload = json.dumps(response_body).encode("utf-8")
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, format: str, *args: Any) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        host, port = server.server_address[:2]
        yield f"http://{host}:{port}", requests
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_build_llm_fails_loudly_without_credentials() -> None:
    with pytest.raises(LLMError, match="VIGIL_OPENAI_API_KEY"):
        build_llm(Settings(_env_file=None, llm_backend="openai"))
    with pytest.raises(LLMError, match="VIGIL_ANTHROPIC_API_KEY"):
        build_llm(Settings(_env_file=None, llm_backend="anthropic"))
    assert isinstance(build_llm(Settings(_env_file=None, llm_backend="fake")), FakeLLM)


def test_openai_client_speaks_chat_completions() -> None:
    completion = json.dumps({"ok": True})
    response = {
        "id": "chatcmpl-test",
        "object": "chat.completion",
        "created": 1_700_000_000,
        "model": "test-model",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": completion},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 3, "completion_tokens": 4, "total_tokens": 7},
    }
    with stub_provider(response) as (base_url, requests):
        settings = Settings(
            _env_file=None,
            llm_backend="openai",
            reasoning_model="test-model",
            openai_api_key=SecretStr("sk-test"),
            openai_base_url=f"{base_url}/v1",
            llm_timeout_seconds=5,
        )
        llm = build_llm(settings)
        output = llm.complete(
            system="be terse",
            prompt="assess this",
            json_schema={"type": "object", "properties": {}, "additionalProperties": False},
        )

    assert llm.model == "test-model"
    assert output == completion
    assert len(requests) == 1
    request = requests[0]
    assert request["path"].endswith("/chat/completions")
    assert request["headers"]["authorization"] == "Bearer sk-test"
    assert request["body"]["model"] == "test-model"
    assert request["body"]["messages"] == [
        {"role": "system", "content": "be terse"},
        {"role": "user", "content": "assess this"},
    ]
    assert request["body"]["response_format"]["type"] == "json_schema"


def test_openai_client_sends_image_data_url_for_vision_requests() -> None:
    completion = json.dumps({"ok": True})
    response = {
        "id": "chatcmpl-vision",
        "object": "chat.completion",
        "created": 1_700_000_000,
        "model": "test-vision",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": completion},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 3, "completion_tokens": 4, "total_tokens": 7},
    }
    image = "data:image/jpeg;base64,AAAA"
    with stub_provider(response) as (base_url, requests):
        settings = Settings(
            _env_file=None,
            llm_backend="openai",
            reasoning_model="test-vision",
            openai_api_key=SecretStr("sk-test"),
            openai_base_url=f"{base_url}/v1",
            llm_timeout_seconds=5,
        )
        llm = build_llm(settings)
        output = llm.complete(
            system="be terse",
            prompt="what is this",
            max_tokens=1800,
            image_data_url=image,
        )

    assert output == completion
    body = requests[0]["body"]
    assert body["max_tokens"] == 1800
    assert body["messages"][1]["content"] == [
        {"type": "text", "text": "what is this"},
        {"type": "image_url", "image_url": {"url": image}},
    ]


def test_anthropic_client_speaks_messages() -> None:
    completion = json.dumps({"ok": True})
    response = {
        "id": "msg_test",
        "type": "message",
        "role": "assistant",
        "model": "claude-test",
        "content": [{"type": "text", "text": completion}],
        "stop_reason": "end_turn",
        "stop_sequence": None,
        "usage": {"input_tokens": 3, "output_tokens": 4},
    }
    with stub_provider(response) as (base_url, requests):
        settings = Settings(
            _env_file=None,
            llm_backend="anthropic",
            reasoning_model="claude-test",
            anthropic_api_key=SecretStr("ak-test"),
            anthropic_base_url=base_url,
            llm_timeout_seconds=5,
        )
        llm = build_llm(settings)
        output = llm.complete(
            system="be terse",
            prompt="assess this",
            json_schema={"type": "object", "properties": {}},
        )

    assert llm.model == "claude-test"
    assert output == completion
    request = requests[0]
    assert request["path"].endswith("/v1/messages")
    auth_header = request["headers"].get("x-api-key") or request["headers"].get("authorization")
    assert auth_header in {"ak-test", "Bearer ak-test"}
    assert request["headers"]["anthropic-version"]
    assert request["body"]["model"] == "claude-test"
    assert request["body"]["system"].startswith("be terse")
    assert "JSON object" in request["body"]["system"]
    assert request["body"]["messages"] == [{"role": "user", "content": "assess this"}]
