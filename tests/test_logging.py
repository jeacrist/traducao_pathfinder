"""Tests for execution logs and the --v flag (ticket 07).

No network, no real LLM: the LLM call sites are monkeypatched.
"""

import logging
import urllib.error
from pathlib import Path

import pytest

from src.cli import build_parser, configure_logging
from src.llm import chat_completions
from src.queue import connect, ingest
from src.translation import translate_queue

FIXTURE = Path(__file__).parent / "fixtures" / "enGB_small.json"


@pytest.mark.parametrize("command", ["translate", "review", "run"])
@pytest.mark.parametrize("flag", ["--v", "-v"])
def test_v_accepted(command, flag):
    args = build_parser().parse_args([command, flag])
    assert args.v is True


@pytest.mark.parametrize("command", ["translate", "review", "run"])
def test_v_default_is_false(command):
    args = build_parser().parse_args([command])
    assert args.v is False


@pytest.mark.parametrize("command", ["ingest", "serve", "status", "export"])
def test_v_rejected(command):
    with pytest.raises(SystemExit):
        build_parser().parse_args([command, "--v"])


def test_configure_logging_levels():
    configure_logging(False)
    assert logging.getLogger().level == logging.INFO
    configure_logging(True)
    assert logging.getLogger().level == logging.DEBUG


def test_translate_queue_logs(caplog, tmp_path, monkeypatch):
    calls = {"n": 0}

    def fake_chat_completions(endpoint, system_prompt, user_prompt, **kwargs):
        calls["n"] += 1
        return f"PT: {user_prompt}"

    monkeypatch.setattr(
        "src.translation.chat_completions", fake_chat_completions
    )
    db = tmp_path / "queue.sqlite3"
    ingest(str(db), str(FIXTURE))
    con = connect(str(db))
    try:
        with caplog.at_level(logging.DEBUG, logger="src.translation"):
            summary = translate_queue(con, "http://localhost:8080", dedup=True)
    finally:
        con.close()

    assert summary["translated"] == 3
    assert calls["n"] == 2
    records = [(rec.levelno, rec.getMessage()) for rec in caplog.records]
    assert any(
        level == logging.INFO and "lote com 3 string(s)" in message
        for level, message in records
    )
    assert any(
        level == logging.DEBUG and "Dedup [" in message
        for level, message in records
    )
    assert any(
        level == logging.DEBUG and "Traduzida [" in message
        for level, message in records
    )


def test_chat_completions_transient_retry(caplog, monkeypatch):
    failed = []

    def fake_post(url, payload, timeout):
        if not failed:
            failed.append(True)
            raise urllib.error.URLError("connection refused")
        return "ok"

    monkeypatch.setattr("src.llm._post_openai", fake_post)
    with caplog.at_level(logging.DEBUG, logger="src.llm"):
        result = chat_completions(
            "http://localhost:8080", "system", "user",
            max_attempts=2, base_delay=0.0,
        )

    assert result == "ok"
    assert any(
        rec.levelno == logging.WARNING and "transitório" in rec.getMessage()
        for rec in caplog.records
    )
