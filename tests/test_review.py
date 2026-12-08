"""E2E tests for the `review` subcommand of the CLI (seam: end-to-end CLI).

They use the same OpenAI-compatible stub pattern as tests/test_translation.py.
The reviewer receives the original + the translation; the tests control the
reviewer's answer by swapping the stubs between the translation and review
phases.
"""

import http.server
import json
import sqlite3
import threading
import time
from pathlib import Path

import pytest

from src.cli import main

# Small review-specific fixture (the shared one stays untouched): covers
# special field, HTML tag + literal break and plain text.
_STRINGS = [
    {"Key": "k-campo", "Value": "Deal {0} damage"},
    {"Key": "k-tag", "Value": "Inflict <color=red>damage</color>\\n"},
    {"Key": "k-simples", "Value": "Attack"},
]

# "Correct" translation of each string (used in the translation phase and as
# the reference for what the reviewer should return when the translation is
# right).
_TRANSLATION_BY_ORIGINAL = {
    "Deal {0} damage": "Cause {0} de dano",
    "Inflict <color=red>damage</color>\\n": "Inflija <color=red>dano</color>\\n",
    "Attack": "Ataque",
}


class _StubLLM:
    """Shared state of the OpenAI-compatible stub."""

    def __init__(self):
        self.lock = threading.Lock()
        self.requests = []  # [(path, body_dict), ...]
        # Exact answer: full prompt -> content.
        self.exact_responses = {}
        # Fallback for the translation phase: original text -> content. In
        # translation the prompt is the original itself (matched by equality).
        self.responses_by_original = {}
        # Fallback for the review phase: the received translation is in the
        # reviewer prompt as a substring; the test matches on it so we can
        # control the reviewer's answer per string.
        self.responses_by_translation = {}

    def response_for(self, prompt: str) -> str:
        if prompt in self.exact_responses:
            return self.exact_responses[prompt]
        for original, content in self.responses_by_original.items():
            if original in prompt:
                return content
        for translation, content in self.responses_by_translation.items():
            if translation in prompt:
                return content
        return "Tradução stub"


