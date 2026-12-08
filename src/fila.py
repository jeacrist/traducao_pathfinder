"""Fila de jobs de tradução em SQLite.

Cada string do arquivo de entrada vira um job com estado inicial `pendente`.
Estados possíveis: pendente → traduzida → revisada, ou falhou após retries.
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


def conectar(caminho: str | Path) -> sqlite3.Connection:
    """Abre (criando se necessário) o banco da fila."""
    con = sqlite3.connect(caminho)
    con.executescript(_SCHEMA)
    # Migração idempotente para bancos criados antes da coluna `traducao`
    # (CREATE TABLE IF NOT EXISTS não adiciona colunas em tabelas existentes).
    colunas = {row[1] for row in con.execute("PRAGMA table_info(jobs)")}
    if "traducao" not in colunas:
        con.execute("ALTER TABLE jobs ADD COLUMN traducao TEXT")
        con.commit()
    return con


def carregar_strings(caminho: str | Path) -> list[dict]:
    """Lê o arquivo de entrada (formato enGB.json) e retorna a lista de strings."""
    with open(caminho, encoding="utf-8") as f:
        dados = json.load(f)
    return dados["strings"] if isinstance(dados, dict) else dados


def ingestar(caminho_db: str | Path, caminho_entrada: str | Path) -> int:
    """Insere o arquivo de entrada na fila. Retorna o total de jobs.

    Idempotente por `Key`: rodar duas vezes não duplica jobs.
    """
    strings = carregar_strings(caminho_entrada)
    # Extrai os pares ANTES de abrir o banco: entrada malformada não deve
    # deixar banco órfão para trás (revisão do ticket 01).
    pares = [(s["Key"], s["Value"]) for s in strings]
    con = conectar(caminho_db)
    try:
        con.executemany(
            "INSERT OR IGNORE INTO jobs (key, value) VALUES (?, ?)",
            pares,
        )
        con.commit()
        total = con.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
    finally:
        con.close()
    return total