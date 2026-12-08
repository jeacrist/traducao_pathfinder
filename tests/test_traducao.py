"""Testes e2e do subcomando `translate` da CLI (seam: CLI ponta a ponta).

Usam o mesmo padrão de stub OpenAI-compatível de tests/test_llm.py: um
http.server local (127.0.0.1, porta efêmera) que fala /v1/chat/completions.
Nenhum teste depende de rede externa nem de um LLM real.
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
from src.fila import conectar

FIXTURE = Path(__file__).parent / "fixtures" / "enGB_small.json"


class _StubLLM:
    """Estado compartilhado do stub OpenAI-compatível."""

    def __init__(self):
        self.lock = threading.Lock()
        self.requisicoes = []  # [(path, corpo_dict), ...]
        self.traducoes = {}  # texto do usuário -> tradução a devolver
        self.conteudo_padrao = "Tradução stub"
        self.falhar_texts = set()  # textos do usuário -> responder 500 sempre
        # Retomada após queda: trava na requisição `bloquear_indice` (0-based)
        # até `bloqueio_solto` ser ativado pelo teste.
        self.bloquear_indice = None
        self.bloqueio_solto = threading.Event()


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
            indice = len(stub.requisicoes)
            stub.requisicoes.append((self.path, corpo))

        if stub.bloquear_indice == indice and not stub.bloqueio_solto.is_set():
            stub.bloqueio_solto.wait(timeout=30)

        texto = corpo["messages"][-1]["content"]
        if texto in stub.falhar_texts:
            payload = json.dumps({"error": {"message": "falha"}}).encode()
            self._responder(500, payload)
            return

        conteudo = stub.traducoes.get(texto, stub.conteudo_padrao)
        resposta = {
            "choices": [
                {"message": {"role": "assistant", "content": conteudo}}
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
            pass  # cliente pode ter morrido no meio (teste de retomada)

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


def test_translate_processa_o_lote_e_marca_traduzida(tmp_path, stub_llm):
    stub, endpoint = stub_llm
    stub.traducoes = {"Damage bonus": "Bônus de dano", "Attack": "Ataque"}
    db = tmp_path / "fila.sqlite3"
    assert main(["ingest", "--input", str(FIXTURE), "--db", str(db)]) == 0

    assert main(["translate", "--db", str(db), "--endpoint", endpoint]) == 0

    rows = _jobs(db)
    assert [estado for _, _, estado, _, _, _ in rows] == ["traduzida"] * 3
    # O texto traduzido é gravado na coluna traducao.
    assert [traducao for _, _, _, traducao, _, _ in rows] == [
        "Bônus de dano", "Ataque", "Bônus de dano",
    ]
    # Uma string por requisição: cada corpo leva exatamente um texto do fixture.
    assert len(stub.requisicoes) == 3
    textos = [corpo["messages"][-1]["content"] for _, corpo in stub.requisicoes]
    assert textos == ["Damage bonus", "Attack", "Damage bonus"]


def test_dedup_traduz_textos_identicos_uma_vez_e_reaproveita(tmp_path, stub_llm):
    stub, endpoint = stub_llm
    stub.traducoes = {"Damage bonus": "Bônus de dano", "Attack": "Ataque"}
    db = tmp_path / "fila.sqlite3"
    main(["ingest", "--input", str(FIXTURE), "--db", str(db)])

    assert main(["translate", "--db", str(db), "--endpoint", endpoint, "--dedup"]) == 0

    rows = _jobs(db)
    assert all(estado == "traduzida" for _, _, estado, _, _, _ in rows)
    # As duas ocorrências de "Damage bonus" compartilham a tradução.
    assert [traducao for _, _, _, traducao, _, _ in rows] == [
        "Bônus de dano", "Ataque", "Bônus de dano",
    ]
    # Textos idênticos traduzidos uma só vez: 2 chamadas ao LLM, não 3.
    textos = [corpo["messages"][-1]["content"] for _, corpo in stub.requisicoes]
    assert sorted(textos) == ["Attack", "Damage bonus"]


def test_falha_apos_retries_marca_falhou_sem_bloquear_o_lote(tmp_path, stub_llm, monkeypatch):
    stub, endpoint = stub_llm
    stub.traducoes = {"Damage bonus": "Bônus de dano"}
    stub.falhar_texts = {"Attack"}  # responde 500 sempre → esgota os retries
    # Backoff real custaria segundos; o retry em si continua sendo exercitado.
    monkeypatch.setattr(time, "sleep", lambda _segundos: None)
    db = tmp_path / "fila.sqlite3"
    main(["ingest", "--input", str(FIXTURE), "--db", str(db)])

    assert main(["translate", "--db", str(db), "--endpoint", endpoint]) == 0

    rows = _jobs(db)
    # A string que falhou não bloqueia o batch: as outras seguem e são traduzidas.
    assert [estado for _, _, estado, _, _, _ in rows] == ["traduzida", "falhou", "traduzida"]
    key, value, estado, traducao, attempts, error = rows[1]
    assert value == "Attack"
    assert traducao is None
    assert error is not None and "3 tentativa" in error
    assert attempts == 1


def test_interromper_no_meio_e_retomar_retoma_das_strings_nao_concluidas(tmp_path, stub_llm):
    stub, endpoint = stub_llm
    stub.traducoes = {"Damage bonus": "Bônus de dano", "Attack": "Ataque"}
    db = tmp_path / "fila.sqlite3"
    main(["ingest", "--input", str(FIXTURE), "--db", str(db)])

    # translate como subprocesso (para poder matá-lo no meio do lote); o stub
    # trava a 2ª requisição (job "Attack") até o teste liberar.
    stub.bloquear_indice = 1
    raiz = Path(__file__).parent.parent
    proc = subprocess.Popen(
        [sys.executable, "-m", "src.cli", "translate", "--db", str(db), "--endpoint", endpoint],
        cwd=raiz, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    try:
        _aguardar_requisicoes(stub, 2)
    finally:
        proc.terminate()  # SIGTERM: queda no meio do batch
        proc.communicate(timeout=15)

    # Checkpoint por string: job 1 foi commitado antes da queda; job 2 ficou
    # pendente (interrompido); job 3 nunca chegou.
    rows = _jobs(db)
    assert [estado for _, _, estado, _, _, _ in rows] == ["traduzida", "pendente", "pendente"]
    assert rows[0][3] == "Bônus de dano"

    # Rodar de novo retoma exatamente das strings não concluídas.
    stub.bloqueio_solto.set()
    assert main(["translate", "--db", str(db), "--endpoint", endpoint]) == 0

    rows = _jobs(db)
    assert [estado for _, _, estado, _, _, _ in rows] == ["traduzida"] * 3
    # Sem retradução do que já estava pronto: 2 chamadas na queda (job 1 OK,
    # job 2 travado) + 2 na retomada (jobs 2 e 3). Se o job 1 fosse refeito,
    # seriam 5.
    assert len(stub.requisicoes) == 4


def test_fila_com_60_strings_e_processada_por_completo(tmp_path, stub_llm):
    """Lote de 50 não basta: o laço continua até a fila esvaziar."""
    stub, endpoint = stub_llm
    db = tmp_path / "fila.sqlite3"
    entrada = tmp_path / "entrada.json"
    entrada.write_text(
        json.dumps({
            "$id": "1",
            "strings": [
                {"Key": f"chave-{i:04d}", "Value": f"Texto {i}"}
                for i in range(60)
            ],
        }),
        encoding="utf-8",
    )
    assert main(["ingest", "--input", str(entrada), "--db", str(db)]) == 0

    assert main(["translate", "--db", str(db), "--endpoint", endpoint]) == 0

    rows = _jobs(db)
    assert len(rows) == 60
    assert all(estado == "traduzida" for _, _, estado, _, _, _ in rows)
    assert all(traducao == "Tradução stub" for _, _, _, traducao, _, _ in rows)
    assert len(stub.requisicoes) == 60


def test_conectar_migra_banco_antigo_sem_coluna_traducao(tmp_path):
    """Bancos criados antes do ticket 03 ganham a coluna `traducao` ao abrir."""
    # Esquema da versão anterior (sem `traducao`), como um pipeline.sqlite3
    # criado antes desta mudança.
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

    con = conectar(db)
    try:
        colunas = {row[1] for row in con.execute("PRAGMA table_info(jobs)")}
        assert "traducao" in colunas
    finally:
        con.close()


def _aguardar_requisicoes(stub, n, timeout=15.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with stub.lock:
            if len(stub.requisicoes) >= n:
                return
        time.sleep(0.05)
    raise AssertionError(f"stub só recebeu {len(stub.requisicoes)} de {n} requisições")


def _jobs(db) -> list[tuple]:
    con = sqlite3.connect(db)
    try:
        return con.execute(
            "SELECT key, value, state, traducao, attempts, error FROM jobs ORDER BY id"
        ).fetchall()
    finally:
        con.close()