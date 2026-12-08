"""Tradução da fila em batches de 50 (ticket 03).

Uma string por chamada ao LLM (contexto mínimo), com checkpoint por string:
cada job é commitado individualmente, então matar o processo e rodar de novo
retoma exatamente das strings não concluídas.

Strings que falham após os retries viram `falhou` com o erro registrado, sem
bloquear o batch.
"""

import sqlite3

from src.llm import LLMError, chat_completions

# Tamanho de lote acordado no ticket/spec.
BATCH_SIZE = 50

# Prompt de sistema adaptado do antigo pipeline (src/example.config.py): as
# instruções fixas sobre campos especiais, HTML e quebras de linha. No novo
# fluxo o prompt do usuário é a própria string (contexto mínimo).
_SYSTEM_PROMPT = (
    "Seja um tradutor. Traduza o texto do usuário para o português do Brasil, "
    "respondendo apenas com a tradução. Não remova os campos especiais do "
    "texto e não traduza os campos especiais. Um campo especial começa com { "
    "e termina com }. Preserve quebras de linha (\\n) e tags HTML. "
    "Os campos especiais do tipo {{mf|<masculino>|<feminino>}} possuem texto "
    "dentro do campo especial, como por exemplo: {{mf|texto masculino|texto "
    "feminino}}: traduza apenas os textos internos, mantendo a estrutura. "
    "Já os campos especiais do tipo {{q|<campo1>|<campo2>}} não devem ser "
    "traduzidos, incluindo o texto entre eles, como por exemplo "
    "{{q|<valor que nao pode ser traduzido>}}<texto que nao precisa ser "
    "traduzido>{{/q}}. Se houver apenas uma palavra, não traduza. "
    "Tente preservar a mesma quantidade de palavras sem deixar muito "
    "diferente do texto original."
)


def traduzir_fila(
    con: sqlite3.Connection,
    endpoint: str,
    *,
    dedup: bool = False,
    batch_size: int = BATCH_SIZE,
    max_attempts: int = 3,
    base_delay: float = 1.0,
) -> dict:
    """Traduz todos os jobs `pendente` em lotes de `batch_size`.

    Cada job é um trabalho independente: uma string por chamada ao LLM,
    commit individual (checkpoint por string). Falhas após os retries viram
    `falhou` com o erro registrado e não bloqueiam o lote.

    Retorna o resumo `{"traduzidos": n, "falhas": n}`.
    """
    traduzidos = 0
    falhas = 0
    while True:
        lote = con.execute(
            "SELECT id, value FROM jobs WHERE state = 'pendente' "
            "ORDER BY id LIMIT ?",
            (batch_size,),
        ).fetchall()
        if not lote:
            break
        for job_id, value in lote:
            try:
                traducao, chamadas = _traduzir_string(
                    con, endpoint, value,
                    dedup=dedup, max_attempts=max_attempts, base_delay=base_delay,
                )
            except LLMError as exc:
                con.execute(
                    "UPDATE jobs SET state = 'falhou', error = ?, "
                    "attempts = attempts + 1, updated_at = datetime('now') "
                    "WHERE id = ?",
                    (str(exc), job_id),
                )
                con.commit()
                falhas += 1
                continue
            con.execute(
                "UPDATE jobs SET state = 'traduzida', traducao = ?, error = NULL, "
                "attempts = attempts + ?, updated_at = datetime('now') "
                "WHERE id = ?",
                (traducao, chamadas, job_id),
            )
            con.commit()
            traduzidos += 1
    return {"traduzidos": traduzidos, "falhas": falhas}


def _traduzir_string(
    con: sqlite3.Connection,
    endpoint: str,
    value: str,
    *,
    dedup: bool,
    max_attempts: int,
    base_delay: float,
) -> tuple[str, int]:
    """Traduz uma string; retorna (tradução, nº de chamadas ao LLM).

    Com `dedup`, textos idênticos já traduzidos são reaproveitados sem nova
    chamada ao LLM (0 chamadas).
    """
    if dedup:
        existente = con.execute(
            "SELECT traducao FROM jobs "
            "WHERE value = ? AND state IN ('traduzida', 'revisada') "
            "AND traducao IS NOT NULL LIMIT 1",
            (value,),
        ).fetchone()
        if existente is not None:
            return existente[0], 0
    traducao = chat_completions(
        endpoint, _SYSTEM_PROMPT, value,
        max_attempts=max_attempts, base_delay=base_delay,
    )
    return traducao, 1