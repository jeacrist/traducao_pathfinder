"""E2E tests for the orchestrator subcommands of the CLI (ticket 05): run,
status and export.

They use the same OpenAI-compatible stub pattern as tests/test_translation.py,
extended with the review-phase routing from tests/test_review.py: the stub
answers the translation phase (the prompt is the original text itself) and the
review phase (the prompt starts with "Revise a tradução") independently, so
`run` can drive the whole pipeline without a real LLM. No test depends on
external network.
"""

import http.server
import json
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from src.cli import main

FIXTURE = Path(__file__).parent / "fixtures" / "enGB_small.json"

# Fixture keys, in the original file's order (the third string repeats the
# first value).
_KEYS = [
    "ee15f0be-712b-40ba-8d1b-6575ece633e6",
    "11111111-2222-3333-4444-555555555555",
    "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
]

# Correct translations of the fixture strings; the reviewer receives them and
# passes them unchanged.
_TRANSLATIONS = {"Damage bonus": "Bônus de dano", "Attack": "Ataque"}


class _StubLLM:
    """Shared state of the OpenAI-compatible stub (translation + review)."""

    def __init__(self):
        self.lock = threading.Lock()
        self.requests = []  # [(path, body_dict), ...]
        # Translation phase: the prompt is the original text itself.
        self.translations = {}
        # Review phase: the reviewer prompt contains the received translation
        # as a substring; match on it to control the reviewer per string.
        self.review_answers = {}
        self.default_content = "Tradução stub"
        self.fail_texts = set()  # translation-phase texts -> always answer 500
        # Crash resume: blocks on request `block_index` (0-based) until
        # `unblock_event` is set by the test.
        self.block_index = None
        self.unblock_event = threading.Event()

    def response_for(self, prompt: str) -> str:
        if prompt.startswith("Revise a tradução"):
            for translation, content in self.review_answers.items():
                if translation in prompt:
                    return content
            return self.default_content
        return self.translations.get(prompt, self.default_content)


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
            index = len(stub.requests)
            stub.requests.append((self.path, body))

        if stub.block_index == index and not stub.unblock_event.is_set():
            stub.unblock_event.wait(timeout=30)

        prompt = body["messages"][-1]["content"]
        if prompt in stub.fail_texts:
            payload = json.dumps({"error": {"message": "falha"}}).encode()
            self._respond(500, payload)
            return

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
            pass  # the client may have died mid-request (resume test)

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


def _prepare_full_flow(tmp_path, stub, endpoint) -> Path:
    """Ingest the fixture and run the orchestrator until the queue empties.

    The reviewer passes every translation unchanged, so the flow ends with
    every job `revisada`. Returns the database path.
    """
    stub.translations = dict(_TRANSLATIONS)
    stub.review_answers = {
        "Bônus de dano": "Bônus de dano",
        "Ataque": "Ataque",
    }
    db = tmp_path / "fila.sqlite3"
    assert main(["ingest", "--input", str(FIXTURE), "--db", str(db)]) == 0
    assert main(["run", "--db", str(db), "--endpoint", endpoint]) == 0
    return db


def test_run_drives_the_full_flow_until_the_queue_empties(tmp_path, stub_llm, capsys):
    stub, endpoint = stub_llm
    db = _prepare_full_flow(tmp_path, stub, endpoint)

    rows = _jobs(db)
    assert [state for _, _, state, _, _ in rows] == ["revisada"] * 3
    assert [translation for _, _, _, translation, _ in rows] == [
        "Bônus de dano", "Ataque", "Bônus de dano",
    ]
    # One call per string per phase: 3 translations + 3 reviews.
    assert len(stub.requests) == 6
    review_prompts = [
        body["messages"][-1]["content"]
        for _, body in stub.requests
        if body["messages"][-1]["content"].startswith("Revise a tradução")
    ]
    assert len(review_prompts) == 3
    # The reviewer received original + translation together in each call.
    for original, translation in _TRANSLATIONS.items():
        assert any(
            f"Original:\n{original}" in prompt
            and f"Tradução atual:\n{translation}" in prompt
            for prompt in review_prompts
        )
    output = capsys.readouterr().out
    assert "Pipeline concluído: 3 revisada(s), 0 falha(s)." in output


