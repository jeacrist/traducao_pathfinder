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
import shutil
import subprocess
import sys

from src.fila import conectar, ingestar
from src.revisao import revisar_fila
from src.traduzao import traduzir_fila

# Modelo e flags acordados para o llama-server (ticket 02).
_MODELO = "Qwen4-35B-A3B-UD-IQ3_XXS"
_ALIAS = "qwen4-35b-a3b"


def _cmd_ingest(args: argparse.Namespace) -> int:
    try:
        total = ingestar(args.db, args.input)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"Erro no ingest: {exc}", file=sys.stderr)
        return 1
    print(f"Fila atualizada: {total} jobs.")
    return 0


_ENDPOINT_PADRAO = "http://localhost:8080"  # mesma porta do subcomando serve


def _cmd_translate(args: argparse.Namespace) -> int:
    con = conectar(args.db)
    try:
        resumo = traduzir_fila(
            con, args.endpoint or _ENDPOINT_PADRAO, dedup=args.dedup
        )
    finally:
        con.close()
    print(
        f"Tradução concluída: {resumo['traduzidos']} traduzida(s), "
        f"{resumo['falhas']} falha(s)."
    )
    return 0


def _cmd_review(args: argparse.Namespace) -> int:
    con = conectar(args.db)
    try:
        resumo = revisar_fila(con, args.endpoint or _ENDPOINT_PADRAO)
    finally:
        con.close()
    print(
        f"Revisão concluída: {resumo['passou']} passou, "
        f"{resumo['corrigida']} corrigida, {resumo['falhas']} falha(s)."
    )
    for chave, valor in resumo["irrecuperaveis"]:
        print(f"  Falhou [{chave}]: {valor}")
    return 0


def construir_argv_serve(porta: int) -> list[str]:
    """Monta o argv do llama-server com o modelo e as flags acordadas.

    Função pura: apenas devolve a lista de argumentos, sem executar nada.
    """
    return [
        "llama-server",
        "-m", _MODELO,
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
        "--port", str(porta),
    ]


def _cmd_serve(args: argparse.Namespace) -> int:
    if shutil.which("llama-server") is None:
        print(
            "llama-server não encontrado no PATH. Instale o llama.cpp ou aponte "
            "os comandos de tradução para um servidor já rodando com --endpoint.",
            file=sys.stderr,
        )
        return 1
    argv = construir_argv_serve(args.port)
    try:
        resultado = subprocess.run(argv)
    except OSError as exc:
        print(f"Erro ao executar o llama-server: {exc}", file=sys.stderr)
        return 1
    if resultado.returncode != 0:
        print(
            f"llama-server terminou com código {resultado.returncode}.",
            file=sys.stderr,
        )
    return resultado.returncode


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