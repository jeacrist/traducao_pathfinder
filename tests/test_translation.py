"""E2E tests for the `translate` subcommand of the CLI (seam: end-to-end CLI).

They use the same OpenAI-compatible stub pattern as tests/test_llm.py: a
local http.server (127.0.0.1, ephemeral port) speaking /v1/chat/completions.
No test depends on external network or a real LLM.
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
from src.queue import connect

FIXTURE = Path(__file__).parent / "fixtures" / "enGB_small.json"


class _StubLLM:
    """Shared state of the OpenAI-compatible stub."""

    def __init__(self):
        self.lock = threading.Lock()
        self.requests = []  # [(path, body_dict), ...]
        self.translations = {}  # user text -> translation to return
        self.default_content = "Tradução stub"
        self.fail_texts = set()  # user texts -> always answer 500
        # Resume after crash: blocks on request `block_index` (0-based)
        # until `unblock_event` is set by the test.
        self.block_index = None
        self.unblock_event = threading.Event()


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

        text = body["messages"][-1]["content"]
        if text in stub.fail_texts:
            payload = json.dumps({"error": {"message": "falha"}}).encode()
            self._respond(500, payload)
            return

        content = stub.translations.get(text, stub.default_content)
        response = {
            "choices": [
                {"message": {"role": "assistant", "content": content}}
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


def test_translate_processes_the_batch_and_marks_traduzida(tmp_path, stub_llm):
    stub, endpoint = stub_llm
    stub.translations = {"Damage bonus": "Bônus de dano", "Attack": "Ataque"}
    db = tmp_path / "fila.sqlite3"
    assert main(["ingest", "--input", str(FIXTURE), "--db", str(db)]) == 0

    assert main(["translate", "--db", str(db), "--endpoint", endpoint]) == 0

    rows = _jobs(db)
    assert [state for _, _, state, _, _, _ in rows] == ["traduzida"] * 3
    # The translated text is stored in the traducao column.
    assert [translation for _, _, _, translation, _, _ in rows] == [
        "Bônus de dano", "Ataque", "Bônus de dano",
    ]
    # One string per request: each body carries exactly one fixture text.
    assert len(stub.requests) == 3
    texts = [body["messages"][-1]["content"] for _, body in stub.requests]
    assert texts == ["Damage bonus", "Attack", "Damage bonus"]


def test_dedup_translates_identical_texts_once_and_reuses(tmp_path, stub_llm):
    stub, endpoint = stub_llm
    stub.translations = {"Damage bonus": "Bônus de dano", "Attack": "Ataque"}
    db = tmp_path / "fila.sqlite3"
    main(["ingest", "--input", str(FIXTURE), "--db", str(db)])

    assert main(["translate", "--db", str(db), "--endpoint", endpoint, "--dedup"]) == 0

    rows = _jobs(db)
    assert all(state == "traduzida" for _, _, state, _, _, _ in rows)
    # The two occurrences of "Damage bonus" share the translation.
    assert [translation for _, _, _, translation, _, _ in rows] == [
        "Bônus de dano", "Ataque", "Bônus de dano",
    ]
    # Identical texts translated only once: 2 LLM calls, not 3.
    texts = [body["messages"][-1]["content"] for _, body in stub.requests]
    assert sorted(texts) == ["Attack", "Damage bonus"]


def test_failure_after_retries_marks_falhou_without_blocking_the_batch(tmp_path, stub_llm, monkeypatch):
    stub, endpoint = stub_llm
    stub.translations = {"Damage bonus": "Bônus de dano"}
    stub.fail_texts = {"Attack"}  # always answers 500 → exhausts the retries
    # Real backoff would cost seconds; the retry itself is still exercised.
    monkeypatch.setattr(time, "sleep", lambda _seconds: None)
    db = tmp_path / "fila.sqlite3"
    main(["ingest", "--input", str(FIXTURE), "--db", str(db)])

    assert main(["translate", "--db", str(db), "--endpoint", endpoint]) == 0

    rows = _jobs(db)
    # The failed string does not block the batch: the others go through and are translated.
    assert [state for _, _, state, _, _, _ in rows] == ["traduzida", "falhou", "traduzida"]
    key, value, state, translation, attempts, error = rows[1]
    assert value == "Attack"
    assert translation is None
    assert error is not None and "3 tentativa" in error
    assert attempts == 1


def test_interrupt_midway_and_resume_picks_up_unfinished_strings(tmp_path, stub_llm):
    stub, endpoint = stub_llm
    stub.translations = {"Damage bonus": "Bônus de dano", "Attack": "Ataque"}
    db = tmp_path / "fila.sqlite3"
    main(["ingest", "--input", str(FIXTURE), "--db", str(db)])

    # translate as a subprocess (so it can be killed mid-batch); the stub
    # blocks the 2nd request (job "Attack") until the test releases it.
    stub.block_index = 1
    repo_root = Path(__file__).parent.parent
    proc = subprocess.Popen(
        [sys.executable, "-m", "src.cli", "translate", "--db", str(db), "--endpoint", endpoint],
        cwd=repo_root, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    try:
        _wait_for_requests(stub, 2)
    finally:
        proc.terminate()  # SIGTERM: crash in the middle of the batch
        proc.communicate(timeout=15)

    # Per-string checkpoint: job 1 was committed before the crash; job 2 was
    # left `pendente` (interrupted); job 3 never arrived.
    rows = _jobs(db)
    assert [state for _, _, state, _, _, _ in rows] == ["traduzida", "pendente", "pendente"]
    assert rows[0][3] == "Bônus de dano"

    # Running again resumes exactly from the unfinished strings.
    stub.unblock_event.set()
    assert main(["translate", "--db", str(db), "--endpoint", endpoint]) == 0

    rows = _jobs(db)
    assert [state for _, _, state, _, _, _ in rows] == ["traduzida"] * 3
    # No re-translation of what was already done: 2 calls during the crash
    # (job 1 OK, job 2 blocked) + 2 on resume (jobs 2 and 3). If job 1 had
    # been redone, there would be 5.
    assert len(stub.requests) == 4


def test_queue_with_60_strings_is_fully_processed(tmp_path, stub_llm):
    """A batch of 50 is not enough: the loop continues until the queue empties."""
    stub, endpoint = stub_llm
    db = tmp_path / "fila.sqlite3"
    input_path = tmp_path / "entrada.json"
    input_path.write_text(
        json.dumps({
            "$id": "1",
            "strings": [
                {"Key": f"chave-{i:04d}", "Value": f"Texto {i}"}
                for i in range(60)
            ],
        }),
        encoding="utf-8",
    )
    assert main(["ingest", "--input", str(input_path), "--db", str(db)]) == 0

    assert main(["translate", "--db", str(db), "--endpoint", endpoint]) == 0

    rows = _jobs(db)
    assert len(rows) == 60
    assert all(state == "traduzida" for _, _, state, _, _, _ in rows)
    assert all(translation == "Tradução stub" for _, _, _, translation, _, _ in rows)
    assert len(stub.requests) == 60


def test_connect_migrates_old_db_without_traducao_column(tmp_path):
    """Databases created before ticket 03 gain the `traducao` column when opened."""
    # Schema of the previous version (without `traducao`), like a pipeline.sqlite3
    # created before this change.
    db = tmp_path / "antigo.sqlite3"
    con = sqlite3.connect(db)
    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS jobs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            key TEXT NOT NULL UNIQUE,
            value TEXT NOT NULL,
            state TEXT NOT NULL DEFAULT 'pendente'
                CHECK (state IN ('pendente', 'traduzida', 'revisada', 'falhou')),
            attempts INTEGER NOT NULL DEFAULT 0,
            error TEXT,
            updated_at TEXT NOT NULL DEFAULT (datetime('now'))
        );
        """
    )
    con.commit()
    con.close()

    con = connect(db)
    try:
        columns = {row[1] for row in con.execute("PRAGMA table_info(jobs)")}
        assert "traducao" in columns
    finally:
        con.close()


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
            "SELECT key, value, state, traducao, attempts, error FROM jobs ORDER BY id"
        ).fetchall()
    finally:
        con.close()