"""Translation job queue in SQLite.

Each string from the input file becomes a job with initial state `pendente`.
Possible states: pendente → traduzida → revisada, or falhou after retries.
"""

import json
import sqlite3
from pathlib import Path

_SCHEMA = """\
CREATE TABLE IF NOT EXISTS jobs (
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


def connect(path: str | Path) -> sqlite3.Connection:
    """Open the queue database (creating it if needed)."""
    con = sqlite3.connect(path)
    con.executescript(_SCHEMA)
    # Idempotent migration for databases created before the `traducao`
    # column (CREATE TABLE IF NOT EXISTS does not add columns to existing
    # tables).
    columns = {row[1] for row in con.execute("PRAGMA table_info(jobs)")}
    if "traducao" not in columns:
        con.execute("ALTER TABLE jobs ADD COLUMN traducao TEXT")
        con.commit()
    return con


def load_strings(path: str | Path) -> list[dict]:
    """Read the input file (enGB.json format) and return the string list."""
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    return data["strings"] if isinstance(data, dict) else data


def ingest(db_path: str | Path, input_path: str | Path) -> int:
    """Insert the input file into the queue. Returns the total job count.

    Idempotent by `Key`: running twice does not duplicate jobs.
    """
    strings = load_strings(input_path)
    # Extract the pairs BEFORE opening the database: malformed input must
    # not leave an orphan database behind (ticket 01 review).
    pairs = [(s["Key"], s["Value"]) for s in strings]
    con = connect(db_path)
    try:
        con.executemany(
            "INSERT OR IGNORE INTO jobs (key, value) VALUES (?, ?)",
            pairs,
        )
        con.commit()
        total = con.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
    finally:
        con.close()
    return total
