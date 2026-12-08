"""LLM client for OpenAI-compatible endpoints (/v1/chat/completions).

Uses only the stdlib (urllib.request). Sends the system prompt + user prompt
with the sampling agreed for the local model (temperature 1.0, top_p 0.95,
top_k 20; `top_k` goes as an extra field in the body — llama.cpp accepts it).

Calls are repeated with exponential backoff while the error is transient
(HTTP 5xx/429 or network failure). Once attempts are exhausted, raises
`LLMError` with the message, so the caller can mark the job as `falhou`.
"""

import json
import logging
import time
import urllib.error
import urllib.request

logger = logging.getLogger(__name__)

# Sampling agreed for the local model (Qwen4-35B-A3B-UD-IQ3_XXS).
_TEMPERATURE = 1.0
_TOP_P = 0.95
_TOP_K = 20

# Model used in calls: the alias registered in the llama-server (--alias).
_DEFAULT_MODEL = "qwen4-35b-a3b"

_DEFAULT_TIMEOUT = 120.0


class LLMError(Exception):
    """Failure calling the LLM after all attempts were exhausted."""


def _build_payload(system_prompt: str, user_prompt: str, model: str) -> dict:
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


def _is_transient(exc: BaseException) -> bool:
    """Errors for which it is worth trying again."""
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code >= 500 or exc.code == 429
    if isinstance(exc, urllib.error.URLError):
        return True  # network/connection failure
    return False


def _extract_content(body) -> str:
    """Extracts the content from the response, with a clear message if the format is wrong."""
    try:
        return body["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise ValueError(f"resposta inesperada do servidor: {body!r}") from exc


def _post_openai(url: str, payload: dict, timeout: float) -> str:
    """Performs the OpenAI-compatible POST and returns the response content."""
    data = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        body = json.loads(response.read().decode("utf-8"))
    return _extract_content(body)


def chat_completions(
    endpoint: str,
    system_prompt: str,
    user_prompt: str,
    *,
    model: str = _DEFAULT_MODEL,
    max_attempts: int = 3,
    base_delay: float = 1.0,
    timeout: float = _DEFAULT_TIMEOUT,
) -> str:
    """Calls the endpoint and returns the assistant's response text.

    `endpoint` is the root of an OpenAI-compatible server (e.g.:
    http://localhost:8080). The `/v1/chat/completions` route is appended.

    Raises `LLMError` when all attempts fail; the exception carries the
    original cause, letting the caller record the reason in `falhou`.
    """
    url = endpoint.rstrip("/") + "/v1/chat/completions"
    payload = _build_payload(system_prompt, user_prompt, model)

    last_failure: Exception | None = None
    attempts = 0
    for attempt in range(1, max_attempts + 1):
        attempts = attempt
        try:
            response = _post_openai(url, payload, timeout)
        except Exception as exc:
            last_failure = exc
            if attempt < max_attempts and _is_transient(exc):
                delay = base_delay * (2 ** (attempt - 1))
                logger.warning(
                    "LLM: erro transitório (tentativa %d/%d), repetindo em %.1fs: %s",
                    attempt, max_attempts, delay, exc,
                )
                time.sleep(delay)
                continue
            break
        else:
            logger.debug(
                "LLM: resposta recebida (%d caractere(s)).", len(response)
            )
            return response

    raise LLMError(
        f"Falha ao chamar o LLM após {attempts} tentativa(s): {last_failure}"
    ) from last_failure