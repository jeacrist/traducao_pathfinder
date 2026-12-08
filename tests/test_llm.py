"""Tests for the LLM client (src/llm.py) against an OpenAI-compatible stub.

The stub is a local http.server (127.0.0.1, ephemeral port) speaking the
/v1/chat/completions protocol. The tests exercise the real transport (urllib)
with no external network and no llama-server installed.
"""

import http.server
import json
import threading

import pytest

from src.llm import LLMError, chat_completions


class _StubLLM:
    """Shared state of the OpenAI-compatible stub."""

    def __init__(self):
        self.requests = []  # [(path, body_dict), ...]
        self.transient_failures = 0  # the next N requests answer 500
        self.content = "Tradução stub"
        self.malformed_response = False  # if True, answers 200 without "choices"


class _StubHandler(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        stub = self.server.stub
        size = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(size) if size else b""
        try:
            body = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            body = {}
        stub.requests.append((self.path, body))

        if stub.transient_failures > 0:
            stub.transient_failures -= 1
            payload = json.dumps({"error": {"message": "falha transitoria"}}).encode()
            self._respond(500, payload)
            return

        if stub.malformed_response:
            response = {"error": "shape inesperada"}
        else:
            response = {
                "choices": [
                    {"message": {"role": "assistant", "content": stub.content}}
                ]
            }
        self._respond(200, json.dumps(response).encode())

    def _respond(self, status, payload):
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, fmt, *args):  # silence the default log in tests
        pass


@pytest.fixture
def stub_llm():
    stub = _StubLLM()
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _StubHandler)
    server.stub = stub
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    endpoint = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        yield stub, endpoint
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_success_returns_content(stub_llm):
    stub, endpoint = stub_llm

    result = chat_completions(endpoint, "system", "user", base_delay=0)

    assert result == "Tradução stub"
    assert len(stub.requests) == 1


def test_sends_the_agreed_sampling(stub_llm):
    stub, endpoint = stub_llm

    chat_completions(endpoint, "sys prompt", "user prompt", base_delay=0)

    path, body = stub.requests[0]
    assert path == "/v1/chat/completions"
    assert body["model"] == "qwen4-35b-a3b"
    # Sampling agreed for the local model.
    assert body["temperature"] == 1.0
    assert body["top_p"] == 0.95
    assert body["top_k"] == 20
    assert [m["role"] for m in body["messages"]] == ["system", "user"]
    assert body["messages"][0]["content"] == "sys prompt"
    assert body["messages"][1]["content"] == "user prompt"


def test_retries_until_success_after_transient_failures(stub_llm):
    stub, endpoint = stub_llm
    stub.transient_failures = 2  # the first two calls answer 500

    result = chat_completions(endpoint, "sys", "user", base_delay=0, max_attempts=5)

    assert result == "Tradução stub"
    # Two transient failures + one success.
    assert len(stub.requests) == 3


def test_exhausts_attempts_and_raises_error(stub_llm):
    stub, endpoint = stub_llm
    stub.transient_failures = 99  # never succeeds

    with pytest.raises(LLMError):
        chat_completions(endpoint, "sys", "user", base_delay=0, max_attempts=3)

    # Exhausted exactly the configured number of attempts.
    assert len(stub.requests) == 3


def test_malformed_200_response_raises_a_clear_error(stub_llm):
    stub, endpoint = stub_llm
    stub.malformed_response = True

    with pytest.raises(LLMError) as info:
        chat_completions(endpoint, "sys", "user", base_delay=0, max_attempts=1)

    # The message must explain the unexpected shape, not a raw KeyError.
    assert "resposta inesperada" in str(info.value)
    # A 200 response is not transient: it must not be retried.
    assert len(stub.requests) == 1


def test_given_endpoint_is_respected(stub_llm):
    stub, endpoint = stub_llm

    # A trailing slash on the endpoint must not break the route assembly.
    result = chat_completions(endpoint + "/", "sys", "user", base_delay=0)

    assert result == "Tradução stub"
    assert stub.requests[0][0] == "/v1/chat/completions"