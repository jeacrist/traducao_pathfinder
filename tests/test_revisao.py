"""Testes e2e do subcomando `review` da CLI (seam: CLI ponta a ponta).

Usam o mesmo padrão de stub OpenAI-compatível de tests/test_traducao.py.
O revisor recebe o original + a tradução; os testes controlam a resposta do
revisor trocando os stubs entre as fases de tradução e de revisão.
"""

import http.server
import json
import sqlite3
import threading
import time
from pathlib import Path

import pytest

from src.cli import main

# Fixture pequeno próprio da revisão (o compartilhado fica intocado): cobre
# campo especial, tag HTML + quebra literal e texto simples.
_STRINGS = [
    {"Key": "k-campo", "Value": "Deal {0} damage"},
    {"Key": "k-tag", "Value": "Inflict <color=red>damage</color>\\n"},
    {"Key": "k-simples", "Value": "Attack"},
]

# Tradução "correta" de cada string (usada na fase de tradução e como
# referência do que o revisor deve devolver quando a tradução está certa).
_TRADUCAO_POR_ORIGINAL = {
    "Deal {0} damage": "Cause {0} de dano",
    "Inflict <color=red>damage</color>\\n": "Inflija <color=red>dano</color>\\n",
    "Attack": "Ataque",
}


class _StubLLM:
    """Estado compartilhado do stub OpenAI-compatível."""

    def __init__(self):
        self.lock = threading.Lock()
        self.requisicoes = []  # [(path, corpo_dict), ...]
        # Resposta exata: prompt completo -> conteúdo.
        self.respostas = {}
        # Fallback da fase de tradução: texto original -> conteúdo. Na
        # tradução o prompt é o próprio original (bate por igualdade).
        self.respostas_por_original = {}
        # Fallback da fase de revisão: a tradução recebida está no prompt do
        # revisor como substring; o teste casa por ela para controlarmos a
        # resposta do revisor por string.
        self.respostas_por_traducao = {}

    def resposta_para(self, prompt: str) -> str:
        if prompt in self.respostas:
            return self.respostas[prompt]
        for original, conteudo in self.respostas_por_original.items():
            if original in prompt:
                return conteudo
        for traducao, conteudo in self.respostas_por_traducao.items():
            if traducao in prompt:
                return conteudo
        return "Tradução stub"


class _StubHandler(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        stub = self.server.stub
        tamanho = int(self.headers.get("Content-Length", 0))
        bruto = self.rfile.read(tamanho) if tamanho else b""
        try:
            corpo = json.loads(bruto) if bruto else {}
        except json.JSONDecodeError:
            corpo = {}
        with stub.lock:
            stub.requisicoes.append((self.path, corpo))

        prompt = corpo["messages"][-1]["content"]
        resposta = {
            "choices": [
                {"message": {"role": "assistant", "content": stub.resposta_para(prompt)}}
            ]
        }
        self._responder(200, json.dumps(resposta).encode())

    def _responder(self, status, payload):
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
        except OSError:
            pass

    def log_message(self, fmt, *args):  # silencia o log padrão no teste
        pass


@pytest.fixture
def stub_llm():
    stub = _StubLLM()
    servidor = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _StubHandler)
    servidor.stub = stub
    thread = threading.Thread(target=servidor.serve_forever, daemon=True)
    thread.start()
    endpoint = f"http://127.0.0.1:{servidor.server_address[1]}"
    try:
        yield stub, endpoint
    finally:
        servidor.shutdown()
        servidor.server_close()
        thread.join(timeout=5)


@pytest.fixture
def preparar_fila(tmp_path, stub_llm):
    """Retorna função que ingere o fixture e traduz com as traduções dadas.

    Devolve (db, endpoint, stub) com a fila inteira em estado `traduzida`.
    """
    stub, endpoint = stub_llm

    def _preparar(traducoes: dict[str, str]):
        stub.respostas_por_original = dict(traducoes)
        db = tmp_path / "fila.sqlite3"
        entrada = tmp_path / "entrada.json"
        entrada.write_text(
            json.dumps({"$id": "1", "strings": _STRINGS}), encoding="utf-8"
        )
        assert main(["ingest", "--input", str(entrada), "--db", str(db)]) == 0
        assert main(["translate", "--db", str(db), "--endpoint", endpoint]) == 0
        return db, endpoint, stub

    return _preparar


