"""Gerenciamento de estudantes.

Fonte da verdade: MongoDB. O nó :Estudante no Neo4j é uma PROJEÇÃO do perfil,
atualizada de forma assíncrona pelo projetor (evento `perfil_atualizado` no Redis Stream).
"""
from __future__ import annotations

import logging
import uuid

from app.context import AppContext
from app.domain import (Conflict, DomainError, get_local, validar_campus, validar_preferencias)
from app.repositories.redis_repo import agora_iso

log = logging.getLogger("campusride.students")


def _validar_perfil(campos: dict) -> None:
    if "campus" in campos:
        validar_campus(campos["campus"])
    prefs = campos.get("preferencias")
    if prefs:
        if prefs.get("bairro_origem"):
            loc = get_local(prefs["bairro_origem"])
            if loc.tipo != "bairro":
                raise DomainError("bairro_origem deve ser um bairro, não um campus.")
        prefs["estilo"] = validar_preferencias(prefs.get("estilo") or [])


class StudentService:
    def __init__(self, ctx: AppContext):
        self.ctx = ctx

    def _propagar(self, estudante_id: str, tipo: str) -> str:
        """Publica o evento para o projetor sincronizar o grafo. Se o Redis estiver fora,
        tenta atualizar o Neo4j diretamente; se ambos falharem, o perfil continua salvo no
        MongoDB e fica 'pendente' até a reconciliação (POST /admin/reconciliar)."""
        iso, ts = agora_iso()
        ev = {"evento_id": str(uuid.uuid4()), "tipo": tipo, "estudante_id": estudante_id,
              "ts_us": ts, "ocorrido_em": iso}
        try:
            self.ctx.redis.publicar_evento_simples(ev)
            return "enfileirado"
        except Exception as exc:
            log.warning("Redis indisponível para propagar %s: %s", tipo, exc)
        try:
            if tipo == "perfil_removido":
                self.ctx.graph.remover_estudante(estudante_id)
            else:
                self.ctx.graph.upsert_estudante(self.ctx.mongo.get(estudante_id))
            return "sincronizado_direto"
        except Exception as exc:
            log.error("Neo4j também indisponível; perfil %s pendente de sincronização: %s", estudante_id, exc)
            return "pendente"

    def criar(self, dados: dict) -> dict:
        _validar_perfil(dados)
        doc = {"_id": dados.pop("ra"), **dados}
        if doc.get("motorista") is None:
            doc.pop("motorista", None)
        doc = self.ctx.mongo.criar(doc)
        doc["sincronizacao_grafo"] = self._propagar(doc["_id"], "perfil_atualizado")
        return doc

    def obter(self, estudante_id: str) -> dict:
        return self.ctx.mongo.get(estudante_id)

    def listar(self, **filtros) -> list[dict]:
        return self.ctx.mongo.listar(**filtros)

    def _checar_protegido(self, estudante_id: str) -> None:
        prefixo = self.ctx.settings.perfis_protegidos_prefixo
        if prefixo and estudante_id.startswith(prefixo):
            raise DomainError("Perfil da massa de demonstração: protegido contra edição/exclusão na versão pública. "
                              "Cadastre um estudante novo para testar essas operações.", status_code=403)

    def atualizar(self, estudante_id: str, campos: dict) -> dict:
        self._checar_protegido(estudante_id)
        _validar_perfil(campos)
        if "motorista" in campos and campos["motorista"] is None:
            if self.ctx.redis.corrida_ativa_do_motorista(estudante_id):
                raise Conflict("Não é possível remover os dados de motorista com uma carona ativa.")
            campos.pop("motorista")
            self.ctx.mongo.remover_motorista(estudante_id)
        doc = self.ctx.mongo.atualizar(estudante_id, campos) if campos else self.ctx.mongo.get(estudante_id)
        doc["sincronizacao_grafo"] = self._propagar(estudante_id, "perfil_atualizado")
        return doc

    def excluir(self, estudante_id: str) -> dict:
        self._checar_protegido(estudante_id)
        self.ctx.mongo.get(estudante_id)
        ativa = self.ctx.redis.corrida_ativa_do_motorista(estudante_id)
        if ativa:
            raise Conflict(f"Estudante possui carona ativa ({ativa}); conclua ou cancele antes de excluir.")
        self.ctx.mongo.excluir(estudante_id)
        self.ctx.redis.remover_motorista(estudante_id)
        # O histórico no Cassandra é mantido (registro institucional imutável).
        return {"excluido": estudante_id, "sincronizacao_grafo": self._propagar(estudante_id, "perfil_removido")}

    def avaliacoes(self, estudante_id: str, limite: int) -> dict:
        doc = self.ctx.mongo.get(estudante_id)
        return {"estudante_id": estudante_id, "resumo": doc.get("avaliacao"),
                "avaliacoes": self.ctx.mongo.avaliacoes_do_motorista(estudante_id, limite)}

    def atualizar_localizacao(self, motorista_id: str, lat: float, lon: float) -> dict:
        doc = self.ctx.mongo.get(motorista_id)
        if not (doc.get("motorista") or {}).get("veiculo"):
            raise DomainError("Apenas motoristas cadastrados podem publicar localização.")
        self.ctx.redis.atualizar_localizacao_motorista(motorista_id, lat, lon, self.ctx.settings.ttl_motorista_online)
        return {"motorista_id": motorista_id, "lat": lat, "lon": lon,
                "online_por_segundos": self.ctx.settings.ttl_motorista_online}
