"""Tests for the `serve` subcommand of the CLI.

The argv assembly is a pure function (tested with the ticket's literal values)
and the execution is exercised with `subprocess.run`/`shutil.which`
monkeypatched — no test depends on llama-server being installed.
"""

import shutil
import subprocess

from src.cli import build_serve_argv, main


def test_serve_argv_uses_the_agreed_model_and_flags():
    argv = build_serve_argv(8080)

    assert argv == [
        "llama-server",
        "-m", "Qwen4-35B-A3B-UD-IQ3_XXS",
        "--alias", "qwen4-35b-a3b",
        "--spec-type", "draft-mtp",
        "--spec-draft-n-max", "2",
        "-ngl", "99",
        "-fa", "on",
        "--jinja",
        "-np", "1",
        "-c", "16384",
        "-ctk", "q8_0",
        "-ctv", "q8_0",
        "--load-mode", "mmap",
        "--lazy-mode", "on",
        "--temp", "1.0",
        "--top-p", "0.95",
        "--top-k", "20",
        "--min-p", "0.0",
        "--host", "0.0.0.0",
        "--port", "8080",
    ]


def test_serve_argv_respects_the_given_port():
    argv = build_serve_argv(9090)

    assert argv[-2:] == ["--port", "9090"]


def test_serve_fails_with_a_clear_message_without_the_binary(monkeypatch, capsys):
    monkeypatch.setattr(shutil, "which", lambda nome: None)

    code = main(["serve"])

    assert code != 0
    erro = capsys.readouterr().err
    assert "llama-server" in erro
    assert "Traceback" not in erro


def test_serve_runs_the_llama_server_with_the_assembled_argv(monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda nome: "/usr/bin/llama-server")
    captured = {}

    def fake_run(argv, **kwargs):
        captured["argv"] = argv
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(subprocess, "run", fake_run)

    code = main(["serve", "--port", "9090"])

    assert code == 0
    assert captured["argv"] == build_serve_argv(9090)