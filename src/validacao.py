"""Validador regex da estrutura das traduções (ticket 04).

Compara a estrutura do texto traduzido com a do original: campos especiais
(`{0}`, `{{mf|...}}`, `{{q|...}}` e afins), tags HTML e quebras de linha
literais (`\\n`). É função pura (sem banco, sem rede): recebe os dois textos
e devolve a lista de problemas; lista vazia significa estrutura preservada.

Regras por tipo de campo:
    `{...}`         multiset exato (ex.: `{0}`);
    `{{mf|...}}`    só a quantidade importa — o texto interno é traduzido;
    `{{q|...}}`     multiset exato — nada dentro pode ser traduzido;
    `{{...}}` resto multiset exato (ex.: `{{/q}}`);
    `<tag>`         multiset exato de tags HTML;
    `\\n` literal   contagem igual.
"""

import re
from collections import Counter

_CAMPO_DUPLA = re.compile(r"\{\{.*?\}\}")
_CAMPO_SIMPLES = re.compile(r"\{[^{}]*\}")
_TAG_HTML = re.compile(r"<[^>]+>")


def validar(original: str, texto: str) -> list[str]:
    """Compara a estrutura de `texto` (tradução) com a de `original`.

    Retorna a lista de problemas de estrutura encontrados; lista vazia
    significa que a tradução pode seguir.
    """
    problemas: list[str] = []
    _comparar_campos_duplos(original, texto, problemas)

    # Campos `{...}`: com os grupos `{{...}}` removidos, o que sobra não tem
    # chaves duplas residuais e o padrão simples é seguro.
    _comparar_colecoes(
        _CAMPO_SIMPLES.findall(_remover_campos_duplos(original)),
        _CAMPO_SIMPLES.findall(_remover_campos_duplos(texto)),
        "campo especial",
        problemas,
    )
    _comparar_colecoes(
        _TAG_HTML.findall(original),
        _TAG_HTML.findall(texto),
        "tag HTML",
        problemas,
    )
    if original.count("\\n") != texto.count("\\n"):
        problemas.append("quebra de linha \\n com contagem diferente")
    return problemas


def _comparar_campos_duplos(original: str, texto: str, problemas: list[str]) -> None:
    grupos_original = _CAMPO_DUPLA.findall(original)
    grupos_texto = _CAMPO_DUPLA.findall(texto)

    # `{{mf|...}}`: apenas a quantidade importa (o texto interno é traduzido).
    qtd_mf_original = sum(1 for g in grupos_original if _tipo(g) == "mf")
    qtd_mf_texto = sum(1 for g in grupos_texto if _tipo(g) == "mf")
    if qtd_mf_original != qtd_mf_texto:
        problemas.append(
            f"campos {{{{mf|...}}}}: {qtd_mf_original} no original, "
            f"{qtd_mf_texto} na tradução"
        )

    # `{{q|...}}` e demais `{{...}}`: multiset exato, nada pode mudar.
    _comparar_colecoes(
        [g for g in grupos_original if _tipo(g) != "mf"],
        [g for g in grupos_texto if _tipo(g) != "mf"],
        "campo especial {{...}}",
        problemas,
    )


def _tipo(campo_duplo: str) -> str:
    """Classifica um campo `{{...}}`: 'mf', 'q' ou 'outro'."""
    conteudo = campo_duplo[2:-2]
    if conteudo.startswith("mf|"):
        return "mf"
    if conteudo.startswith("q|"):
        return "q"
    return "outro"


def _remover_campos_duplos(texto: str) -> str:
    return _CAMPO_DUPLA.sub("", texto)


def _comparar_colecoes(
    original: list[str],
    texto: list[str],
    rotulo: str,
    problemas: list[str],
) -> None:
    """Compara duas coleções como multiset, registrando faltas e sobras."""
    faltando = Counter(original) - Counter(texto)
    sobrando = Counter(texto) - Counter(original)
    for item in sorted(faltando):
        problemas.append(f"{rotulo} {item} ausente na tradução")
    for item in sorted(sobrando):
        problemas.append(f"{rotulo} {item} não esperado na tradução")