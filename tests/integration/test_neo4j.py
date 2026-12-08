"""Neo4j real: projeção de perfis, afinidades e recomendação via Cypher."""
from tests.conftest import wait_until


def test_perfil_e_projetado_no_grafo(ctx, make_estudante):
    e = make_estudante(bairro="sudoeste", estilo=("musica", "pet_friendly"))
    wait_until(lambda: ctx.graph.estudante_existe(e["ra"]), msg="nó :Estudante")
    rels = ctx.graph._run("""
        MATCH (e:Estudante {id: $id})
        RETURN [(e)-[:ESTUDA_EM]->(c) | c.id] AS campus, [(e)-[:PREFERE]->(p) | p.id] AS prefs,
               [(e)-[:FAZ_TRAJETO]->(t) | t.id] AS trajetos""", id=e["ra"])[0]
    assert rels["campus"] == ["ceub_asa_norte"]
    assert sorted(rels["prefs"]) == ["musica", "pet_friendly"]
    assert sorted(rels["trajetos"]) == ["ceub_asa_norte-sudoeste", "sudoeste-ceub_asa_norte"]


def test_recomendacao_prioriza_trajeto_exato_e_afinidade(client, ctx, projector, make_estudante, make_carona):
    eu = make_estudante(bairro="noroeste", estilo=("conversa",))
    conhecido = make_estudante(motorista=True, bairro="noroeste", estilo=("conversa",))
    estranho = make_estudante(motorista=True, bairro="asa_norte", estilo=("silencio",))
    distante = make_estudante(motorista=True, campus="ceub_taguatinga", bairro="ceilandia")

    # histórico: "eu" já pegou carona com "conhecido" (cria :CARONA_COM ao concluir)
    antiga = make_carona(conhecido["ra"], origem="noroeste", minutos=1)
    client.post(f"/caronas/{antiga['id']}/solicitacoes", json={"passageiro_id": eu["ra"]})
    client.patch(f"/caronas/{antiga['id']}/status", json={"status": "em_andamento", "ator_id": conhecido["ra"]})
    client.patch(f"/caronas/{antiga['id']}/status", json={"status": "concluida", "ator_id": conhecido["ra"]})

    c_conhecido = make_carona(conhecido["ra"], origem="noroeste", minutos=60)
    c_estranho = make_carona(estranho["ra"], origem="asa_norte", minutos=40)   # trajeto vizinho (semelhante)
    c_distante = make_carona(distante["ra"], origem="ceilandia", destino="ceub_taguatinga")
    projector.drenar(timeout=10)

    rec = client.get("/recomendacoes/caronas", params={"estudante_id": eu["ra"], "origem": "noroeste",
                                                       "destino": "ceub_asa_norte", "limite": 20}).json()
    ids = [r["corrida_id"] for r in rec["recomendacoes"]]
    assert c_conhecido["id"] in ids and c_estranho["id"] in ids
    assert c_distante["id"] not in ids                       # trajeto sem semelhança
    assert ids.index(c_conhecido["id"]) < ids.index(c_estranho["id"])
    top = next(r for r in rec["recomendacoes"] if r["corrida_id"] == c_conhecido["id"])
    assert top["trajeto_exato"] and top["caronas_juntos"] == 1 and "conversa" in top["preferencias_comuns"]
    semelhante = next(r for r in rec["recomendacoes"] if r["corrida_id"] == c_estranho["id"])
    assert semelhante["trajeto_exato"] is False

    # sem origem/destino: usa o trajeto habitual declarado no grafo
    rec2 = client.get("/recomendacoes/caronas", params={"estudante_id": eu["ra"]}).json()
    assert rec2["origem"] in ("noroeste", "ceub_asa_norte")


def test_recomendacao_descarta_carona_lotada_no_redis(client, ctx, projector, make_estudante, make_carona):
    """O grafo pode estar atrasado; o Redis é a verdade sobre vagas."""
    eu = make_estudante(bairro="cruzeiro")
    m = make_estudante(motorista=True, bairro="cruzeiro", lugares=1)
    c = make_carona(m["ra"], origem="cruzeiro", vagas=1)
    projector.drenar(timeout=10)
    projector.stop()  # simula projetor atrasado: o grafo não verá a lotação
    try:
        outro = make_estudante()
        client.post(f"/caronas/{c['id']}/solicitacoes", json={"passageiro_id": outro["ra"]})
        rec = client.get("/recomendacoes/caronas", params={"estudante_id": eu["ra"], "origem": "cruzeiro",
                                                           "destino": "ceub_asa_norte"}).json()
        assert c["id"] not in [r["corrida_id"] for r in rec["recomendacoes"]]
        assert rec["descartadas_por_estado_desatualizado"] >= 1
    finally:
        projector._stop.clear()
        projector.start()
        projector.drenar(timeout=10)


def test_afinidades_por_trajeto_semelhante(client, make_estudante, ctx):
    a = make_estudante(bairro="guara", campus="ceub_taguatinga")
    b = make_estudante(bairro="guara", campus="ceub_taguatinga")
    c = make_estudante(bairro="aguas_claras", campus="ceub_taguatinga")  # vizinho do Guará
    wait_until(lambda: all(ctx.graph.estudante_existe(x["ra"]) for x in (a, b, c)), msg="projeção")
    res = client.get(f"/recomendacoes/estudantes/{a['ra']}/afinidades", params={"limite": 50}).json()
    por_id = {x["estudante_id"]: x for x in res["estudantes_com_trajetos_semelhantes"]}
    assert por_id[b["ra"]]["mesmo_trajeto"] is True
    assert por_id[c["ra"]]["mesmo_trajeto"] is False
    assert por_id[b["ra"]]["score"] > por_id[c["ra"]]["score"]


def test_exclusao_remove_no_do_grafo(client, ctx, make_estudante):
    e = make_estudante()
    wait_until(lambda: ctx.graph.estudante_existe(e["ra"]), msg="criação no grafo")
    client.delete(f"/estudantes/{e['ra']}")
    wait_until(lambda: not ctx.graph.estudante_existe(e["ra"]), msg="remoção no grafo")
