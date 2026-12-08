"""Queue translation in batches of 50 (ticket 03).

One string per LLM call (minimal context), with per-string checkpointing:
each job is committed individually, so killing the process and running again
resumes exactly from the strings that were not completed.

Strings that fail after retries become `falhou` with the error recorded,
without blocking the batch.
"""

import logging
import sqlite3

from src.llm import LLMError, chat_completions

logger = logging.getLogger(__name__)

# Batch size agreed in the ticket/spec.
BATCH_SIZE = 50

# System prompt adapted from the old pipeline's instructions: the fixed
# guidance about special fields, HTML and line breaks. In the new flow the
# user prompt is the string itself (minimal context).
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

# Dedup lookup: identical texts reuse an existing translation without a new
# LLM call. The `jobs_value` index (see src/queue.py) turns this into an
# indexed lookup instead of a full table scan per string. No `traducao IS NOT
# NULL` filter: both states always carry a translation (translate_queue fills
# it when marking `traduzida`), same justification as the review query.
_DEDUP_QUERY = (
    "SELECT traducao FROM jobs "
    "WHERE value = ? AND state IN ('traduzida', 'revisada') LIMIT 1"
)


def translate_queue(
    con: sqlite3.Connection,
    endpoint: str,
    *,
    dedup: bool = False,
    batch_size: int = BATCH_SIZE,
    max_attempts: int = 3,
    base_delay: float = 1.0,
) -> dict:
    """Translate all `pendente` jobs in batches of `batch_size`.

    Each job is independent work: one string per LLM call, individual commit
    (per-string checkpoint). Failures after retries become `falhou` with the
    error recorded and do not block the batch.

    Returns the summary `{"translated": n, "failures": n}`.
    """
    translated = 0
    failures = 0
    while True:
        batch = con.execute(
            "SELECT id, key, value FROM jobs WHERE state = 'pendente' "
            "ORDER BY id LIMIT ?",
            (batch_size,),
        ).fetchall()
        if not batch:
            break
        logger.info("Tradução: lote com %d string(s) pendente(s).", len(batch))
        for job_id, key, value in batch:
            try:
                translation, calls = _translate_string(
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
                failures += 1
                logger.error("Falha ao traduzir [%s]: %s", key, exc)
                continue
            con.execute(
                "UPDATE jobs SET state = 'traduzida', traducao = ?, error = NULL, "
                "attempts = attempts + ?, updated_at = datetime('now') "
                "WHERE id = ?",
                (translation, calls, job_id),
            )
            con.commit()
            translated += 1
            if calls > 0:
                logger.debug("Traduzida [%s] em %d chamada(s).", key, calls)
            else:
                logger.debug("Dedup [%s]: tradução reaproveitada.", key)
    logger.debug(
        "Tradução encerrada: %d traduzida(s), %d falha(s).", translated, failures
    )
    return {"translated": translated, "failures": failures}


def _translate_string(
    con: sqlite3.Connection,
    endpoint: str,
    value: str,
    *,
    dedup: bool,
    max_attempts: int,
    base_delay: float,
) -> tuple[str, int]:
    """Translate one string; return (translation, number of LLM calls).

    With `dedup`, identical texts already translated are reused without a new
    LLM call (0 calls).
    """
    if dedup:
        existing = con.execute(_DEDUP_QUERY, (value,)).fetchone()
        if existing is not None:
            return existing[0], 0
    translation = chat_completions(
        endpoint, _SYSTEM_PROMPT, value,
        max_attempts=max_attempts, base_delay=base_delay,
    )
    return translation, 1
