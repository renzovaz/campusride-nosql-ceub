"""Neo4j — relacionamentos e recomendação de caronas.

Modelo (ver docs/data-model.md):
  (:Estudante {id, nome, motorista})
  (:Local {id, nome, tipo, lat, lon})       campi também recebem o rótulo :Campus
  (:Trajeto {id, origem, destino})          id = rota ("asa_norte-ceub_asa_norte")
  (:Corrida {id, status, horario_saida_ms, vagas_disponiveis, rota, ts_us})
  (:Preferencia {id})

  (Estudante)-[:ESTUDA_EM]->(Campus)
  (Estudante)-[:PREFERE]->(Preferencia)
  (Estudante)-[:FAZ_TRAJETO {declarado, corridas, vezes}]->(Trajeto)
  (Estudante)-[:OFERECE]->(Corrida)          motorista
  (Estudante)-[:PARTICIPA_DE]->(Corrida)     passageiro
  (Estudante)-[:CARONA_COM {corridas, vezes}]-(Estudante)  afinidade (corridas concluídas juntos)
  (Corrida)-[:PERCORRE]->(Trajeto)
  (Trajeto)-[:PARTE_DE]->(Local)  (Trajeto)-[:CHEGA_EM]->(Local)
  (Local)-[:VIZINHO_DE]-(Local)

Idempotência: tudo usa MERGE; contadores de relacionamento guardam a LISTA de corridas
que os originaram (vezes = size(corridas)), então reprocessar um evento não incrementa duas vezes.
Ordem: Corrida.ts_us guarda o timestamp do último evento aplicado; eventos mais antigos são ignorados.
"""
from __future__ import annotations

from datetime import datetime, timezone

from neo4j import Driver

from app.domain import LOCAIS, VIZINHANCAS

# --------------------------------------------------------------------------- recomendações
# Toda a lógica de afinidade/semelhança é resolvida pelo Neo4j: o backend só passa parâmetros.
CYPHER_RECOMENDAR_CARONAS = """
MATCH (eu:Estudante {id: $estudante_id})
MATCH (o:Local {id: $origem}), (d:Local {id: $destino})
MATCH (m:Estudante)-[:OFERECE]->(c:Corrida {status: 'aguardando'})-[:PERCORRE]->(t:Trajeto),
      (t)-[:PARTE_DE]->(co:Local), (t)-[:CHEGA_EM]->(cd:Local)
WHERE m <> eu
  AND c.vagas_disponiveis > 0
  AND c.horario_saida_ms >= $agora_ms
  AND NOT EXISTS { (eu)-[:PARTICIPA_DE]->(c) }
  AND (co = o OR EXISTS { (co)-[:VIZINHO_DE]-(o) })
  AND (cd = d OR EXISTS { (cd)-[:VIZINHO_DE]-(d) })
WITH eu, m, c, t, (co = o AND cd = d) AS trajeto_exato
OPTIONAL MATCH (eu)-[cc:CARONA_COM]-(m)
WITH eu, m, c, t, trajeto_exato, coalesce(cc.vezes, 0) AS caronas_juntos
CALL (eu, m) {
  OPTIONAL MATCH (eu)-[:PREFERE]->(p:Preferencia)<-[:PREFERE]-(m)
  RETURN collect(p.id) AS preferencias_comuns
}
CALL (eu, m) {
  OPTIONAL MATCH (eu)-[:ESTUDA_EM]->(cp:Campus)<-[:ESTUDA_EM]-(m)
  RETURN count(cp) > 0 AS mesmo_campus
}
CALL (eu, m) {
  OPTIONAL MATCH (eu)-[:CARONA_COM]-(amigo:Estudante)-[:CARONA_COM]-(m)
  WHERE amigo <> eu AND amigo <> m
  RETURN collect(DISTINCT amigo.nome)[..3] AS amigos_em_comum
}
CALL (m, t) {
  OPTIONAL MATCH (m)-[:OFERECE]->(antiga:Corrida {status: 'concluida'})-[:PERCORRE]->(t)
  RETURN count(antiga) AS experiencia_na_rota
}
CALL (eu, t) {
  RETURN EXISTS { (eu)-[:FAZ_TRAJETO]->(t) } AS trajeto_habitual
}
WITH m, c, t, trajeto_exato, caronas_juntos, preferencias_comuns, mesmo_campus, amigos_em_comum,
     experiencia_na_rota, trajeto_habitual,
     (CASE WHEN trajeto_exato THEN 3.0 ELSE 1.5 END)
     + (CASE WHEN trajeto_habitual THEN 1.0 ELSE 0.0 END)
     + (CASE WHEN mesmo_campus THEN 1.0 ELSE 0.0 END)
     + 2.0 * (CASE WHEN caronas_juntos > 3 THEN 3 ELSE caronas_juntos END)
     + 0.5 * size(preferencias_comuns)
     + 0.5 * size(amigos_em_comum)
     + 0.2 * (CASE WHEN experiencia_na_rota > 5 THEN 5 ELSE experiencia_na_rota END) AS score
RETURN c.id AS corrida_id, m.id AS motorista_id, m.nome AS motorista_nome, t.id AS rota,
       c.horario_saida_ms AS horario_saida_ms, c.vagas_disponiveis AS vagas_disponiveis_grafo,
       round(score, 2) AS score, trajeto_exato, trajeto_habitual, mesmo_campus, caronas_juntos,
       preferencias_comuns, amigos_em_comum, experiencia_na_rota
ORDER BY score DESC, horario_saida_ms ASC
LIMIT $limite
"""

