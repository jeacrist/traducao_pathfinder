"""E2E tests for the `ingest` subcommand of the CLI (seam: end-to-end CLI).

The SQLite database produced by the CLI is the observable artifact of the queue.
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


def test_ingest_creates_queue_with_one_row_per_string(tmp_path):
    db = tmp_path / "fila.sqlite3"
    assert main(["ingest", "--input", str(FIXTURE), "--db", str(db)]) == 0

    expected = json.loads(FIXTURE.read_text(encoding="utf-8"))["strings"]
    rows = _rows(db)

    # One row per string in the file, all `pendente`.
    assert len(rows) == len(expected)
    assert all(state == "pendente" for _, _, state, _, _ in rows)
    assert [key for key, *_ in rows] == [s["Key"] for s in expected]

    # Strings with the same `Value` stay as separate jobs (dedup is ticket 03).
    assert rows[0][1] == rows[2][1] == "Damage bonus"

    # Retry/error fields exist and start zeroed/empty.
    assert all(attempts == 0 and error is None for _, _, _, attempts, error in rows)


def test_ingest_is_idempotent_and_does_not_duplicate_jobs(tmp_path):
    db = tmp_path / "fila.sqlite3"
    main(["ingest", "--input", str(FIXTURE), "--db", str(db)])
    before = _rows(db)

    main(["ingest", "--input", str(FIXTURE), "--db", str(db)])

    assert _rows(db) == before


def test_schema_accepts_only_the_defined_states(tmp_path):
    db = tmp_path / "fila.sqlite3"
    main(["ingest", "--input", str(FIXTURE), "--db", str(db)])

    con = sqlite3.connect(db)
    try:
        for state in ("traduzida", "revisada", "falhou"):
            con.execute("UPDATE jobs SET state = ? WHERE id = 1", (state,))
            assert con.execute("SELECT state FROM jobs WHERE id = 1").fetchone()[0] == state
        con.commit()

        with pytest.raises(sqlite3.IntegrityError):
            con.execute("UPDATE jobs SET state = 'quebrado' WHERE id = 1")
    finally:
        con.close()


def test_ingest_missing_file_fails_without_creating_db(tmp_path, capsys):
    db = tmp_path / "fila.sqlite3"

    assert main(["ingest", "--input", str(tmp_path / "nao-existe.json"), "--db", str(db)]) == 1
    assert not db.exists()
    assert "nao-existe.json" in capsys.readouterr().err


def test_ingest_malformed_item_fails_without_creating_db(tmp_path):
    db = tmp_path / "fila.sqlite3"
    input_path = tmp_path / "malformado.json"
    input_path.write_text(
        json.dumps({"strings": [{"Value": "texto sem Key"}]}), encoding="utf-8"
    )

    assert main(["ingest", "--input", str(input_path), "--db", str(db)]) == 1
    assert not db.exists()