class _StubHandler(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        stub = self.server.stub
        size = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(size) if size else b""
        try:
            body = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            body = {}
        with stub.lock:
            stub.requests.append((self.path, body))

        prompt = body["messages"][-1]["content"]
        response = {
            "choices": [
                {"message": {"role": "assistant", "content": stub.response_for(prompt)}}
            ]
        }
        self._respond(200, json.dumps(response).encode())

    def _respond(self, status, payload):
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
        except OSError:
            pass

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


@pytest.fixture
def prepare_queue(tmp_path, stub_llm):
    """Returns a function that ingests the fixture and translates with the given translations.

    Returns (db, endpoint, stub) with the whole queue in state `traduzida`.
    """
    stub, endpoint = stub_llm

    def _prepare(translations: dict[str, str]):
        stub.responses_by_original = dict(translations)
        db = tmp_path / "fila.sqlite3"
        input_path = tmp_path / "entrada.json"
        input_path.write_text(
            json.dumps({"$id": "1", "strings": _STRINGS}), encoding="utf-8"
        )
        assert main(["ingest", "--input", str(input_path), "--db", str(db)]) == 0
        assert main(["translate", "--db", str(db), "--endpoint", endpoint]) == 0
        return db, endpoint, stub

    return _prepare


def test_review_of_correct_translation_passes_unchanged(prepare_queue, capsys):
    db, endpoint, stub = prepare_queue(_TRANSLATION_BY_ORIGINAL)

    assert main(["review", "--db", str(db), "--endpoint", endpoint]) == 0

    rows = _jobs(db)
    assert [state for _, _, state, _, _ in rows] == ["revisada"] * 3
    # Correct translation passes without change.
    assert [translation for _, _, _, translation, _ in rows] == [
        "Cause {0} de dano",
        "Inflija <color=red>dano</color>\\n",
        "Ataque",
    ]
    # Review report: 3 passed, none corrected, none failed.
    output = capsys.readouterr().out
    assert "Revisão concluída: 3 passou, 0 corrigida, 0 falha(s)." in output

    # The reviewer received original + translation together in each call.
    review_prompts = _review_prompts(stub)
    assert len(review_prompts) == 3
    for original, translation in _TRANSLATION_BY_ORIGINAL.items():
        assert any(
            f"Original:\n{original}" in prompt
            and f"Tradução atual:\n{translation}" in prompt
            for prompt in review_prompts
        )


def test_reviewer_automatically_corrects_translation_with_wrong_sense(prepare_queue, capsys):
    bad_translation = "Negocia {0} dano"  # wrong sense of "Deal {0} damage"
    db, endpoint, stub = prepare_queue({
        "Deal {0} damage": bad_translation,
        "Inflict <color=red>damage</color>\\n": "Inflija <color=red>dano</color>\\n",
        "Attack": "Ataque",
    })

    # Review phase: the reviewer returns the correction for the bad translation
    # and keeps the other two, which are correct.
    stub.responses_by_original = {}
    stub.responses_by_translation = {
        bad_translation: "Cause {0} de dano",
        "Inflija <color=red>dano</color>\\n": "Inflija <color=red>dano</color>\\n",
        "Ataque": "Ataque",
    }

    assert main(["review", "--db", str(db), "--endpoint", endpoint]) == 0

    rows = _jobs(db)
    assert [state for _, _, state, _, _ in rows] == ["revisada"] * 3
    # The problematic string was corrected; the others passed unchanged.
    assert rows[0][3] == "Cause {0} de dano"
    assert rows[1][3] == "Inflija <color=red>dano</color>\\n"
    assert rows[2][3] == "Ataque"
    output = capsys.readouterr().out
    assert "Revisão concluída: 2 passou, 1 corrigida, 0 falha(s)." in output


def test_unrecoverable_string_stays_falhou_without_blocking_the_batch(
    prepare_queue, monkeypatch, capsys
):
    db, endpoint, stub = prepare_queue(_TRANSLATION_BY_ORIGINAL)
    # Real backoff would cost seconds; the retry itself is still exercised.
    monkeypatch.setattr(time, "sleep", lambda _seconds: None)

    # The reviewer always returns, for "Deal {0} damage", a version without
    # the {0} field: validation rejects and exhausts the attempts → unrecoverable.
    stub.responses_by_original = {}
    stub.responses_by_translation = {
        "Cause {0} de dano": "Cause dano",
        "Inflija <color=red>dano</color>\\n": "Inflija <color=red>dano</color>\\n",
        "Ataque": "Ataque",
    }

    assert main(["review", "--db", str(db), "--endpoint", endpoint]) == 0

    rows = _jobs(db)
    # The unrecoverable string does not block the batch: the others go through
    # and are reviewed normally.
    assert [state for _, _, state, _, _ in rows] == ["falhou", "revisada", "revisada"]
    key, value, state, translation, error = rows[0]
    assert value == "Deal {0} damage"
    assert error is not None and "rejeitada" in error
    # The review report lists the failure with the key and the value.
    output = capsys.readouterr().out
    assert "Revisão concluída: 2 passou, 0 corrigida, 1 falha(s)." in output
    assert "Falhou [k-campo]: Deal {0} damage" in output


def _review_prompts(stub) -> list[str]:
    """User prompts of the calls whose expected answer comes from the reviewer."""
    return [
        body["messages"][-1]["content"]
        for _, body in stub.requests
        if body["messages"][-1]["content"].startswith("Revise a tradução")
    ]


def _jobs(db) -> list[tuple]:
    con = sqlite3.connect(db)
    try:
        return con.execute(
            "SELECT key, value, state, traducao, error FROM jobs ORDER BY id"
        ).fetchall()
    finally:
        con.close()