"""Testes do cliente LLM (src/llm.py) contra um stub OpenAI-compatível.

O stub é um http.server local (127.0.0.1, porta efêmera) que fala o protocolo
/v1/chat/completions. Os testes exercitam o transporte real (urllib) sem rede
externa nem llama-server instalado.
"""

import http.server
import json
import threading

import pytest

from src.llm import LLMError, chat_completions


class _StubLLM:
    """Estado compartilhado do stub OpenAI-compatível."""

    def __init__(self):
        self.requisicoes = []  # [(path, corpo_dict), ...]
        self.falhas_transitorias = 0  # próximas N requisições respondem 500
        self.conteudo = "Tradução stub"
        self.resposta_malformada = False  # se True, responde 200 sem "choices"


class _StubHandler(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        stub = self.server.stub
        tamanho = int(self.headers.get("Content-Length", 0))
        bruto = self.rfile.read(tamanho) if tamanho else b""
        try:
            corpo = json.loads(bruto) if bruto else {}
        except json.JSONDecodeError:
            corpo = {}
        stub.requisicoes.append((self.path, corpo))

        if stub.falhas_transitorias > 0:
            stub.falhas_transitorias -= 1
            payload = json.dumps({"error": {"message": "falha transitoria"}}).encode()
            self._responder(500, payload)
            return

        if stub.resposta_malformada:
            resposta = {"error": "shape inesperada"}
        else:
            resposta = {
                "choices": [
                    {"message": {"role": "assistant", "content": stub.conteudo}}
                ]
            }
        self._responder(200, json.dumps(resposta).encode())

    def _responder(self, status, payload):
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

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


def test_sucesso_retorna_conteudo(stub_llm):
    stub, endpoint = stub_llm

    resultado = chat_completions(endpoint, "system", "user", base_delay=0)

    assert resultado == "Tradução stub"
    assert len(stub.requisicoes) == 1


def test_envia_amostragem_acordada(stub_llm):
    stub, endpoint = stub_llm

    chat_completions(endpoint, "sys prompt", "user prompt", base_delay=0)

    path, corpo = stub.requisicoes[0]
    assert path == "/v1/chat/completions"
    assert corpo["model"] == "qwen4-35b-a3b"
    # Amostragem acordada para o modelo local.
    assert corpo["temperature"] == 1.0
    assert corpo["top_p"] == 0.95
    assert corpo["top_k"] == 20
    assert [m["role"] for m in corpo["messages"]] == ["system", "user"]
    assert corpo["messages"][0]["content"] == "sys prompt"
    assert corpo["messages"][1]["content"] == "user prompt"


def test_repete_ate_sucesso_apos_falhas_transitorias(stub_llm):
    stub, endpoint = stub_llm
    stub.falhas_transitorias = 2  # as duas primeiras chamadas respondem 500

    resultado = chat_completions(endpoint, "sys", "user", base_delay=0, max_attempts=5)

    assert resultado == "Tradução stub"
    # Duas falhas transitórias + uma sucesso.
    assert len(stub.requisicoes) == 3


def test_esgota_tentativas_e_expoe_erro(stub_llm):
    stub, endpoint = stub_llm
    stub.falhas_transitorias = 99  # nunca vai sucesso

    with pytest.raises(LLMError):
        chat_completions(endpoint, "sys", "user", base_delay=0, max_attempts=3)

    # Esgotou exatamente as tentativas configuradas.
    assert len(stub.requisicoes) == 3


def test_resposta_200_malformada_gera_erro_claro(stub_llm):
    stub, endpoint = stub_llm
    stub.resposta_malformada = True

    with pytest.raises(LLMError) as info:
        chat_completions(endpoint, "sys", "user", base_delay=0, max_attempts=1)

    # A mensagem deve explicar o formato inesperado, não um KeyError cru.
    assert "resposta inesperada" in str(info.value)
    # Resposta 200 não é transitória: não deve repetir.
    assert len(stub.requisicoes) == 1


def test_endpoint_informado_e_respeitado(stub_llm):
    stub, endpoint = stub_llm

    # Uma barra final no endpoint não deve quebrar a montagem da rota.
    resultado = chat_completions(endpoint + "/", "sys", "user", base_delay=0)

    assert resultado == "Tradução stub"
    assert stub.requisicoes[0][0] == "/v1/chat/completions"