CYPHER_AFINIDADES = """
MATCH (eu:Estudante {id: $estudante_id})-[:FAZ_TRAJETO]->(t:Trajeto)-[:PARTE_DE]->(o:Local),
      (t)-[:CHEGA_EM]->(d:Local)
MATCH (outro:Estudante)-[:FAZ_TRAJETO]->(t2:Trajeto)-[:PARTE_DE]->(o2:Local), (t2)-[:CHEGA_EM]->(d2:Local)
WHERE outro <> eu
  AND (o2 = o OR EXISTS { (o2)-[:VIZINHO_DE]-(o) })
  AND (d2 = d OR EXISTS { (d2)-[:VIZINHO_DE]-(d) })
WITH eu, outro, collect(DISTINCT t2.id) AS trajetos, max(CASE WHEN t2 = t THEN 1 ELSE 0 END) AS mesmo_trajeto
OPTIONAL MATCH (eu)-[cc:CARONA_COM]-(outro)
CALL (eu, outro) {
  OPTIONAL MATCH (eu)-[:PREFERE]->(p:Preferencia)<-[:PREFERE]-(outro)
  RETURN collect(p.id) AS preferencias_comuns
}
WITH outro, trajetos, mesmo_trajeto, coalesce(cc.vezes, 0) AS caronas_juntos, preferencias_comuns,
     2.0 * mesmo_trajeto + 1.0 + 1.5 * coalesce(cc.vezes, 0) + 0.5 * size(preferencias_comuns) AS score
RETURN outro.id AS estudante_id, outro.nome AS nome, outro.motorista AS motorista, trajetos,
       mesmo_trajeto = 1 AS mesmo_trajeto, caronas_juntos, preferencias_comuns, round(score, 2) AS score
ORDER BY score DESC, nome
LIMIT $limite
"""


