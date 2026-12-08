"""Agrupa conexões e repositórios — um por processo (API, seed, testes)."""
from __future__ import annotations

from app.config import Settings, get_settings
from app.db import Databases
from app.repositories.cassandra_repo import CassandraRepo
from app.repositories.graph_repo import GraphRepo
from app.repositories.mongo_repo import MongoRepo
from app.repositories.redis_repo import RedisRepo


class AppContext:
    def __init__(self, settings: Settings | None = None, dbs: Databases | None = None):
        self.settings = settings or get_settings()
        self.dbs = dbs or Databases.connect(self.settings)
        self.redis = RedisRepo(self.dbs.redis)
        self.mongo = MongoRepo(self.dbs.mongo)
        self.graph = GraphRepo(self.dbs.neo4j)
        self._cass: CassandraRepo | None = None

    @property
    def cass(self) -> CassandraRepo:
        # Preparação das queries exige o keyspace já criado (bootstrap), por isso é tardia.
        if self._cass is None:
            self._cass = CassandraRepo(self.dbs.cassandra, self.settings.cassandra_keyspace, self.settings.timezone)
        return self._cass

    def close(self) -> None:
        self.dbs.close()
