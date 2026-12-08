"""Regex validator for the translation structure (ticket 04).

Compares the structure of the translated text against the original: special
fields (`{0}`, `{{mf|...}}`, `{{q|...}}` and the like), HTML tags and literal
line breaks (`\\n`). It is a pure function (no database, no network): it
receives both texts and returns the list of problems; an empty list means the
structure was preserved.

Rules per field type:
    `{...}`         exact multiset (e.g.: `{0}`);
    `{{mf|...}}`    only the count matters — the inner text is translated;
    `{{q|...}}`     exact multiset — nothing inside may be translated;
    `{{...}}`       rest is an exact multiset (e.g.: `{{/q}}`);
    `<tag>`         exact multiset of HTML tags;
    `\\n` literal   equal count.
"""

import re
from collections import Counter

_DOUBLE_FIELD = re.compile(r"\{\{.*?\}\}")
_SINGLE_FIELD = re.compile(r"\{[^{}]*\}")
_HTML_TAG = re.compile(r"<[^>]+>")


def validate(original: str, text: str) -> list[str]:
    """Compares the structure of `text` (translation) against `original`.

    Returns the list of structure problems found; an empty list means the
    translation can go through.
    """
    problems: list[str] = []
    _compare_double_fields(original, text, problems)

    # `{...}` fields: with the `{{...}}` groups removed, what is left has no
    # residual double braces and the simple pattern is safe.
    _compare_collections(
        _SINGLE_FIELD.findall(_remove_double_fields(original)),
        _SINGLE_FIELD.findall(_remove_double_fields(text)),
        "campo especial",
        problems,
    )
    _compare_collections(
        _HTML_TAG.findall(original),
        _HTML_TAG.findall(text),
        "tag HTML",
        problems,
    )
    if original.count("\\n") != text.count("\\n"):
        problems.append("quebra de linha \\n com contagem diferente")
    return problems


def _compare_double_fields(original: str, text: str, problems: list[str]) -> None:
    original_groups = _DOUBLE_FIELD.findall(original)
    text_groups = _DOUBLE_FIELD.findall(text)

    # `{{mf|...}}`: only the count matters (the inner text is translated).
    mf_count_original = sum(1 for g in original_groups if _field_type(g) == "mf")
    mf_count_text = sum(1 for g in text_groups if _field_type(g) == "mf")
    if mf_count_original != mf_count_text:
        problems.append(
            f"campos {{{{mf|...}}}}: {mf_count_original} no original, "
            f"{mf_count_text} na tradução"
        )

    # `{{q|...}}` and other `{{...}}`: exact multiset, nothing may change.
    _compare_collections(
        [g for g in original_groups if _field_type(g) != "mf"],
        [g for g in text_groups if _field_type(g) != "mf"],
        "campo especial {{...}}",
        problems,
    )


def _field_type(double_field: str) -> str:
    """Classifies a `{{...}}` field: 'mf', 'q' or 'other'."""
    content = double_field[2:-2]
    if content.startswith("mf|"):
        return "mf"
    if content.startswith("q|"):
        return "q"
    return "outro"


def _remove_double_fields(text: str) -> str:
    return _DOUBLE_FIELD.sub("", text)


def _compare_collections(
    original: list[str],
    text: list[str],
    label: str,
    problems: list[str],
) -> None:
    """Compares two collections as a multiset, recording missing and extra items."""
    missing = Counter(original) - Counter(text)
    extra = Counter(text) - Counter(original)
    for item in sorted(missing):
        problems.append(f"{label} {item} ausente na tradução")
    for item in sorted(extra):
        problems.append(f"{label} {item} não esperado na tradução")