class GraphRepo:
    def __init__(self, driver: Driver):
        self.d = driver

    def _run(self, query: str, **params) -> list[dict]:
        records, _, _ = self.d.execute_query(query, params, database_="neo4j")
        return [r.data() for r in records]

    # ------------------------------------------------------------------ setup
    def ensure_schema(self, cypher_text: str) -> None:
        sem_comentarios = "\n".join(ln for ln in cypher_text.splitlines() if not ln.strip().startswith("//"))
        for stmt in (s.strip() for s in sem_comentarios.split(";")):
            if stmt:
                self._run(stmt)

    def ensure_locais(self) -> None:
        self._run("""
            UNWIND $locais AS l
            MERGE (n:Local {id: l.id}) SET n.nome = l.nome, n.tipo = l.tipo, n.lat = l.lat, n.lon = l.lon
            FOREACH (_ IN CASE WHEN l.tipo = 'campus' THEN [1] ELSE [] END | SET n:Campus)
        """, locais=[vars(loc) for loc in LOCAIS.values()])
        self._run("""
            UNWIND $pares AS p
            MATCH (a:Local {id: p[0]}), (b:Local {id: p[1]})
            MERGE (a)-[:VIZINHO_DE]-(b)
        """, pares=[list(p) for p in VIZINHANCAS])

    # ------------------------------------------------------------------ estudantes
    def upsert_estudante(self, e: dict) -> None:
        prefs = e.get("preferencias") or {}
        bairro = prefs.get("bairro_origem")
        self._run("""
            MERGE (e:Estudante {id: $id})
            SET e.nome = $nome, e.motorista = $motorista
            WITH e
            OPTIONAL MATCH (e)-[old:ESTUDA_EM|PREFERE]->()
            DELETE old
            WITH DISTINCT e
            MATCH (c:Campus {id: $campus})
            MERGE (e)-[:ESTUDA_EM]->(c)
            FOREACH (pid IN $estilo | MERGE (p:Preferencia {id: pid}) MERGE (e)-[:PREFERE]->(p))
            WITH e
            // Trajeto declarado no perfil: casa -> campus (e volta). Só o declarado é recalculado;
            // trajetos aprendidos em corridas (corridas != []) são preservados.
            OPTIONAL MATCH (e)-[f:FAZ_TRAJETO {declarado: true}]->()
            SET f.declarado = false
            WITH DISTINCT e
            UNWIND $trajetos AS tr
            MERGE (t:Trajeto {id: tr.id}) SET t.origem = tr.origem, t.destino = tr.destino
            WITH e, t, tr
            MATCH (o:Local {id: tr.origem}), (d:Local {id: tr.destino})
            MERGE (t)-[:PARTE_DE]->(o)
            MERGE (t)-[:CHEGA_EM]->(d)
            MERGE (e)-[f:FAZ_TRAJETO]->(t)
            SET f.declarado = true, f.corridas = coalesce(f.corridas, []), f.vezes = size(coalesce(f.corridas, []))
        """, id=e["_id"], nome=e["nome"], motorista=bool((e.get("motorista") or {}).get("veiculo")),
                  campus=e["campus"], estilo=prefs.get("estilo") or [],
                  trajetos=([{"id": f"{bairro}-{e['campus']}", "origem": bairro, "destino": e["campus"]},
                             {"id": f"{e['campus']}-{bairro}", "origem": e["campus"], "destino": bairro}]
                            if bairro and bairro in LOCAIS else []))
        # remove FAZ_TRAJETO que deixaram de ser declarados e nunca foram usados
        self._run("""
            MATCH (:Estudante {id: $id})-[f:FAZ_TRAJETO {declarado: false}]->()
            WHERE size(coalesce(f.corridas, [])) = 0 DELETE f
        """, id=e["_id"])

    def remover_estudante(self, estudante_id: str) -> None:
        self._run("MATCH (e:Estudante {id: $id}) DETACH DELETE e", id=estudante_id)

    # ------------------------------------------------------------------ corridas (projeção)
    def aplicar_evento(self, ev: dict) -> bool:
        tipo = ev["tipo"]
        if tipo == "corrida_expirada":
            self._run("""
                MATCH (c:Corrida {id: $id}) WHERE c.status IN ['aguardando', 'em_andamento']
                SET c.status = 'expirada', c.ts_us = $ts
            """, id=ev["corrida_id"], ts=int(ev["ts_us"]))
            return True
        c = ev["corrida"]
        params = dict(
            id=ev["corrida_id"], ts=int(ev["ts_us"]), status=c["status"], rota=c["rota"],
            origem=c["origem"], destino=c["destino"], campus=c["campus"], motorista=c["motorista_id"],
            vagas=int(c["vagas_disponiveis"]), vagas_total=int(c["vagas_total"]),
            saida_ms=int(float(c["horario_saida_ts"]) * 1000), passageiros=list(ev.get("passageiros") or []),
        )
        # Upsert da corrida + trajeto + motorista. Só sobrescreve propriedades se o evento
        # for mais novo do que o último aplicado (proteção contra reentrega fora de ordem).
        self._run("""
            MERGE (t:Trajeto {id: $rota}) SET t.origem = $origem, t.destino = $destino
            WITH t
            MATCH (o:Local {id: $origem}), (d:Local {id: $destino})
            MERGE (t)-[:PARTE_DE]->(o)
            MERGE (t)-[:CHEGA_EM]->(d)
            MERGE (c:Corrida {id: $id})
            WITH c, t
            CALL (c) {
              WITH c WHERE coalesce(c.ts_us, 0) <= $ts
              SET c.status = $status, c.rota = $rota, c.campus = $campus, c.horario_saida_ms = $saida_ms,
                  c.vagas_disponiveis = $vagas, c.vagas_total = $vagas_total, c.ts_us = $ts
            }
            MERGE (c)-[:PERCORRE]->(t)
            MERGE (m:Estudante {id: $motorista})
            MERGE (m)-[:OFERECE]->(c)
            WITH c
            UNWIND $passageiros AS pid
            MERGE (p:Estudante {id: pid})
            MERGE (p)-[:PARTICIPA_DE]->(c)
        """, **params)
        if tipo == "status_alterado" and c["status"] == "concluida":
            self._registrar_afinidades(params)
        return True

    def _registrar_afinidades(self, p: dict) -> None:
        """Corrida concluída: motorista e passageiros passam a ter afinidade (CARONA_COM)
        e todos 'aprendem' o trajeto (FAZ_TRAJETO). Idempotente pela lista de corridas."""
        self._run("""
            MATCH (c:Corrida {id: $id})-[:PERCORRE]->(t:Trajeto)
            MATCH (x:Estudante) WHERE x.id IN $participantes
            MERGE (x)-[f:FAZ_TRAJETO]->(t)
            ON CREATE SET f.declarado = false
            SET f.corridas = CASE WHEN $id IN coalesce(f.corridas, []) THEN f.corridas
                                  ELSE coalesce(f.corridas, []) + $id END
            SET f.vezes = size(f.corridas)
        """, id=p["id"], participantes=[p["motorista"], *p["passageiros"]])
        self._run("""
            UNWIND $pares AS par
            MATCH (a:Estudante {id: par[0]}), (b:Estudante {id: par[1]})
            MERGE (a)-[r:CARONA_COM]-(b)
            SET r.corridas = CASE WHEN $id IN coalesce(r.corridas, []) THEN r.corridas
                                  ELSE coalesce(r.corridas, []) + $id END
            SET r.vezes = size(r.corridas)
        """, id=p["id"], pares=_pares([p["motorista"], *p["passageiros"]]))

    # ------------------------------------------------------------------ consultas
    def recomendar_caronas(self, estudante_id: str, origem: str, destino: str, limite: int) -> list[dict]:
        agora_ms = int((datetime.now(timezone.utc).timestamp() - 30 * 60) * 1000)
        return self._run(CYPHER_RECOMENDAR_CARONAS, estudante_id=estudante_id, origem=origem, destino=destino,
                         agora_ms=agora_ms, limite=limite)

    def trajetos_habituais(self, estudante_id: str) -> list[dict]:
        return self._run("""
            MATCH (:Estudante {id: $id})-[f:FAZ_TRAJETO]->(t:Trajeto)
            RETURN t.id AS rota, t.origem AS origem, t.destino AS destino, f.declarado AS declarado,
                   coalesce(f.vezes, 0) AS vezes
            ORDER BY declarado DESC, vezes DESC
        """, id=estudante_id)

    def estudante_existe(self, estudante_id: str) -> bool:
        return bool(self._run("MATCH (e:Estudante {id: $id}) RETURN e.id AS id", id=estudante_id))

    def afinidades(self, estudante_id: str, limite: int) -> list[dict]:
        return self._run(CYPHER_AFINIDADES, estudante_id=estudante_id, limite=limite)

    def corrida(self, corrida_id: str) -> dict | None:
        rows = self._run("""
            MATCH (c:Corrida {id: $id})
            OPTIONAL MATCH (m:Estudante)-[:OFERECE]->(c)
            OPTIONAL MATCH (p:Estudante)-[:PARTICIPA_DE]->(c)
            OPTIONAL MATCH (c)-[:PERCORRE]->(t:Trajeto)
            RETURN c {.*} AS corrida, m.id AS motorista, collect(DISTINCT p.id) AS passageiros, t.id AS trajeto
        """, id=corrida_id)
        return rows[0] if rows else None

    def estatisticas(self) -> dict:
        nos = self._run("MATCH (n) UNWIND labels(n) AS l RETURN l AS rotulo, count(*) AS total ORDER BY rotulo")
        rels = self._run("MATCH ()-[r]->() RETURN type(r) AS tipo, count(*) AS total ORDER BY tipo")
        return {"nos": nos, "relacionamentos": rels}


def _pares(ids: list[str]) -> list[list[str]]:
    ids = sorted(set(ids))
    return [[a, b] for i, a in enumerate(ids) for b in ids[i + 1:]]
