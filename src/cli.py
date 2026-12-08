"""CLI do pipeline de tradução PT-BR.

Subcomandos:
    ingest    lê o arquivo de entrada e monta a fila no SQLite
    serve     sobe o llama-server local (ou aceita um endpoint existente)
    translate traduz a fila em batches de 50
    review    revisa as traduções (passa ou corrige)
    status    mostra contagens por estado
    export    gera o ptGB.json final
    run       orquestra o fluxo completo (traduz → revisa → confirma)
"""

import argparse
import sys

from src.fila import ingestar


def _cmd_ingest(args: argparse.Namespace) -> int:
    try:
        total = ingestar(args.db, args.input)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"Erro no ingest: {exc}", file=sys.stderr)
        return 1
    print(f"Fila atualizada: {total} jobs.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="traducao",
        description="Pipeline local de tradução PT-BR (Pathfinder: Kingmaker).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_ingest = sub.add_parser("ingest", help="Carrega o arquivo de entrada na fila SQLite.")
    p_ingest.add_argument("--input", default="enGB.json", help="Arquivo de entrada (formato enGB.json).")
    p_ingest.add_argument("--db", default="pipeline.sqlite3", help="Caminho do banco SQLite.")

    p_serve = sub.add_parser("serve", help="Sobe o llama-server com o modelo local.")
    p_serve.add_argument("--port", type=int, default=8080, help="Porta do servidor.")

    p_translate = sub.add_parser("translate", help="Traduz a fila em batches de 50.")
    p_translate.add_argument("--db", default="pipeline.sqlite3", help="Caminho do banco SQLite.")
    p_translate.add_argument("--endpoint", default=None, help="Endpoint OpenAI-compatível já rodando (ex.: http://localhost:8080).")
    p_translate.add_argument("--dedup", action="store_true", help="Traduzir textos idênticos uma única vez.")

    p_review = sub.add_parser("review", help="Revisa as traduções (passa ou corrige).")
    p_review.add_argument("--db", default="pipeline.sqlite3", help="Caminho do banco SQLite.")
    p_review.add_argument("--endpoint", default=None, help="Endpoint OpenAI-compatível já rodando (ex.: http://localhost:8080).")

    p_status = sub.add_parser("status", help="Mostra contagens por estado da fila.")
    p_status.add_argument("--db", default="pipeline.sqlite3", help="Caminho do banco SQLite.")

    p_export = sub.add_parser("export", help="Gera o ptGB.json final a partir do banco.")
    p_export.add_argument("--db", default="pipeline.sqlite3", help="Caminho do banco SQLite.")
    p_export.add_argument("--output", default="ptGB.json", help="Arquivo de saída.")

    p_run = sub.add_parser("run", help="Orquestra o fluxo completo: traduz → revisa → confirma.")
    p_run.add_argument("--db", default="pipeline.sqlite3", help="Caminho do banco SQLite.")
    p_run.add_argument("--endpoint", default=None, help="Endpoint OpenAI-compatível já rodando (ex.: http://localhost:8080).")
    p_run.add_argument("--dedup", action="store_true", help="Traduzir textos idênticos uma única vez.")

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "ingest":
        return _cmd_ingest(args)
    print(f"Comando '{args.command}' ainda não implementado.", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())