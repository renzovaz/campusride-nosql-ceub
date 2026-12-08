"""Conexões com os quatro bancos. Um objeto `Databases` por processo.

Drivers oficiais / amplamente usados:
  Redis     -> redis-py         Cassandra -> cassandra-driver (DataStax)
  MongoDB   -> pymongo          Neo4j     -> neo4j (driver oficial)
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field

import redis
from cassandra import ConsistencyLevel
from cassandra.cluster import EXEC_PROFILE_DEFAULT, Cluster, ExecutionProfile, Session
from cassandra.policies import DCAwareRoundRobinPolicy, TokenAwarePolicy
from cassandra.query import dict_factory
from neo4j import Driver, GraphDatabase
from pymongo import MongoClient
from pymongo.database import Database

from app.config import Settings, get_settings

log = logging.getLogger("campusride.db")


@dataclass
class Databases:
    settings: Settings
    redis: redis.Redis
    cassandra_cluster: Cluster
    mongo_client: MongoClient
    neo4j: Driver
    _cassandra_session: Session | None = field(default=None, repr=False)

    # ------------------------------------------------------------------ factory
    @classmethod
    def connect(cls, settings: Settings | None = None) -> "Databases":
        s = settings or get_settings()
        r = redis.Redis(
            host=s.redis_host, port=s.redis_port, password=s.redis_password, db=s.redis_db,
            decode_responses=True, socket_timeout=5, health_check_interval=30,
        )
        profile = ExecutionProfile(
            load_balancing_policy=TokenAwarePolicy(DCAwareRoundRobinPolicy(local_dc="dc1")),
            # LOCAL_QUORUM: com RF=3 em produção tolera 1 réplica fora do ar por DC.
            # No ambiente local (RF=1) o quórum é 1 réplica.
            consistency_level=ConsistencyLevel.LOCAL_QUORUM,
            row_factory=dict_factory,
            request_timeout=15,
        )
        cluster = Cluster(
            s.cassandra_host_list, port=s.cassandra_port,
            execution_profiles={EXEC_PROFILE_DEFAULT: profile}, connect_timeout=10, protocol_version=5,
        )
        mongo = MongoClient(s.mongo_connection_uri, serverSelectionTimeoutMS=5000, tz_aware=True)
        neo = GraphDatabase.driver(s.neo4j_uri, auth=(s.neo4j_user, s.neo4j_password),
                                   notifications_min_severity="OFF")
        return cls(settings=s, redis=r, cassandra_cluster=cluster, mongo_client=mongo, neo4j=neo)

    # ------------------------------------------------------------------ handles
    @property
    def cassandra(self) -> Session:
        """Sessão Cassandra (criada sob demanda). As queries usam nomes qualificados keyspace.tabela."""
        if self._cassandra_session is None:
            # Sem `USE keyspace`: as queries usam nomes qualificados. Se o keyspace não existir,
            # o prepare das queries (CassandraRepo) falha e indica que falta rodar o bootstrap.
            self._cassandra_session = self.cassandra_cluster.connect()
        return self._cassandra_session

    def cassandra_raw_session(self) -> Session:
        """Sessão sem keyspace (usada pelo bootstrap antes do keyspace existir)."""
        return self.cassandra_cluster.connect()

    @property
    def mongo(self) -> Database:
        return self.mongo_client[self.settings.mongo_db]

    def close(self) -> None:
        for fn in (self.redis.close, self.cassandra_cluster.shutdown, self.mongo_client.close, self.neo4j.close):
            try:
                fn()
            except Exception:  # pragma: no cover - fechamento best-effort
                log.exception("erro ao fechar conexão")

    # ------------------------------------------------------------------ health
    def health(self) -> dict:
        checks = {
            "redis": lambda: self.redis.ping(),
            "cassandra": lambda: self.cassandra.execute("SELECT release_version FROM system.local").one()["release_version"],
            "mongodb": lambda: self.mongo_client.admin.command("ping")["ok"] == 1.0 and self.mongo_client.server_info()["version"],
            "neo4j": lambda: self.neo4j.verify_connectivity() or self.neo4j.get_server_info().agent,
        }
        result = {}
        for name, fn in checks.items():
            t0 = time.perf_counter()
            try:
                info = fn()
                result[name] = {"ok": True, "latencia_ms": round((time.perf_counter() - t0) * 1000, 2), "info": str(info)}
            except Exception as exc:
                result[name] = {"ok": False, "erro": f"{type(exc).__name__}: {exc}"}
        return result


def wait_for(fn, what: str, timeout: float = 180, interval: float = 3):
    """Repete `fn` até funcionar (bancos podem demorar a aceitar conexões)."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            return fn()
        except Exception as exc:
            if time.monotonic() > deadline:
                raise
            log.warning("aguardando %s: %s", what, exc)
            time.sleep(interval)
