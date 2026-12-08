"""Cliente LLM para endpoints OpenAI-compatíveis (/v1/chat/completions).

Usa apenas a stdlib (urllib.request). Envia system prompt + user prompt com a
amostragem acordada para o modelo local (temperature 1.0, top_p 0.95, top_k 20;
`top_k` vai como campo extra no corpo — o llama.cpp aceita).

Chamadas são repetidas com backoff exponencial enquanto o erro for transitório
(HTTP 5xx/429 ou falha de rede). Esgotadas as tentativas, levanta `LLMError`
com a mensagem, para o chamador marcar o job como `falhou`.
"""

import json
import time
import urllib.error
import urllib.request

# Amostragem acordada para o modelo local (Qwen4-35B-A3B-UD-IQ3_XXS).
_TEMPERATURE = 1.0
_TOP_P = 0.95
_TOP_K = 20

# Modelo usado nas chamadas: o alias registrado no llama-server (--alias).
_MODELO_PADRAO = "qwen4-35b-a3b"

_TIMEOUT_PADRAO = 120.0


class LLMError(Exception):
    """Falha ao chamar o LLM após esgotadas as tentativas."""


def _montar_payload(system_prompt: str, user_prompt: str, model: str) -> dict:
    return {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": _TEMPERATURE,
        "top_p": _TOP_P,
        "top_k": _TOP_K,
    }


def _eh_transitorio(exc: BaseException) -> bool:
    """Erros para os quais vale a pena tentar de novo."""
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code >= 500 or exc.code == 429
    if isinstance(exc, urllib.error.URLError):
        return True  # falha de rede/conexão
    return False


def _extrair_conteudo(corpo) -> str:
    """Extrai o conteúdo da resposta, com mensagem clara se o formato vier errado."""
    try:
        return corpo["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise ValueError(f"resposta inesperada do servidor: {corpo!r}") from exc


def _post_openai(url: str, payload: dict, timeout: float) -> str:
    """Faz o POST OpenAI-compatível e retorna o conteúdo da resposta."""
    dados = json.dumps(payload).encode("utf-8")
    requisicao = urllib.request.Request(
        url,
        data=dados,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(requisicao, timeout=timeout) as resposta:
        corpo = json.loads(resposta.read().decode("utf-8"))
    return _extrair_conteudo(corpo)


def chat_completions(
    endpoint: str,
    system_prompt: str,
    user_prompt: str,
    *,
    model: str = _MODELO_PADRAO,
    max_attempts: int = 3,
    base_delay: float = 1.0,
    timeout: float = _TIMEOUT_PADRAO,
) -> str:
    """Chama o endpoint e retorna o texto da resposta do assistente.

    `endpoint` é a raiz de um servidor OpenAI-compatível (ex.:
    http://localhost:8080). A rota `/v1/chat/completions` é acrescentada.

    Levanta `LLMError` quando todas as tentativas falham; a exceção traz a
    causa original, permitindo que o chamador registre o motivo em `falhou`.
    """
    url = endpoint.rstrip("/") + "/v1/chat/completions"
    payload = _montar_payload(system_prompt, user_prompt, model)

    ultima_falha: Exception | None = None
    tentativas = 0
    for tentativa in range(1, max_attempts + 1):
        tentativas = tentativa
        try:
            return _post_openai(url, payload, timeout)
        except Exception as exc:
            ultima_falha = exc
            if tentativa < max_attempts and _eh_transitorio(exc):
                time.sleep(base_delay * (2 ** (tentativa - 1)))
                continue
            break

    raise LLMError(
        f"Falha ao chamar o LLM após {tentativas} tentativa(s): {ultima_falha}"
    ) from ultima_falha