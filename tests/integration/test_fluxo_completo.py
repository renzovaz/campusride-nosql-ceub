"""Fluxo completo de uma carona atravessando os quatro bancos + tempo real (WebSocket)."""
import json
from datetime import datetime
from zoneinfo import ZoneInfo

from tests.conftest import wait_until


def test_health_conecta_aos_quatro_bancos(client):
    r = client.get("/health")
    assert r.status_code == 200
    assert set(r.json()["bancos"]) == {"redis", "cassandra", "mongodb", "neo4j"}
    assert all(b["ok"] for b in r.json()["bancos"].values())


def test_fluxo_completo_da_carona(client, ctx, projector, make_estudante, make_carona):
    # 1) MongoDB — perfis
    motorista = make_estudante(motorista=True, lugares=3, bairro="asa_norte", nome="Motorista Fluxo")
    p1 = make_estudante(bairro="asa_norte")
    p2 = make_estudante(bairro="noroeste")
    assert client.get(f"/estudantes/{motorista['ra']}").json()["motorista"]["veiculo"]["lugares"] == 3

    # 2) Redis — oferta
    c = make_carona(motorista["ra"], vagas=3, minutos=15)
    cid = c["id"]
    assert c["status"] == "aguardando" and c["fonte"] == "redis" and c["ttl_segundos"] > 0
    assert cid in [x["id"] for x in client.get("/caronas", params={"campus": "ceub_asa_norte", "limite": 100}).json()]

    # 3) Tempo real — WebSocket recebe os eventos publicados via Redis Pub/Sub
    with client.websocket_connect(f"/ws/corridas/{cid}") as ws:
        assert ws.receive_json()["tipo"] == "inscrito"
        assert client.post(f"/caronas/{cid}/solicitacoes", json={"passageiro_id": p1["ra"]}).status_code == 201
        ev = json.loads(ws.receive_text())
        assert ev["tipo"] == "vaga_solicitada" and ev["corrida"]["vagas_disponiveis"] == "2"
        client.post(f"/caronas/{cid}/solicitacoes", json={"passageiro_id": p2["ra"]})
        assert json.loads(ws.receive_text())["corrida"]["vagas_disponiveis"] == "1"

        r = client.patch(f"/caronas/{cid}/status", json={"status": "em_andamento", "ator_id": motorista["ra"]})
        assert r.json()["status"] == "em_andamento"
        ev = json.loads(ws.receive_text())
        assert (ev["status_anterior"], ev["status_novo"]) == ("aguardando", "em_andamento")

        r = client.patch(f"/caronas/{cid}/status", json={"status": "concluida", "ator_id": motorista["ra"]})
        assert r.json()["status"] == "concluida"
        assert json.loads(ws.receive_text())["status_novo"] == "concluida"

    # 4) Avaliação: MongoDB (durável) + Redis Sorted Set (ranking por rota)
    r = client.post(f"/caronas/{cid}/avaliacoes", json={"autor_id": p1["ra"], "nota": 5, "comentario": "ótimo"})
    assert r.status_code == 201, r.text
    client.post(f"/caronas/{cid}/avaliacoes", json={"autor_id": p2["ra"], "nota": 4})
    assert client.post(f"/caronas/{cid}/avaliacoes", json={"autor_id": p1["ra"], "nota": 1}).status_code == 409
    perfil = client.get(f"/estudantes/{motorista['ra']}").json()
    assert perfil["avaliacao"]["media"] == 4.5 and perfil["avaliacao"]["total"] == 2
    assert ctx.dbs.redis.zscore("ranking:rota:asa_norte-ceub_asa_norte", f"motorista:{motorista['ra']}") == 4.5
    assert ctx.dbs.redis.zscore("ranking:rota:asa_norte-ceub_asa_norte:corridas", f"motorista:{motorista['ra']}") == 1
    rk = client.get("/ranking/rotas/asa_norte-ceub_asa_norte").json()["ranking"]
    assert motorista["ra"] in [x["motorista_id"] for x in rk]

    # 5) Cassandra — histórico e analytics (eventualmente consistente: projetor assíncrono)
    hist = wait_until(lambda: (h := client.get(f"/historico/corridas/{cid}")).status_code == 200
                      and h.json()["snapshot"]["status_atual"] == "concluida" and h.json(), msg="histórico")
    assert [e["tipo"] for e in hist["eventos"]] == [
        "corrida_criada", "vaga_solicitada", "vaga_solicitada", "status_alterado", "status_alterado"]
    linhas = client.get(f"/historico/motoristas/{motorista['ra']}").json()["corridas"]
    assert linhas[0]["corrida_id"] == cid and linhas[0]["status"] == "concluida"
    assert sorted(linhas[0]["passageiros"]) == sorted([p1["ra"], p2["ra"]])
    assert linhas[0]["iniciada_em"] and linhas[0]["concluida_em"]
    resumo = client.get(f"/analytics/motoristas/{motorista['ra']}/resumo").json()
    assert resumo["por_status"] == {"concluida": 1} and resumo["passageiros_transportados"] == 2
    hora_local = datetime.fromisoformat(c["horario_saida"]).astimezone(ZoneInfo("America/Sao_Paulo"))
    vol = client.get("/analytics/campus/ceub_asa_norte/horarios", params={"dia": hora_local.date().isoformat()}).json()
    assert any(h["hora"] == hora_local.hour and h["corridas"] >= 1 for h in vol["por_hora"])

    # 6) Neo4j — corrida e afinidade materializadas no grafo
    g = wait_until(lambda: (x := ctx.graph.corrida(cid)) and x["corrida"]["status"] == "concluida" and x,
                   msg="corrida no grafo")
    assert g["motorista"] == motorista["ra"] and sorted(g["passageiros"]) == sorted([p1["ra"], p2["ra"]])
    afin = ctx.graph._run("MATCH (:Estudante {id: $a})-[r:CARONA_COM]-(:Estudante {id: $b}) RETURN r.vezes AS v",
                          a=motorista["ra"], b=p1["ra"])
    assert afin == [{"v": 1}]

    # reprocessar tudo (duplicatas) não altera nada: escritas idempotentes
    for _id, fields in ctx.dbs.redis.xrange("stream:corridas:eventos"):
        ev = json.loads(fields["evento"])
        if ev.get("corrida_id") == cid:
            projector.aplicar(ev)
    assert len(ctx.cass.eventos_corrida(cid)["eventos"]) == 5
    assert ctx.graph._run("MATCH (:Estudante {id: $a})-[r:CARONA_COM]-(:Estudante {id: $b}) RETURN r.vezes AS v",
                          a=motorista["ra"], b=p1["ra"]) == [{"v": 1}]

    # 7) Evidências: a mesma corrida vista pelos quatro bancos
    ev = client.get(f"/demo/corridas/{cid}/evidencias").json()
    assert ev["redis"]["hash"]["status"] == "concluida"
    assert ev["cassandra"]["snapshot"]["status_atual"] == "concluida"
    assert ev["neo4j"]["corrida"]["status"] == "concluida"
    assert ev["mongodb_motorista"]["avaliacao"]["media"] == 4.5


def test_corrida_expirada_no_redis_e_lida_do_cassandra(client, ctx, make_estudante, make_carona):
    m = make_estudante(motorista=True)
    c = make_carona(m["ra"])
    wait_until(lambda: client.get(f"/historico/corridas/{c['id']}").status_code == 200, msg="projeção")
    ctx.dbs.redis.delete(f"corrida:id:{c['id']}")  # estado volátil perdido
    r = client.get(f"/caronas/{c['id']}").json()
    assert r["fonte"] == "cassandra" and r["motorista_id"] == m["ra"]


def test_projetor_sem_pendencias_no_fim(projector):
    st = projector.drenar(timeout=15)
    assert st["pendentes"] == 0 and st["dlq"] == 0
