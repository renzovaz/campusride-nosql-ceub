"""Fluxo de caronas — orquestra os quatro bancos.

Caminho síncrono (dentro da requisição HTTP):
  MongoDB   -> valida motorista/passageiro e veículo (leitura do perfil)
  Redis     -> grava o estado atual + evento no Stream + publica no Pub/Sub (atômico, Lua)
Caminho assíncrono (projetor, ver services/projector.py):
  Redis Stream -> Cassandra (histórico/analytics) e Neo4j (grafo de recomendação)

Se Cassandra ou Neo4j estiverem fora do ar, a carona continua funcionando (AP/BASE):
o evento fica pendente no Stream e é reprocessado quando o banco voltar.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from app.context import AppContext
from app.domain import (Conflict, DomainError, NotFound, Status, get_local, resolver_rota, validar_horario_saida,
                        validar_nota, validar_transicao, validar_vagas)

CAMPO_DATA = {Status.EM_ANDAMENTO: "iniciada_em", Status.CONCLUIDA: "concluida_em", Status.CANCELADA: "cancelada_em"}


class RideService:
    def __init__(self, ctx: AppContext):
        self.ctx = ctx

    # ------------------------------------------------------------------ oferta
    def criar_carona(self, dados: dict, agora: datetime | None = None) -> dict:
        agora = agora or datetime.now(timezone.utc)
        motorista = self.ctx.mongo.get(dados["motorista_id"])                    # MongoDB
        veiculo = (motorista.get("motorista") or {}).get("veiculo")
        if not veiculo:
            raise DomainError("Estudante não possui cadastro de motorista/veículo.")
        rota, campus = resolver_rota(dados["origem"], dados["destino"])
        validar_vagas(dados["vagas"], int(veiculo["lugares"]))
        saida = validar_horario_saida(dados["horario_saida"], agora)
        origem = get_local(dados["origem"])
        lat = dados.get("lat") if dados.get("lat") is not None else origem.lat
        lon = dados.get("lon") if dados.get("lon") is not None else origem.lon

        cid = str(dados.get("id") or uuid.uuid4())
        corrida = {
            "id": cid,
            "motorista_id": motorista["_id"],
            "motorista_nome": motorista["nome"],
            "veiculo": f"{veiculo['modelo']} ({veiculo['placa']})",
            "origem": origem.id,
            "destino": dados["destino"],
            "rota": rota,
            "campus": campus,
            "horario_saida": saida.isoformat(),
            "horario_saida_ts": saida.timestamp(),
            "vagas_total": dados["vagas"],
            "vagas_disponiveis": dados["vagas"],
            "status": Status.AGUARDANDO.value,
            "lat": lat,
            "lon": lon,
            "criada_em": agora.isoformat(),
            "atualizada_em": agora.isoformat(),
        }
        # TTL: a oferta "órfã" expira 2 h depois do horário de saída se nunca for iniciada.
        ttl = int(max(0, (saida - agora).total_seconds())) + self.ctx.settings.ttl_corrida_aguardando
        self.ctx.redis.criar_corrida(corrida, ttl, str(uuid.uuid4()))            # Redis (Lua)
        return self.obter(cid)

    # ------------------------------------------------------------------ consultas
    def obter(self, cid: str) -> dict:
        c = self.ctx.redis.get_corrida(cid)
        if c:
            return c
        # Estado volátil expirou (TTL) -> cai para o histórico durável no Cassandra.
        try:
            uuid.UUID(cid)
        except ValueError:
            raise NotFound("Corrida não encontrada.") from None
        hist = self.ctx.cass.eventos_corrida(cid)
        if not hist:
            raise NotFound("Corrida não encontrada (nem no Redis, nem no histórico do Cassandra).")
        snap = hist["snapshot"]
        passageiros = (hist["eventos"][-1].get("detalhes") or {}).get("passageiros", "") if hist["eventos"] else ""
        return {"id": cid, **snap, "status": snap["status_atual"],
                "passageiros": [p for p in passageiros.split(",") if p], "fonte": "cassandra"}

    def listar_disponiveis(self, campus: str | None, origem: str | None, destino: str | None, limite: int) -> list[dict]:
        agora = datetime.now(timezone.utc).timestamp()
        corridas = self.ctx.redis.listar_disponiveis(agora - 30 * 60, "+inf", limite * 5)
        out = [c for c in corridas
               if (not campus or c["campus"] == campus) and (not origem or c["origem"] == origem)
               and (not destino or c["destino"] == destino)]
        return out[:limite]

    # ------------------------------------------------------------------ solicitação
    def solicitar_vaga(self, cid: str, passageiro_id: str) -> dict:
        self.ctx.mongo.get(passageiro_id)                                         # MongoDB
        restantes = self.ctx.redis.solicitar_vaga(cid, passageiro_id, str(uuid.uuid4()))  # Redis (Lua)
        return {"corrida_id": cid, "passageiro_id": passageiro_id, "vagas_restantes": restantes,
                "corrida": self.ctx.redis.get_corrida(cid)}

    # ------------------------------------------------------------------ status
    def alterar_status(self, cid: str, novo: str, ator_id: str) -> dict:
        c = self.ctx.redis.get_corrida(cid)
        if not c:
            raise Conflict("Corrida não está mais ativa (finalizada há mais de 1 h ou expirada pelo TTL).")
        if ator_id != c["motorista_id"]:
            raise DomainError("Somente o motorista da carona pode alterar o status.", status_code=403)
        validar_transicao(c["status"], novo)
        s = self.ctx.settings
        ttl = s.ttl_corrida_em_andamento if novo == Status.EM_ANDAMENTO else s.ttl_corrida_finalizada
        self.ctx.redis.transicionar(c, esperado=c["status"], novo=novo, ator=ator_id, evento_id=str(uuid.uuid4()),
                                    ttl=ttl, campo_data=CAMPO_DATA.get(Status(novo), ""))
        return self.ctx.redis.get_corrida(cid)

    # ------------------------------------------------------------------ avaliação
    def avaliar(self, cid: str, autor_id: str, nota: int, comentario: str | None) -> dict:
        validar_nota(nota)
        c = self.obter(cid)
        if c["status"] != Status.CONCLUIDA:
            raise Conflict("Só é possível avaliar corridas concluídas.")
        if autor_id not in c["passageiros"]:
            raise DomainError("Somente passageiros da corrida podem avaliar o motorista.", status_code=403)
        res = self.ctx.mongo.registrar_avaliacao({                               # MongoDB (durável)
            "corrida_id": cid, "autor_id": autor_id, "motorista_id": c["motorista_id"], "rota": c["rota"],
            "nota": nota, "comentario": comentario})
        try:
            media_rota = self.ctx.redis.registrar_avaliacao(c["rota"], c["motorista_id"], nota)  # Redis ZSET
            res["ranking"] = {"rota": c["rota"], "media_na_rota": round(media_rota, 3)}
        except Exception as exc:  # ranking é derivado; reconstruível a partir do MongoDB
            res["ranking"] = {"erro": f"ranking não atualizado ({exc}); use POST /admin/ranking/reconstruir"}
        return res

    # ------------------------------------------------------------------ ranking
    def ranking(self, rota: str, criterio: str, limite: int) -> dict:
        itens = self.ctx.redis.ranking(rota, criterio, limite)                   # Redis ZREVRANGE
        perfis = self.ctx.mongo.get_many([m for m, _ in itens])                  # MongoDB (nomes)
        return {"rota": rota, "criterio": criterio,
                "estrutura": f"Sorted Set ranking:rota:{rota}" + (":corridas" if criterio == "corridas" else ""),
                "ranking": [{"posicao": i + 1, "motorista_id": m, "nome": perfis.get(m, {}).get("nome"),
                             "score": round(s, 3)} for i, (m, s) in enumerate(itens)]}

    def reconstruir_ranking(self) -> dict:
        linhas = self.ctx.mongo.agregado_ranking()
        motoristas = sorted({ln["motorista_id"] for ln in linhas} |
                            {d["_id"] for d in self.ctx.mongo.listar(None, True, None, 10_000, 0)})
        corridas = self.ctx.cass.contagem_concluidas_por_rota(motoristas)
        self.ctx.redis.reconstruir_ranking(linhas, corridas)
        return {"rotas_avaliacao": len({ln['rota'] for ln in linhas}), "rotas_corridas": len(corridas)}

    # ------------------------------------------------------------------ recomendação
    def recomendar(self, estudante_id: str, origem: str | None, destino: str | None, limite: int) -> dict:
        self.ctx.mongo.get(estudante_id)
        if not origem or not destino:
            habituais = self.ctx.graph.trajetos_habituais(estudante_id)
            if not habituais:
                raise DomainError("Informe origem e destino (o estudante não tem trajeto habitual no grafo).")
            origem, destino = origem or habituais[0]["origem"], destino or habituais[0]["destino"]
        resolver_rota(origem, destino)
        candidatos = self.ctx.graph.recomendar_caronas(estudante_id, origem, destino, limite * 2)  # Neo4j
        # O grafo é eventualmente consistente; o Redis é a verdade sobre vagas/status agora.
        vivos = self.ctx.redis.get_corridas([r["corrida_id"] for r in candidatos])
        out, descartadas = [], 0
        for r in candidatos:
            c = vivos.get(r["corrida_id"])
            if not c or c["status"] != Status.AGUARDANDO or c["vagas_disponiveis"] <= 0:
                descartadas += 1
                continue
            out.append({**r, "vagas_disponiveis": c["vagas_disponiveis"], "horario_saida": c["horario_saida"],
                        "origem": c["origem"], "destino": c["destino"], "veiculo": c.get("veiculo")})
        return {"estudante_id": estudante_id, "origem": origem, "destino": destino,
                "fonte": "Neo4j (Cypher) + validação de vagas no Redis",
                "descartadas_por_estado_desatualizado": descartadas, "recomendacoes": out[:limite]}

    def afinidades(self, estudante_id: str, limite: int) -> dict:
        self.ctx.mongo.get(estudante_id)
        return {"estudante_id": estudante_id, "trajetos_habituais": self.ctx.graph.trajetos_habituais(estudante_id),
                "estudantes_com_trajetos_semelhantes": self.ctx.graph.afinidades(estudante_id, limite)}

    # ------------------------------------------------------------------ evidências
    def evidencias(self, cid: str) -> dict:
        """Mostra, lado a lado, o que cada banco guarda sobre a mesma corrida (para a demonstração)."""
        r = self.ctx.dbs.redis
        redis_hash = r.hgetall(f"corrida:id:{cid}")
        out: dict = {"corrida_id": cid, "redis": {
            "chave": f"corrida:id:{cid}", "hash": redis_hash, "ttl_segundos": r.ttl(f"corrida:id:{cid}"),
            "passageiros_set": sorted(r.smembers(f"corrida:id:{cid}:passageiros")),
            "em_corridas_disponiveis": r.zscore("corridas:disponiveis", cid) is not None,
            "posicao_geo": r.geopos("caronas:geo", cid)[0]}}
        try:
            out["cassandra"] = self.ctx.cass.eventos_corrida(cid)
            motorista = (out["cassandra"] or {}).get("snapshot", {}).get("motorista_id") or redis_hash.get("motorista_id")
            if motorista:
                out["cassandra_corridas_por_motorista"] = [
                    h for h in self.ctx.cass.historico_motorista(motorista, 200) if h["corrida_id"] == cid]
        except Exception as exc:
            out["cassandra"] = {"erro": str(exc)}
        try:
            out["neo4j"] = self.ctx.graph.corrida(cid)
        except Exception as exc:
            out["neo4j"] = {"erro": str(exc)}
        motorista = redis_hash.get("motorista_id") or ((out.get("cassandra") or {}).get("snapshot") or {}).get("motorista_id")
        if motorista:
            doc = self.ctx.mongo.estudantes.find_one({"_id": motorista}, {"nome": 1, "motorista": 1, "avaliacao": 1})
            out["mongodb_motorista"] = doc
        return out
