"""Redis real: HASH+TTL, GEOSEARCH, Sorted Set, Lua atômico, Stream e expiração."""
import threading
import uuid
from datetime import datetime, timezone

import pytest

from app.domain import Conflict
from app.repositories.redis_repo import K_CARONAS_GEO, K_DISPONIVEIS, STREAM_EVENTOS, k_corrida
from app.services.rides import RideService
from tests.conftest import registrar_corrida, wait_until


def test_corrida_fica_em_hash_com_ttl_e_indices(ctx, make_estudante, make_carona):
    m = make_estudante(motorista=True)
    c = make_carona(m["ra"])
    r = ctx.dbs.redis
    assert r.type(k_corrida(c["id"])) == "hash"
    assert r.hget(k_corrida(c["id"]), "status") == "aguardando"
    assert 0 < r.ttl(k_corrida(c["id"])) <= 30 * 60 + ctx.settings.ttl_corrida_aguardando
    assert r.zscore(K_DISPONIVEIS, c["id"]) is not None
    assert r.geopos(K_CARONAS_GEO, c["id"])[0] is not None
    # evento correspondente entrou no Stream (outbox)
    ultimos = r.xrevrange(STREAM_EVENTOS, count=20)
    assert any(c["id"] in f["evento"] and "corrida_criada" in f["evento"] for _, f in ultimos)


def test_geosearch_respeita_raio(client, make_estudante, make_carona):
    m = make_estudante(motorista=True, bairro="lago_norte")
    # ponto de embarque explícito
    c = make_carona(m["ra"], origem="lago_norte", lat=-15.7301, lon=-47.8502)
    perto = client.get("/caronas/proximas", params={"lat": -15.7310, "lon": -47.8510, "raio_km": 1}).json()
    assert c["id"] in [x["id"] for x in perto["resultados"]]
    assert perto["resultados"][0]["distancia_km"] < 1
    longe = client.get("/caronas/proximas", params={"lat": -15.8390, "lon": -48.0270, "raio_km": 2}).json()
    assert c["id"] not in [x["id"] for x in longe["resultados"]]


def test_motorista_offline_some_da_busca_quando_heartbeat_expira(client, ctx, make_estudante):
    m = make_estudante(motorista=True)
    assert client.put(f"/estudantes/{m['ra']}/localizacao", json={"lat": -15.70, "lon": -47.70}).status_code == 200
    achados = client.get("/motoristas/proximos", params={"lat": -15.7001, "lon": -47.7001, "raio_km": 1}).json()
    assert m["ra"] in [x["motorista_id"] for x in achados["resultados"]]
    ctx.dbs.redis.delete(f"motorista:{m['ra']}:online")  # equivale ao TTL de 300 s expirar
    achados = client.get("/motoristas/proximos", params={"lat": -15.7001, "lon": -47.7001, "raio_km": 1}).json()
    assert m["ra"] not in [x["motorista_id"] for x in achados["resultados"]]


def test_lua_impede_overbooking_com_requisicoes_concorrentes(ctx, make_estudante, make_carona):
    m = make_estudante(motorista=True, lugares=3)
    c = make_carona(m["ra"], vagas=3)
    passageiros = [make_estudante()["ra"] for _ in range(10)]
    svc = RideService(ctx)
    ok, conflitos = [], []

    def pedir(pid):
        try:
            svc.solicitar_vaga(c["id"], pid)
            ok.append(pid)
        except Conflict:
            conflitos.append(pid)

    threads = [threading.Thread(target=pedir, args=(p,)) for p in passageiros]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(ok) == 3 and len(conflitos) == 7
    estado = ctx.redis.get_corrida(c["id"])
    assert estado["vagas_disponiveis"] == 0 and sorted(estado["passageiros"]) == sorted(ok)
    assert ctx.dbs.redis.zscore(K_DISPONIVEIS, c["id"]) is None  # lotada sai do índice


