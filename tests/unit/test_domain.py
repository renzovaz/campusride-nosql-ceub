"""Regras de negócio puras — não acessam banco."""
from datetime import date, datetime, timedelta, timezone

import pytest

from app import domain as d


def test_fluxo_principal_de_status_e_permitido():
    d.validar_transicao("aguardando", "em_andamento")
    d.validar_transicao("em_andamento", "concluida")
    d.validar_transicao("aguardando", "cancelada")


@pytest.mark.parametrize("atual,novo", [
    ("aguardando", "concluida"),       # não pode pular "em andamento"
    ("em_andamento", "aguardando"),    # não volta
    ("em_andamento", "cancelada"),     # só cancela antes de iniciar
    ("concluida", "em_andamento"),     # status final
    ("expirada", "em_andamento"),
])
def test_transicoes_invalidas_geram_conflito(atual, novo):
    with pytest.raises(d.Conflict):
        d.validar_transicao(atual, novo)


def test_status_desconhecido():
    with pytest.raises(d.DomainError):
        d.validar_transicao("aguardando", "voando")


def test_rota_e_campus_de_referencia():
    assert d.resolver_rota("asa_norte", "ceub_asa_norte") == ("asa_norte-ceub_asa_norte", "ceub_asa_norte")
    assert d.resolver_rota("ceub_taguatinga", "guara") == ("ceub_taguatinga-guara", "ceub_taguatinga")
    # entre campi: o destino é o campus de referência
    assert d.resolver_rota("ceub_asa_norte", "ceub_taguatinga")[1] == "ceub_taguatinga"


@pytest.mark.parametrize("o,dst", [("asa_norte", "asa_sul"), ("asa_norte", "asa_norte"), ("marte", "ceub_asa_norte")])
def test_rota_invalida(o, dst):
    with pytest.raises(d.DomainError):
        d.resolver_rota(o, dst)


def test_vagas_respeitam_veiculo():
    d.validar_vagas(3, 4)
    with pytest.raises(d.DomainError):
        d.validar_vagas(5, 4)
    with pytest.raises(d.DomainError):
        d.validar_vagas(0, 4)


def test_horario_de_saida():
    agora = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
    assert d.validar_horario_saida(agora + timedelta(hours=1), agora) == agora + timedelta(hours=1)
    with pytest.raises(d.DomainError):
        d.validar_horario_saida(agora - timedelta(hours=2), agora)
    with pytest.raises(d.DomainError):
        d.validar_horario_saida(agora + timedelta(days=8), agora)
    with pytest.raises(d.DomainError):  # sem fuso horário
        d.validar_horario_saida(datetime(2026, 12, 8, 13, 0), agora)


def test_bucket_analitico_usa_fuso_do_campus():
    # 10:30 UTC = 07:30 em Brasília -> partição do dia local, hora 7
    assert d.bucket_analitico(datetime(2026, 12, 8, 10, 30, tzinfo=timezone.utc), "America/Sao_Paulo") == (date(2026, 12, 8), 7)
    # 01:00 UTC do dia 9 ainda é dia 8 em Brasília
    assert d.bucket_analitico(datetime(2026, 12, 9, 1, 0, tzinfo=timezone.utc), "America/Sao_Paulo") == (date(2026, 12, 8), 22)


def test_preferencias():
    assert d.validar_preferencias(["musica", "conversa", "musica"]) == ["conversa", "musica"]
    with pytest.raises(d.DomainError):
        d.validar_preferencias(["conversa", "silencio"])
    with pytest.raises(d.DomainError):
        d.validar_preferencias(["karaoke"])


def test_nota():
    d.validar_nota(5)
    with pytest.raises(d.DomainError):
        d.validar_nota(6)


def test_vizinhancas_referenciam_locais_existentes():
    for a, b in d.VIZINHANCAS:
        assert a in d.LOCAIS and b in d.LOCAIS
