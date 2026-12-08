"""Direct tests for the regex validator (secondary seam combined in the spec).

The validator compares the structure of the translated text against the
original: special fields (`{}`, `{{mf|...}}`, `{{q|...}}`), HTML tags and
literal line breaks (`\\n`). It is a pure function: no database, no network.
"""

from src.validation import validate


def test_correct_translation_with_preserved_field_passes():
    assert validate("Deal {0} damage", "Cause {0} de dano") == []


def test_translation_with_preserved_html_tags_and_literal_break_passes():
    assert validate(
        "Inflict <color=red>damage</color>\\n",
        "Inflija <color=red>dano</color>\\n",
    ) == []


def test_lost_special_field_is_a_problem():
    assert validate("Deal {0} damage", "Cause dano") != []


def test_changed_special_field_is_a_problem():
    assert validate("Deal {0} damage", "Cause {1} de dano") != []


def test_two_same_fields_in_original_do_not_pass_with_only_one_in_translation():
    assert validate("{0} e {0}", "{0} e um") != []


def test_lost_literal_line_break_is_a_problem():
    assert validate("a\\nb", "a b") != []


def test_lost_html_tag_is_a_problem():
    assert validate("<b>hit</b>", "acerto") != []


def test_mf_field_only_requires_matching_count():
    # {{mf|...}} has its inner text translated: only the field count matters.
    assert validate("Use {{mf|strong|strong}} now", "Use {{mf|forte|forte}} agora") == []
    # A single {{mf|...}} lost in translation is a problem.
    assert validate("You are {{mf|strong|strong}}", "Você é forte") != []


def test_q_field_is_never_translated():
    # {{q|...}} must be preserved exactly.
    assert validate("Use {{q|item}} now", "Use {{q|item}} agora") == []
    assert validate("Use {{q|item}} now", "Use {{q|outro}} agora") != []