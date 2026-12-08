"""Cassandra real: idempotência, ordem de eventos (USING TIMESTAMP), consultas query-first."""
import uuid
from datetime import date, datetime, timedelta, timezone

from tests.conftest import uid

MOT = "97cass" + uuid.uuid4().hex[:4]


def _ev(cid, tipo, status, quando, passageiros=(), saida=None, campus="ceub_taguatinga", evento_id=None):
    saida = saida or datetime(2026, 11, 10, 10, 15, tzinfo=timezone.utc)  # 07:15 em Brasília
    return {"evento_id": evento_id or str(uuid.uuid4()), "tipo": tipo, "corrida_id": cid,
            "ts_us": int(quando.timestamp() * 1e6), "ocorrido_em": quando.isoformat(), "ator_id": MOT,
            "status_anterior": "", "status_novo": status, "passageiros": list(passageiros),
            "corrida": {"id": cid, "motorista_id": MOT, "origem": "aguas_claras", "destino": campus,
                        "rota": f"aguas_claras-{campus}", "campus": campus, "horario_saida_ts": saida.timestamp(),
                        "vagas_total": 3, "vagas_disponiveis": 3 - len(passageiros), "status": status}}


def test_evento_reentregue_nao_duplica(ctx):
    cid = uid()
    ev = _ev(cid, "corrida_criada", "aguardando", datetime.now(timezone.utc))
    ctx.cass.aplicar_evento(ev)
    ctx.cass.aplicar_evento(ev)  # duplicata (at-least-once)
    hist = ctx.cass.eventos_corrida(cid)
    assert len(hist["eventos"]) == 1
    assert len([h for h in ctx.cass.historico_motorista(MOT, 100) if h["corrida_id"] == cid]) == 1


def test_evento_antigo_fora_de_ordem_nao_regride_status(ctx):
    cid = uid()
    t0 = datetime.now(timezone.utc)
    criado = _ev(cid, "corrida_criada", "aguardando", t0)
    concluido = _ev(cid, "status_alterado", "concluida", t0 + timedelta(minutes=30), ["p1"])
    ctx.cass.aplicar_evento(concluido)  # chega primeiro
    ctx.cass.aplicar_evento(criado)     # chega atrasado (reentrega)
    hist = ctx.cass.eventos_corrida(cid)
    assert hist["snapshot"]["status_atual"] == "concluida"
    linha = [h for h in ctx.cass.historico_motorista(MOT, 100) if h["corrida_id"] == cid][0]
    assert linha["status"] == "concluida" and linha["passageiros"] == ["p1"]
    # linha do tempo ordenada pelo instante em que os eventos ocorreram
    assert [e["tipo"] for e in hist["eventos"]] == ["corrida_criada", "status_alterado"]


def test_historico_do_motorista_vem_ordenado_desc(ctx):
    base = datetime(2026, 11, 1, 10, 0, tzinfo=timezone.utc)
    for i in range(3):
        ctx.cass.aplicar_evento(_ev(uid(), "corrida_criada", "aguardando", base, saida=base + timedelta(days=i)))
    datas = [h["data_corrida"] for h in ctx.cass.historico_motorista(MOT, 100)]
    assert datas == sorted(datas, reverse=True)


def test_volume_por_campus_e_hora_com_group_by(ctx):
    campus = "ceub_taguatinga"
    dia = date(2026, 11, 20)
    antes = {x["hora"]: x["corridas"] for x in ctx.cass.volume_por_hora(campus, dia)}
    saida7 = datetime(2026, 11, 20, 10, 5, tzinfo=timezone.utc)   # 07:05 local
    saida18 = datetime(2026, 11, 20, 21, 30, tzinfo=timezone.utc)  # 18:30 local
    for saida in (saida7, saida7, saida18):
        ctx.cass.aplicar_evento(_ev(uid(), "vaga_solicitada", "aguardando", datetime.now(timezone.utc),
                                    ["p1", "p2"], saida=saida, campus=campus))
    depois = {x["hora"]: x for x in ctx.cass.volume_por_hora(campus, dia)}
    assert depois[7]["corridas"] - antes.get(7, 0) == 2
    assert depois[18]["corridas"] - antes.get(18, 0) == 1
    periodo = ctx.cass.volume_periodo(campus, dia, dia)
    assert periodo["particoes_lidas"] == 1 and periodo["total_corridas"] >= 3


def test_consultas_nao_usam_allow_filtering():
    import pathlib
    src = pathlib.Path("app/repositories/cassandra_repo.py").read_text()
    assert "ALLOW FILTERING" not in src.upper()