def test_regras_de_solicitacao(client, make_estudante, make_carona):
    m = make_estudante(motorista=True)
    p = make_estudante()
    c = make_carona(m["ra"])
    assert client.post(f"/caronas/{c['id']}/solicitacoes", json={"passageiro_id": m["ra"]}).status_code == 422
    assert client.post(f"/caronas/{c['id']}/solicitacoes", json={"passageiro_id": p["ra"]}).status_code == 201
    assert client.post(f"/caronas/{c['id']}/solicitacoes", json={"passageiro_id": p["ra"]}).status_code == 409


def test_motorista_nao_oferta_duas_caronas_ativas(client, make_estudante, make_carona):
    m = make_estudante(motorista=True)
    make_carona(m["ra"])
    r = client.post("/caronas", json={"motorista_id": m["ra"], "origem": "asa_norte", "destino": "ceub_asa_norte",
                                      "vagas": 1, "horario_saida": "2099-01-01T00:00:00Z"})
    assert r.status_code in (409, 422)


def test_ranking_por_rota_usa_sorted_set(ctx, client):
    rota = f"teste_{uuid.uuid4().hex[:6]}-ceub_asa_norte"
    ctx.redis.registrar_avaliacao(rota, "A", 5)
    ctx.redis.registrar_avaliacao(rota, "A", 4)   # média 4.5
    ctx.redis.registrar_avaliacao(rota, "B", 5)   # média 5.0
    ctx.redis.registrar_avaliacao(rota, "C", 3)
    assert ctx.dbs.redis.type(f"ranking:rota:{rota}") == "zset"
    body = client.get(f"/ranking/rotas/{rota}").json()
    assert [(x["motorista_id"], x["score"]) for x in body["ranking"]] == [("B", 5.0), ("A", 4.5), ("C", 3.0)]


def test_ttl_expira_corrida_e_historico_reflete_expirada(ctx, make_estudante, projector):
    """Soft state (BASE): o HASH expira no Redis e o histórico no Cassandra é reconciliado."""
    m = make_estudante(motorista=True)
    cid = registrar_corrida(str(uuid.uuid4()))
    svc = RideService(ctx)
    svc.criar_carona({"id": cid, "motorista_id": m["ra"], "origem": "asa_norte", "destino": "ceub_asa_norte",
                      "vagas": 2, "horario_saida": datetime.now(timezone.utc)})
    wait_until(lambda: ctx.cass.eventos_corrida(cid), msg="projeção da criação no Cassandra")
    ctx.dbs.redis.expire(k_corrida(cid), 1)  # encurta o TTL para o teste
    wait_until(lambda: not ctx.dbs.redis.exists(k_corrida(cid)), timeout=5, msg="expiração do HASH")
    hist = wait_until(lambda: (h := ctx.cass.eventos_corrida(cid)) and h["snapshot"]["status_atual"] == "expirada" and h,
                      timeout=15, msg="status expirada no Cassandra")
    assert hist["eventos"][-1]["tipo"] == "corrida_expirada"
    # o motorista volta a poder ofertar (chave de corrida ativa tinha o mesmo TTL)
    assert ctx.dbs.redis.zscore(K_DISPONIVEIS, cid) is None


@pytest.mark.parametrize("status", ["concluida"])
def test_transicao_invalida_retorna_409(client, make_estudante, make_carona, status):
    m = make_estudante(motorista=True)
    c = make_carona(m["ra"])
    r = client.patch(f"/caronas/{c['id']}/status", json={"status": status, "ator_id": m["ra"]})
    assert r.status_code == 409


def test_iniciar_exige_passageiro_e_so_motorista_altera(client, make_estudante, make_carona):
    m = make_estudante(motorista=True)
    outro = make_estudante()
    c = make_carona(m["ra"])
    assert client.patch(f"/caronas/{c['id']}/status", json={"status": "em_andamento", "ator_id": m["ra"]}).status_code == 422
    assert client.patch(f"/caronas/{c['id']}/status", json={"status": "cancelada", "ator_id": outro["ra"]}).status_code == 403
    assert client.patch(f"/caronas/{c['id']}/status", json={"status": "cancelada", "ator_id": m["ra"]}).status_code == 200
