"""Projetor de eventos: Redis Stream -> Cassandra + Neo4j (consistência eventual).

Por que um Stream e não gravar direto nos 4 bancos na requisição?
  Não existe transação distribuída entre Redis, Cassandra, MongoDB e Neo4j. Se a API
  gravasse no Redis e depois falhasse ao gravar no Cassandra, o histórico perderia a
  corrida para sempre. Com o padrão *outbox*: a mudança de estado e o evento entram no
  Redis na MESMA operação atômica (script Lua); o projetor consome o Stream com um
  consumer group e só confirma (XACK) depois que Cassandra E Neo4j aplicaram o evento.

Garantias:
  * entrega pelo menos uma vez (at-least-once): mensagens não confirmadas ficam na
    PEL (pending entries list) e são reivindicadas com XAUTOCLAIM;
  * duplicatas são inofensivas: as escritas são idempotentes (ver cassandra_repo/graph_repo);
  * após N falhas a mensagem vai para a DLQ (stream:corridas:eventos:dlq) para análise.
"""
from __future__ import annotations

import json
import logging
import os
import socket
import threading
import time
import uuid

import redis
from cassandra import OperationTimedOut, Unavailable, WriteTimeout
from cassandra.cluster import NoHostAvailable
from neo4j.exceptions import ServiceUnavailable, SessionExpired, TransientError
from pymongo.errors import ConnectionFailure

from app.context import AppContext
from app.domain import NotFound
from app.repositories.redis_repo import STREAM_DLQ, STREAM_EVENTOS, agora_iso

log = logging.getLogger("campusride.projector")

GRUPO = "projetor"
K_TENTATIVAS = "projetor:tentativas"
# Falhas de infraestrutura: o banco volta e o evento deve ser reprocessado — nunca vão para a DLQ.
TRANSITORIAS = (NoHostAvailable, OperationTimedOut, Unavailable, WriteTimeout, ServiceUnavailable, SessionExpired,
                TransientError, ConnectionFailure, redis.ConnectionError, redis.TimeoutError, ConnectionError, TimeoutError)
TIPOS_CORRIDA = {"corrida_criada", "vaga_solicitada", "status_alterado", "corrida_expirada"}


def _normalizar(ev: dict) -> dict:
    # cjson codifica tabelas Lua vazias como {} — normalizamos para lista.
    if isinstance(ev.get("passageiros"), dict):
        ev["passageiros"] = list(ev["passageiros"].values())
    return ev


