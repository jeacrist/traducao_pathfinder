"""Queue database tests: indexes and performance pragmas (ticket 06).

They cover the hot-path fixes: the dedup lookup must be an indexed lookup
(not a full table scan per string), the batch queries must use the partial
state indexes, and the connection must apply the WAL/NORMAL pragmas that
make the per-string checkpoint cheap.
"""

import sqlite3

from src.queue import connect
from src.translation import _DEDUP_QUERY


def _plan(con, sql, params=()):
    """EXPLAIN QUERY PLAN lines for `sql`."""
    return [row[-1] for row in con.execute("EXPLAIN QUERY PLAN " + sql, params)]


def test_dedup_lookup_uses_value_index_without_full_scan(tmp_path):
    """The dedup lookup hits the `jobs_value` index, never scans the table.

    Uses the production query itself (`_DEDUP_QUERY`), so the test fails if
    the query and the index ever drift apart.
    """
    db = tmp_path / "fila.sqlite3"
    con = connect(db)
    try:
        con.executemany(
            "INSERT INTO jobs (key, value, state, traducao) VALUES (?, ?, 'traduzida', ?)",
            [(f"job-{i:05d}", f"Texto {i}", f"Tradução {i}") for i in range(2000)],
        )
        con.commit()
        plan = _plan(con, _DEDUP_QUERY, ("Texto 1234",))
    finally:
        con.close()
    # A full table scan would show up as `SCAN jobs`.
    assert not any("SCAN jobs" in line for line in plan)
    assert any("USING INDEX jobs_value" in line for line in plan)


def test_batch_queries_use_partial_state_indexes(tmp_path):
    """The batch queries filter a single state: partial indexes serve them."""
    db = tmp_path / "fila.sqlite3"
    con = connect(db)
    try:
        # Queue mostly drained: pendente/traduzida are the minority.
        states = ["revisada"] * 8 + ["pendente", "traduzida"]
        con.executemany(
            "INSERT INTO jobs (key, value, state) VALUES (?, ?, ?)",
            [(f"job-{i:05d}", f"Texto {i}", states[i % 10]) for i in range(500)],
        )
        con.commit()
        translate_plan = _plan(
            con,
            "SELECT id, value FROM jobs WHERE state = 'pendente' ORDER BY id LIMIT 50",
        )
        review_plan = _plan(
            con,
            "SELECT id, key, value, traducao FROM jobs "
            "WHERE state = 'traduzida' ORDER BY id LIMIT 50",
        )
    finally:
        con.close()
    assert any("jobs_pendente" in line for line in translate_plan)
    assert any("jobs_traduzida" in line for line in review_plan)
    assert not any("SCAN jobs" in line for line in translate_plan + review_plan)


def test_connect_creates_indexes_on_existing_database(tmp_path):
    """An old database without indexes gains them when opened (idempotent)."""
    db = tmp_path / "antigo.sqlite3"
    raw = sqlite3.connect(db)
    raw.executescript(
        """
        CREATE TABLE jobs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            key TEXT NOT NULL UNIQUE,
            value TEXT NOT NULL,
            state TEXT NOT NULL DEFAULT 'pendente'
                CHECK (state IN ('pendente', 'traduzida', 'revisada', 'falhou')),
            traducao TEXT,
            attempts INTEGER NOT NULL DEFAULT 0,
            error TEXT,
            updated_at TEXT NOT NULL DEFAULT (datetime('now'))
        );
        """
    )
    raw.commit()
    raw.close()

    con = connect(db)
    try:
        names = {
            row[0]
            for row in con.execute(
                "SELECT name FROM sqlite_master "
                "WHERE type = 'index' AND tbl_name = 'jobs'"
            )
        }
    finally:
        con.close()
    assert {"jobs_value", "jobs_pendente", "jobs_traduzida"} <= names


def test_connect_applies_performance_pragmas(tmp_path):
    """WAL + synchronous=NORMAL: per-string commits without an fsync each.

    The pipeline commits after every string (spec requirement); the default
    journal mode fsyncs every commit, which dominates a 35k-job run.
    """
    db = tmp_path / "fila.sqlite3"
    con = connect(db)
    try:
        assert con.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert con.execute("PRAGMA synchronous").fetchone()[0] == 1  # NORMAL
    finally:
        con.close()