def test_run_resume_after_crash_continues_from_the_checkpoint(tmp_path, stub_llm):
    stub, endpoint = stub_llm
    stub.translations = dict(_TRANSLATIONS)
    stub.review_answers = {
        "Bônus de dano": "Bônus de dano",
        "Ataque": "Ataque",
    }
    db = tmp_path / "fila.sqlite3"
    assert main(["ingest", "--input", str(FIXTURE), "--db", str(db)]) == 0

    # run as a subprocess (so it can be killed mid-flow); the stub blocks the
    # 2nd request (job "Attack") until the test releases it.
    stub.block_index = 1
    repo_root = Path(__file__).parent.parent
    proc = subprocess.Popen(
        [sys.executable, "-m", "src.cli", "run", "--db", str(db), "--endpoint", endpoint],
        cwd=repo_root, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    try:
        _wait_for_requests(stub, 2)
    finally:
        proc.terminate()  # crash in the middle of the flow
        proc.communicate(timeout=15)

    # Per-string checkpoint: job 1 was translated and committed before the
    # crash; job 2 was interrupted; job 3 never arrived. Nothing was reviewed.
    rows = _jobs(db)
    assert [state for _, _, state, _, _ in rows] == ["traduzida", "pendente", "pendente"]

    # Running again resumes from the checkpoint and completes the flow.
    stub.unblock_event.set()
    assert main(["run", "--db", str(db), "--endpoint", endpoint]) == 0

    rows = _jobs(db)
    assert [state for _, _, state, _, _ in rows] == ["revisada"] * 3
    # 2 calls in the crashed run (job 1 OK, job 2 blocked) + 2 translations
    # and 3 reviews on resume = 7. Nothing already done was redone.
    assert len(stub.requests) == 7


def test_status_shows_counts_per_state(tmp_path, capsys):
    db = tmp_path / "fila.sqlite3"
    input_path = tmp_path / "entrada.json"
    strings = [{"Key": f"chave-{letter}", "Value": f"Texto {letter}"} for letter in "abcd"]
    input_path.write_text(
        json.dumps({"$id": "1", "strings": strings}), encoding="utf-8"
    )
    assert main(["ingest", "--input", str(input_path), "--db", str(db)]) == 0

    # One job in each state: chave-a traduzida, chave-b revisada, chave-c
    # falhou, chave-d still pendente.
    con = sqlite3.connect(db)
    con.execute("UPDATE jobs SET state = 'traduzida' WHERE key = 'chave-a'")
    con.execute("UPDATE jobs SET state = 'revisada' WHERE key = 'chave-b'")
    con.execute("UPDATE jobs SET state = 'falhou' WHERE key = 'chave-c'")
    con.commit()
    con.close()

    assert main(["status", "--db", str(db)]) == 0
    output = capsys.readouterr().out
    assert "pendente: 1" in output
    assert "traduzida: 1" in output
    assert "revisada: 1" in output
    assert "falhou: 1" in output
    assert "total: 4" in output


def test_export_generates_ptgb_from_the_reviewed_strings(tmp_path, stub_llm):
    stub, endpoint = stub_llm
    db = _prepare_full_flow(tmp_path, stub, endpoint)
    output_path = tmp_path / "ptGB.json"

    assert main(["export", "--db", str(db), "--output", str(output_path)]) == 0

    data = json.loads(output_path.read_text(encoding="utf-8"))
    # Same format as the original: $id + strings with Key/Value, in the
    # original file's key order.
    assert data["$id"] == "1"
    assert data["strings"] == [
        {"Key": _KEYS[0], "Value": "Bônus de dano"},
        {"Key": _KEYS[1], "Value": "Ataque"},
        {"Key": _KEYS[2], "Value": "Bônus de dano"},
    ]


def test_export_skips_failed_strings_and_reports_them(tmp_path, stub_llm, monkeypatch, capsys):
    stub, endpoint = stub_llm
    stub.translations = {"Damage bonus": "Bônus de dano"}  # "Attack" untranslated
    stub.fail_texts = {"Attack"}  # always answers 500 → exhausts the retries
    stub.review_answers = {"Bônus de dano": "Bônus de dano"}  # reviewer passes it through
    # Real backoff would cost seconds; the retry itself is still exercised.
    monkeypatch.setattr(time, "sleep", lambda _seconds: None)
    db = tmp_path / "fila.sqlite3"
    assert main(["ingest", "--input", str(FIXTURE), "--db", str(db)]) == 0
    # The failed string does not block the flow: the others go through.
    assert main(["run", "--db", str(db), "--endpoint", endpoint]) == 0

    output_path = tmp_path / "ptGB.json"
    assert main(["export", "--db", str(db), "--output", str(output_path)]) == 0

    # The file carries only the reviewed strings, in the original order.
    data = json.loads(output_path.read_text(encoding="utf-8"))
    assert data["strings"] == [
        {"Key": _KEYS[0], "Value": "Bônus de dano"},
        {"Key": _KEYS[2], "Value": "Bônus de dano"},
    ]
    # The final report lists the failed string (key + value).
    output = capsys.readouterr().out
    assert f"Falhou [{_KEYS[1]}]: Attack" in output


def _wait_for_requests(stub, n, timeout=15.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with stub.lock:
            if len(stub.requests) >= n:
                return
        time.sleep(0.05)
    raise AssertionError(f"stub só recebeu {len(stub.requests)} de {n} requisições")


def _jobs(db) -> list[tuple]:
    con = sqlite3.connect(db)
    try:
        return con.execute(
            "SELECT key, value, state, traducao, error FROM jobs ORDER BY id"
        ).fetchall()
    finally:
        con.close()