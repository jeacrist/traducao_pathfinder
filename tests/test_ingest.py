"""Testes e2e do subcomando `ingest` da CLI (seam: CLI ponta a ponta).

O banco SQLite gerado pela CLI é o artefato observável da fila.
"""

import json
import sqlite3
from pathlib import Path

import pytest

from src.cli import main

FIXTURE = Path(__file__).parent / "fixtures" / "enGB_small.json"


def _rows(db_path: Path) -> list[tuple]:
    con = sqlite3.connect(db_path)
    try:
        return con.execute(
            "SELECT key, value, state, attempts, error FROM jobs ORDER BY id"
        ).fetchall()
    finally:
        con.close()


def test_ingest_cria_fila_com_uma_linha_por_string(tmp_path):
    db = tmp_path / "fila.sqlite3"
    assert main(["ingest", "--input", str(FIXTURE), "--db", str(db)]) == 0

    esperado = json.loads(FIXTURE.read_text(encoding="utf-8"))["strings"]
    rows = _rows(db)

    # Uma linha por string do arquivo, todas `pendente`.
    assert len(rows) == len(esperado)
    assert all(estado == "pendente" for _, _, estado, _, _ in rows)
    assert [key for key, *_ in rows] == [s["Key"] for s in esperado]

    # Strings com mesmo `Value` permanecem como jobs separados (dedup é ticket 03).
    assert rows[0][1] == rows[2][1] == "Damage bonus"

    # Campos de retry/erro existem e começam zerados/vazios.
    assert all(attempts == 0 and error is None for _, _, _, attempts, error in rows)


def test_ingest_idempotente_nao_duplica_jobs(tmp_path):
    db = tmp_path / "fila.sqlite3"
    main(["ingest", "--input", str(FIXTURE), "--db", str(db)])
    antes = _rows(db)

    main(["ingest", "--input", str(FIXTURE), "--db", str(db)])

    assert _rows(db) == antes


def test_schema_aceita_apenas_os_estados_definidos(tmp_path):
    db = tmp_path / "fila.sqlite3"
    main(["ingest", "--input", str(FIXTURE), "--db", str(db)])

    con = sqlite3.connect(db)
    try:
        for estado in ("traduzida", "revisada", "falhou"):
            con.execute("UPDATE jobs SET state = ? WHERE id = 1", (estado,))
            assert con.execute("SELECT state FROM jobs WHERE id = 1").fetchone()[0] == estado
        con.commit()

        with pytest.raises(sqlite3.IntegrityError):
            con.execute("UPDATE jobs SET state = 'quebrado' WHERE id = 1")
    finally:
        con.close()


def test_ingest_arquivo_inexistente_falha_sem_criar_banco(tmp_path, capsys):
    db = tmp_path / "fila.sqlite3"

    assert main(["ingest", "--input", str(tmp_path / "nao-existe.json"), "--db", str(db)]) == 1
    assert not db.exists()
    assert "nao-existe.json" in capsys.readouterr().err


def test_ingest_item_malformado_falha_sem_criar_banco(tmp_path):
    db = tmp_path / "fila.sqlite3"
    entrada = tmp_path / "malformado.json"
    entrada.write_text(
        json.dumps({"strings": [{"Value": "texto sem Key"}]}), encoding="utf-8"
    )

    assert main(["ingest", "--input", str(entrada), "--db", str(db)]) == 1
    assert not db.exists()