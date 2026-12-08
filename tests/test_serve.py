"""Testes do subcomando `serve` da CLI.

A montagem do argv é uma função pura (testada com valores literais do ticket)
e a execução é exercitada com `subprocess.run`/`shutil.which` monkeypatchados —
nenhum teste depende de llama-server instalado.
"""

import shutil
import subprocess

from src.cli import construir_argv_serve, main


def test_argv_do_serve_usa_o_modelo_e_as_flags_acordadas():
    argv = construir_argv_serve(8080)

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


def test_argv_do_serve_respeita_a_porta_informada():
    argv = construir_argv_serve(9090)

    assert argv[-2:] == ["--port", "9090"]


def test_serve_falha_com_mensagem_clara_sem_o_binario(monkeypatch, capsys):
    monkeypatch.setattr(shutil, "which", lambda nome: None)

    codigo = main(["serve"])

    assert codigo != 0
    erro = capsys.readouterr().err
    assert "llama-server" in erro
    assert "Traceback" not in erro


def test_serve_executa_o_llama_server_com_o_argv_montado(monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda nome: "/usr/bin/llama-server")
    capturado = {}

    def fake_run(argv, **kwargs):
        capturado["argv"] = argv
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(subprocess, "run", fake_run)

    codigo = main(["serve", "--port", "9090"])

    assert codigo == 0
    assert capturado["argv"] == construir_argv_serve(9090)