def test_revisao_de_traducao_correta_passa_sem_alteracao(preparar_fila, capsys):
    db, endpoint, stub = preparar_fila(_TRADUCAO_POR_ORIGINAL)

    assert main(["review", "--db", str(db), "--endpoint", endpoint]) == 0

    rows = _jobs(db)
    assert [estado for _, _, estado, _, _ in rows] == ["revisada"] * 3
    # Tradução correta passa sem alteração.
    assert [traducao for _, _, _, traducao, _ in rows] == [
        "Cause {0} de dano",
        "Inflija <color=red>dano</color>\\n",
        "Ataque",
    ]
    # Relatório de revisão: 3 passaram, nenhuma corrigida, nenhuma falhou.
    saida = capsys.readouterr().out
    assert "Revisão concluída: 3 passou, 0 corrigida, 0 falha(s)." in saida

    # O revisor recebeu original + tradução juntos em cada chamada.
    prompts_revisao = _prompts_de_revisao(stub)
    assert len(prompts_revisao) == 3
    for original, traducao in _TRADUCAO_POR_ORIGINAL.items():
        assert any(
            f"Original:\n{original}" in prompt
            and f"Tradução atual:\n{traducao}" in prompt
            for prompt in prompts_revisao
        )


def test_revisor_corrige_automaticamente_traducao_com_sentido_errado(preparar_fila, capsys):
    traducao_ruim = "Negocia {0} dano"  # sentido errado de "Deal {0} damage"
    db, endpoint, stub = preparar_fila({
        "Deal {0} damage": traducao_ruim,
        "Inflict <color=red>damage</color>\\n": "Inflija <color=red>dano</color>\\n",
        "Attack": "Ataque",
    })

    # Fase de revisão: o revisor devolve a correção para a tradução ruim e
    # mantém as outras duas, que estão certas.
    stub.respostas_por_original = {}
    stub.respostas_por_traducao = {
        traducao_ruim: "Cause {0} de dano",
        "Inflija <color=red>dano</color>\\n": "Inflija <color=red>dano</color>\\n",
        "Ataque": "Ataque",
    }

    assert main(["review", "--db", str(db), "--endpoint", endpoint]) == 0

    rows = _jobs(db)
    assert [estado for _, _, estado, _, _ in rows] == ["revisada"] * 3
    # A string com problema foi corrigida; as outras passaram sem alteração.
    assert rows[0][3] == "Cause {0} de dano"
    assert rows[1][3] == "Inflija <color=red>dano</color>\\n"
    assert rows[2][3] == "Ataque"
    saida = capsys.readouterr().out
    assert "Revisão concluída: 2 passou, 1 corrigida, 0 falha(s)." in saida


def test_string_irrecuperavel_fica_falhou_sem_bloquear_o_lote(
    preparar_fila, monkeypatch, capsys
):
    db, endpoint, stub = preparar_fila(_TRADUCAO_POR_ORIGINAL)
    # Backoff real custaria segundos; o retry em si continua sendo exercitado.
    monkeypatch.setattr(time, "sleep", lambda _segundos: None)

    # O revisor sempre devolve, para "Deal {0} damage", uma versão sem o
    # campo {0}: a validação rejeita e esgota as tentativas → irrecuperável.
    stub.respostas_por_original = {}
    stub.respostas_por_traducao = {
        "Cause {0} de dano": "Cause dano",
        "Inflija <color=red>dano</color>\\n": "Inflija <color=red>dano</color>\\n",
        "Ataque": "Ataque",
    }

    assert main(["review", "--db", str(db), "--endpoint", endpoint]) == 0

    rows = _jobs(db)
    # A string irrecuperável não bloqueia o batch: as outras seguem e são
    # revisadas normalmente.
    assert [estado for _, _, estado, _, _ in rows] == ["falhou", "revisada", "revisada"]
    chave, valor, estado, traducao, error = rows[0]
    assert valor == "Deal {0} damage"
    assert error is not None and "rejeitada" in error
    # Relatório de revisão lista a falha com a chave e o valor.
    saida = capsys.readouterr().out
    assert "Revisão concluída: 2 passou, 0 corrigida, 1 falha(s)." in saida
    assert "Falhou [k-campo]: Deal {0} damage" in saida


def _prompts_de_revisao(stub) -> list[str]:
    """User prompts das chamadas cuja resposta esperada é do revisor."""
    return [
        corpo["messages"][-1]["content"]
        for _, corpo in stub.requisicoes
        if corpo["messages"][-1]["content"].startswith("Revise a tradução")
    ]


def _jobs(db) -> list[tuple]:
    con = sqlite3.connect(db)
    try:
        return con.execute(
            "SELECT key, value, state, traducao, error FROM jobs ORDER BY id"
        ).fetchall()
    finally:
        con.close()