class Projector:
    def __init__(self, ctx: AppContext, consumer: str | None = None):
        self.ctx = ctx
        self.r: redis.Redis = ctx.dbs.redis
        self.consumer = consumer or f"{socket.gethostname()}-{os.getpid()}"
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self.processados = 0
        self.falhas = 0

    # ------------------------------------------------------------------ setup
    def ensure_group(self) -> None:
        try:
            self.r.xgroup_create(STREAM_EVENTOS, GRUPO, id="0", mkstream=True)
        except redis.ResponseError as exc:
            if "BUSYGROUP" not in str(exc):
                raise

    # ------------------------------------------------------------------ aplicação
    def aplicar(self, ev: dict) -> None:
        ev = _normalizar(ev)
        tipo = ev["tipo"]
        if tipo in TIPOS_CORRIDA:
            self.ctx.cass.aplicar_evento(ev)
            self.ctx.graph.aplicar_evento(ev)
        elif tipo == "perfil_atualizado":
            # Lê a versão ATUAL do MongoDB (fonte da verdade): reprocessar eventos antigos
            # sempre converge para o estado mais recente do perfil.
            try:
                self.ctx.graph.upsert_estudante(self.ctx.mongo.get(ev["estudante_id"]))
            except NotFound:
                self.ctx.graph.remover_estudante(ev["estudante_id"])
        elif tipo == "perfil_removido":
            self.ctx.graph.remover_estudante(ev["estudante_id"])
        else:
            log.warning("evento desconhecido ignorado: %s", tipo)

    def _processar(self, msgs: list) -> int:
        n = 0
        for msg_id, fields in msgs:
            if not fields:  # mensagem removida do stream (XTRIM) mas ainda na PEL
                self.r.xack(STREAM_EVENTOS, GRUPO, msg_id)
                continue
            try:
                self.aplicar(json.loads(fields["evento"]))
            except TRANSITORIAS as exc:
                # Banco temporariamente indisponível: fica na PEL e será reivindicado (XAUTOCLAIM).
                self.falhas += 1
                log.warning("banco indisponível ao projetar %s; nova tentativa depois: %s", msg_id, exc)
                continue
            except Exception as exc:
                # Erro "permanente" (evento malformado, bug): conta tentativas e, no limite, DLQ.
                self.falhas += 1
                tentativas = self.r.hincrby(K_TENTATIVAS, msg_id, 1)
                log.warning("falha ao projetar %s (tentativa %s): %s", msg_id, tentativas, exc)
                if tentativas >= self.ctx.settings.projector_max_tentativas:
                    pipe = self.r.pipeline(transaction=True)
                    pipe.xadd(STREAM_DLQ, {**fields, "msg_id": msg_id, "erro": str(exc)[:500]})
                    pipe.xack(STREAM_EVENTOS, GRUPO, msg_id)
                    pipe.hdel(K_TENTATIVAS, msg_id)
                    pipe.execute()
                    log.error("evento %s movido para a DLQ", msg_id)
                continue
            pipe = self.r.pipeline(transaction=True)
            pipe.xack(STREAM_EVENTOS, GRUPO, msg_id)
            pipe.hdel(K_TENTATIVAS, msg_id)
            pipe.execute()
            n += 1
        self.processados += n
        return n

    def processar_lote(self, block_ms: int = 1000, count: int = 100) -> int:
        """Um ciclo: reivindica pendentes antigos (de falhas/consumidores mortos) e lê novos."""
        _, claimed, _ = self.r.xautoclaim(STREAM_EVENTOS, GRUPO, self.consumer,
                                          min_idle_time=self.ctx.settings.projector_idle_retry_ms,
                                          start_id="0-0", count=count)
        n = self._processar(claimed) if claimed else 0
        res = self.r.xreadgroup(GRUPO, self.consumer, {STREAM_EVENTOS: ">"}, count=count, block=block_ms)
        for _stream, msgs in res or []:
            n += self._processar(msgs)
        return n

    def drenar(self, timeout: float = 10.0) -> dict:
        """Processa até não haver pendências (usado pelo seed, testes e POST /admin/projetor/drenar).
        Pendências de outros consumidores são reivindicadas imediatamente."""
        deadline = time.monotonic() + timeout
        total = 0
        while time.monotonic() < deadline:
            _, claimed, _ = self.r.xautoclaim(STREAM_EVENTOS, GRUPO, self.consumer, min_idle_time=0,
                                              start_id="0-0", count=500)
            n = self._processar(claimed) if claimed else 0
            res = self.r.xreadgroup(GRUPO, self.consumer, {STREAM_EVENTOS: ">"}, count=500, block=50)
            for _s, msgs in res or []:
                n += self._processar(msgs)
            total += n
            if self.status()["pendentes"] == 0 and n == 0:
                break
        return {"processados": total, **self.status()}

    def status(self) -> dict:
        info = self.r.xinfo_groups(STREAM_EVENTOS)
        g = next((x for x in info if x["name"] == GRUPO), {})
        return {"stream": STREAM_EVENTOS, "tamanho_stream": self.r.xlen(STREAM_EVENTOS),
                "pendentes": g.get("pending", 0), "nao_lidos": g.get("lag", 0),
                "dlq": self.r.xlen(STREAM_DLQ) if self.r.exists(STREAM_DLQ) else 0,
                "em_retentativa": self.r.hlen(K_TENTATIVAS)}

    def reprocessar_dlq(self) -> int:
        """Devolve os eventos da DLQ ao stream principal (após corrigir a causa)."""
        n = 0
        for msg_id, fields in self.r.xrange(STREAM_DLQ):
            pipe = self.r.pipeline(transaction=True)
            pipe.xadd(STREAM_EVENTOS, {"evento": fields["evento"]})
            pipe.xdel(STREAM_DLQ, msg_id)
            pipe.execute()
            n += 1
        return n

    # ------------------------------------------------------------------ threads
    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.processar_lote(block_ms=1000)
            except Exception as exc:  # Redis fora do ar etc. — tenta de novo
                log.warning("projetor: %s", exc)
                self._stop.wait(2)

    def _loop_expiracao(self) -> None:
        """Escuta notificações de expiração do Redis (notify-keyspace-events Ex).
        Quando o HASH de uma corrida expira pelo TTL, gera o evento `corrida_expirada`
        para o Cassandra/Neo4j refletirem o fim da oferta (reconciliação do soft state).
        Pub/Sub não é durável: se a API estiver fora no instante da expiração, a notificação
        se perde — limitação documentada em docs/architecture.md."""
        canal = f"__keyevent@{self.ctx.settings.redis_db}__:expired"
        while not self._stop.is_set():
            try:
                ps = self.r.pubsub(ignore_subscribe_messages=True)
                ps.subscribe(canal)
                while not self._stop.is_set():
                    msg = ps.get_message(timeout=1.0)
                    if not msg:
                        continue
                    key = msg["data"]
                    if not key.startswith("corrida:id:") or key.endswith(":passageiros"):
                        continue
                    cid = key.removeprefix("corrida:id:")
                    iso, ts = agora_iso()
                    self.ctx.redis.remover_dos_indices([cid])
                    self.ctx.redis.publicar_evento_simples({"evento_id": str(uuid.uuid4()), "tipo": "corrida_expirada",
                                                            "corrida_id": cid, "ts_us": ts, "ocorrido_em": iso,
                                                            "status_novo": "expirada"})
                ps.close()
            except Exception as exc:
                log.warning("listener de expiração: %s", exc)
                self._stop.wait(2)

    def start(self) -> None:
        self.ensure_group()
        self._threads = [threading.Thread(target=self._loop, name="projetor", daemon=True)]
        if self.ctx.settings.expiry_listener_enabled:
            self._threads.append(threading.Thread(target=self._loop_expiracao, name="expiracao", daemon=True))
        for t in self._threads:
            t.start()

    def stop(self) -> None:
        self._stop.set()
        for t in self._threads:
            t.join(timeout=5)
