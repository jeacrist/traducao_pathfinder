"""Revisão das traduções em batches de 50 (ticket 04).

Para cada string `traduzida`, o revisor recebe o original + a tradução e
devolve a versão final: se igual à tradução recebida, o job passa sem
alteração; se diferente, é a correção automática do revisor (sentido errado,
inglês residante, palavras inventadas, campos quebrados). A saída passa pela
validação regex contra o original antes de ser gravada; o que quebra o
formato é rejeitado e, esgotadas as tentativas, o job vira `falhou` com o
motivo — sem bloquear o lote.

Checkpoint por string, como na tradução: cada job é commitado individualmente.
"""

import sqlite3
import time

from src.llm import LLMError, chat_completions
from src.validacao import validar

# Tamanho de lote acordado no ticket/spec (o mesmo da tradução).
BATCH_SIZE = 50

# Prompt de sistema do revisor: foca nos pontos de dor acordados (sentido
# errado, saída em inglês, palavras inventadas, campos especiais quebrados) e
# proíbe comentários — a resposta é só o texto final.
_SYSTEM_PROMPT = (
    "Seja um revisor de traduções. Você recebe o texto original em inglês e a "
    "tradução proposta para o português do Brasil. Corrija a tradução atacando "
    "os problemas conhecidos: sentido errado, texto que ficou em inglês, "
    "palavras inventadas e campos especiais quebrados. Se a tradução estiver "
    "correta, responda exatamente com a tradução recebida. Responda apenas com "
    "o texto final, sem comentários nem explicações. Preserve a estrutura do "
    "original: campos especiais ({}, {{mf|...}}, {{q|...}}), tags HTML e "
    "quebras de linha (\\n); o conteúdo de {{q|...}} não pode ser traduzido."
)


class RejeitadaPelaValidacao(Exception):
    """Saída do revisor que quebra a estrutura do original após retries."""


def revisar_fila(
    con: sqlite3.Connection,
    endpoint: str,
    *,
    batch_size: int = BATCH_SIZE,
    max_attempts: int = 3,
    base_delay: float = 1.0,
) -> dict:
    """Revisa todos os jobs `traduzida` em lotes de `batch_size`.

    Cada job é commitado individualmente (checkpoint por string). Falhas
    (LLM ou validação esgotada) viram `falhou` com o erro registrado e não
    bloqueiam o lote.

    Retorna o resumo `{"passou": n, "corrigida": n, "falhas": n,
    "irrecuperaveis": [(key, value), ...]}` — a base do relatório de revisão.
    """
    passou = 0
    corrigida = 0
    falhas = 0
    irrecuperaveis: list[tuple[str, str]] = []
    while True:
        lote = con.execute(
            "SELECT id, key, value, traducao FROM jobs "
            "WHERE state = 'traduzida' AND traducao IS NOT NULL "
            "ORDER BY id LIMIT ?",
            (batch_size,),
        ).fetchall()
        if not lote:
            break
        for job_id, chave, value, traducao in lote:
            try:
                revisado = _revisar_string(
                    endpoint, value, traducao,
                    max_attempts=max_attempts, base_delay=base_delay,
                )
            except (LLMError, RejeitadaPelaValidacao) as exc:
                con.execute(
                    "UPDATE jobs SET state = 'falhou', error = ?, "
                    "attempts = attempts + 1, updated_at = datetime('now') "
                    "WHERE id = ?",
                    (str(exc), job_id),
                )
                con.commit()
                falhas += 1
                irrecuperaveis.append((chave, value))
                continue
            if revisado == traducao:
                passou += 1
            else:
                corrigida += 1
            con.execute(
                "UPDATE jobs SET state = 'revisada', traducao = ?, error = NULL, "
                "attempts = attempts + 1, updated_at = datetime('now') "
                "WHERE id = ?",
                (revisado, job_id),
            )
            con.commit()
    return {
        "passou": passou,
        "corrigida": corrigida,
        "falhas": falhas,
        "irrecuperaveis": irrecuperaveis,
    }


def _revisar_string(
    endpoint: str,
    original: str,
    traducao: str,
    *,
    max_attempts: int,
    base_delay: float,
) -> str:
    """Pede ao revisor a versão final; valida a saída antes de devolver.

    Saída que quebra a estrutura do original é rejeitada e o revisor é
    chamado de novo, com backoff; esgotadas as tentativas, levanta
    `RejeitadaPelaValidacao` para o chamador marcar o job como `falhou`.
    """
    user_prompt = (
        "Revise a tradução abaixo comparando com o original.\n\n"
        f"Original:\n{original}\n\n"
        f"Tradução atual:\n{traducao}"
    )
    ultimo_problema = ""
    for tentativa in range(1, max_attempts + 1):
        revisado = chat_completions(
            endpoint, _SYSTEM_PROMPT, user_prompt,
            max_attempts=max_attempts, base_delay=base_delay,
        )
        problemas = validar(original, revisado)
        if not problemas:
            return revisado
        ultimo_problema = "; ".join(problemas)
        if tentativa < max_attempts:
            time.sleep(base_delay * 2 ** (tentativa - 1))
    raise RejeitadaPelaValidacao(
        f"saída do revisor rejeitada após {max_attempts} tentativa(s): "
        f"{ultimo_problema}"
    )