"""CLI for the PT-BR translation pipeline.

Subcommands:
    ingest    reads the input file and builds the queue in SQLite
    serve     starts the local llama-server (or accepts an existing endpoint)
    translate translates the queue in batches of 50
    review    reviews the translations (passes or corrects)
    status    shows counts per state
    export    generates the final ptGB.json
    run       orchestrates the full flow (translate → review → confirm)
"""

import argparse
import shutil
import subprocess
import sys

from src.queue import connect, ingest
from src.review import review_queue
from src.translation import translate_queue

# Model and flags agreed for the llama-server (ticket 02).
_MODEL = "Qwen4-35B-A3B-UD-IQ3_XXS"
_ALIAS = "qwen4-35b-a3b"


def _cmd_ingest(args: argparse.Namespace) -> int:
    try:
        total = ingest(args.db, args.input)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"Erro no ingest: {exc}", file=sys.stderr)
        return 1
    print(f"Fila atualizada: {total} jobs.")
    return 0


_DEFAULT_ENDPOINT = "http://localhost:8080"  # same port as the serve subcommand


def _cmd_translate(args: argparse.Namespace) -> int:
    con = connect(args.db)
    try:
        summary = translate_queue(
            con, args.endpoint or _DEFAULT_ENDPOINT, dedup=args.dedup
        )
    finally:
        con.close()
    print(
        f"Tradução concluída: {summary['translated']} traduzida(s), "
        f"{summary['failures']} falha(s)."
    )
    return 0


def _cmd_review(args: argparse.Namespace) -> int:
    con = connect(args.db)
    try:
        summary = review_queue(con, args.endpoint or _DEFAULT_ENDPOINT)
    finally:
        con.close()
    print(
        f"Revisão concluída: {summary['passed']} passou, "
        f"{summary['corrected']} corrigida, {summary['failures']} falha(s)."
    )
    for key, value in summary["unrecoverable"]:
        print(f"  Falhou [{key}]: {value}")
    return 0


def build_serve_argv(port: int) -> list[str]:
    """Builds the llama-server argv with the agreed model and flags.

    Pure function: only returns the argument list, without executing anything.
    """
    return [
        "llama-server",
        "-m", _MODEL,
        "--alias", _ALIAS,
        "--spec-type", "draft-mtp",
        "--spec-draft-n-max", "2",
        "-ngl", "99",
        "-fa", "on",
        "--jinja",
        "-np", "1",
        "-c", "16384",
        "-ctk", "q8_0",
        "-ctv", "q8_0",
        "--load-mode", "mmap",
        "--lazy-mode", "on",
        "--temp", "1.0",
        "--top-p", "0.95",
        "--top-k", "20",
        "--min-p", "0.0",
        "--host", "0.0.0.0",
        "--port", str(port),
    ]


def _cmd_serve(args: argparse.Namespace) -> int:
    if shutil.which("llama-server") is None:
        print(
            "llama-server não encontrado no PATH. Instale o llama.cpp ou aponte "
            "os comandos de tradução para um servidor já rodando com --endpoint.",
            file=sys.stderr,
        )
        return 1
    argv = build_serve_argv(args.port)
    try:
        result = subprocess.run(argv)
    except OSError as exc:
        print(f"Erro ao executar o llama-server: {exc}", file=sys.stderr)
        return 1
    if result.returncode != 0:
        print(
            f"llama-server terminou com código {result.returncode}.",
            file=sys.stderr,
        )
    return result.returncode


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
    if args.command == "serve":
        return _cmd_serve(args)
    if args.command == "translate":
        return _cmd_translate(args)
    if args.command == "review":
        return _cmd_review(args)
    print(f"Comando '{args.command}' ainda não implementado.", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())