"""Review of the translations in batches of 50 (ticket 04).

For each `traduzida` string, the reviewer receives the original + the
translation and returns the final version: if equal to the received
translation, the job passes unchanged; if different, it is the reviewer's
automatic correction (wrong sense, residual English, invented words, broken
fields). The output goes through regex validation against the original before
being stored; whatever breaks the format is rejected and, once attempts are
exhausted, the job becomes `falhou` with the reason — without blocking the
batch.

Per-string checkpoint, like in translation: each job is committed individually.
"""

import logging
import sqlite3
import time

from src.llm import LLMError, chat_completions
from src.validation import validate

logger = logging.getLogger(__name__)

# Batch size agreed in the ticket/spec (same as in translation).
BATCH_SIZE = 50

# Reviewer system prompt: focuses on the agreed pain points (wrong sense,
# English output, invented words, broken special fields) and forbids
# comments — the answer is only the final text.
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


class ValidationRejection(Exception):
    """Reviewer output that breaks the original's structure after retries."""


def review_queue(
    con: sqlite3.Connection,
    endpoint: str,
    *,
    batch_size: int = BATCH_SIZE,
    max_attempts: int = 3,
    base_delay: float = 1.0,
) -> dict:
    """Review all `traduzida` jobs in batches of `batch_size`.

    Each job is committed individually (per-string checkpoint). Failures
    (LLM or exhausted validation) become `falhou` with the error recorded and
    do not block the batch.

    Returns the summary `{"passed": n, "corrected": n, "failures": n,
    "unrecoverable": [(key, value), ...]}` — the basis of the review report.
    """
    passed = 0
    corrected = 0
    failures = 0
    unrecoverable: list[tuple[str, str]] = []
    while True:
        batch = con.execute(
            "SELECT id, key, value, traducao FROM jobs "
            "WHERE state = 'traduzida' "
            "ORDER BY id LIMIT ?",
            (batch_size,),
        ).fetchall()
        if not batch:
            break
        logger.info("Revisão: lote com %d string(s) traduzida(s).", len(batch))
        for job_id, key, value, translation in batch:
            try:
                reviewed = _review_string(
                    endpoint, value, translation,
                    max_attempts=max_attempts, base_delay=base_delay,
                )
            except (LLMError, ValidationRejection) as exc:
                con.execute(
                    "UPDATE jobs SET state = 'falhou', error = ?, "
                    "attempts = attempts + 1, updated_at = datetime('now') "
                    "WHERE id = ?",
                    (str(exc), job_id),
                )
                con.commit()
                failures += 1
                unrecoverable.append((key, value))
                logger.error("Falha ao revisar [%s]: %s", key, exc)
                continue
            if reviewed == translation:
                passed += 1
                logger.debug("Revisada [%s]: passou sem alteração.", key)
            else:
                corrected += 1
                logger.debug("Revisada [%s]: corrigida pelo revisor.", key)
            con.execute(
                "UPDATE jobs SET state = 'revisada', traducao = ?, error = NULL, "
                "attempts = attempts + 1, updated_at = datetime('now') "
                "WHERE id = ?",
                (reviewed, job_id),
            )
            con.commit()
    logger.debug(
        "Revisão encerrada: %d passou, %d corrigida, %d falha(s).",
        passed, corrected, failures,
    )
    return {
        "passed": passed,
        "corrected": corrected,
        "failures": failures,
        "unrecoverable": unrecoverable,
    }


def _review_string(
    endpoint: str,
    original: str,
    translation: str,
    *,
    max_attempts: int,
    base_delay: float,
) -> str:
    """Ask the reviewer for the final version; validate the output before returning.

    Output that breaks the original's structure is rejected and the reviewer is
    called again, with backoff; once attempts are exhausted, raises
    `ValidationRejection` so the caller marks the job as `falhou`.
    """
    user_prompt = (
        "Revise a tradução abaixo comparando com o original.\n\n"
        f"Original:\n{original}\n\n"
        f"Tradução atual:\n{translation}"
    )
    last_problem = ""
    for attempt in range(1, max_attempts + 1):
        reviewed = chat_completions(
            endpoint, _SYSTEM_PROMPT, user_prompt,
            # One LLM call per validation round: this outer loop already
            # retries validation failures with backoff. Letting the inner
            # call retry too would multiply attempts (3×3 = 9 LLM calls
            # worst case per string — ticket 06).
            max_attempts=1, base_delay=base_delay,
        )
        problems = validate(original, reviewed)
        if not problems:
            return reviewed
        last_problem = "; ".join(problems)
        logger.warning(
            "Validação rejeitada (tentativa %d/%d): %s",
            attempt, max_attempts, last_problem,
        )
        if attempt < max_attempts:
            time.sleep(base_delay * 2 ** (attempt - 1))
    raise ValidationRejection(
        f"saída do revisor rejeitada após {max_attempts} tentativa(s): "
        f"{last_problem}"
    )