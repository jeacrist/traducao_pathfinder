"""Testes diretos do validador regex (seam secundária combinada na spec).

O validador compara a estrutura do texto traduzido com a do original:
campos especiais (`{}`, `{{mf|...}}`, `{{q|...}}`), tags HTML e quebras de
linha literais (`\\n`). É função pura: não toca banco nem rede.
"""

from src.validacao import validar


def test_traducao_correta_com_campo_preservado_passa():
    assert validar("Deal {0} damage", "Cause {0} de dano") == []


def test_traducao_com_tags_html_e_quebra_literal_preservadas_passa():
    assert validar(
        "Inflict <color=red>damage</color>\\n",
        "Inflija <color=red>dano</color>\\n",
    ) == []


def test_campo_especial_perdido_e_problema():
    assert validar("Deal {0} damage", "Cause dano") != []


def test_campo_especial_alterado_e_problema():
    assert validar("Deal {0} damage", "Cause {1} de dano") != []


def test_dois_campos_iguais_no_original_nao_passam_com_um_so_na_traducao():
    assert validar("{0} e {0}", "{0} e um") != []


def test_quebra_de_linha_literal_perdida_e_problema():
    assert validar("a\\nb", "a\\nb") == []
    assert validar("a\\nb", "a b") != []


def test_tag_html_perdida_e_problema():
    assert validar("<b>hit</b>", "acerto") != []


def test_mf_mante_a_quantidade_mas_o_texto_interno_pode_ser_traduzido():
    assert validar(
        "You are {{mf|strong|strong}}",
        "Você é {{mf|forte|forte}}",
    ) == []
    assert validar("You are {{mf|strong|strong}}", "Você é forte") != []


def test_q_nao_pode_ser_traduzido():
    assert validar("Use {{q|item}} now", "Use {{q|item}} agora") == []
    assert validar("Use {{q|item}} now", "Use {{q|outro}} agora") != []