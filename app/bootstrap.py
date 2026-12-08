"""Inicialização idempotente das estruturas dos quatro bancos.

    python -m app.bootstrap

Executado pelo serviço `init` do Docker Compose antes da API subir. Pode ser rodado
quantas vezes quiser: tudo usa IF NOT EXISTS / MERGE / createIndex.
"""
from __future__ import annotations

import logging
import re

from app.config import ROOT_DIR, Settings, get_settings
from app.context import AppContext
from app.db import Databases, wait_for
from app.services.projector import Projector

log = logging.getLogger("campusride.bootstrap")

CQL_FILE = ROOT_DIR / "infra" / "cassandra" / "schema.cql"
CYPHER_FILE = ROOT_DIR / "infra" / "neo4j" / "constraints.cypher"


def cql_statements(keyspace: str) -> list[str]:
    text = CQL_FILE.read_text(encoding="utf-8")
    text = "\n".join(ln for ln in text.splitlines() if not ln.strip().startswith("--"))
    text = re.sub(r"\bcampusride\b", keyspace, text)
    return [s.strip() for s in text.split(";") if s.strip()]


def bootstrap_cassandra(dbs: Databases, keyspace: str) -> None:
    session = wait_for(dbs.cassandra_raw_session, "cassandra")
    for stmt in cql_statements(keyspace):
        if stmt.upper().startswith("USE "):
            continue  # tabelas são criadas com nome qualificado (keyspace.tabela)
        stmt = re.sub(r"(CREATE TABLE IF NOT EXISTS )(\w+)", rf"\1{keyspace}.\2", stmt)
        session.execute(stmt, timeout=60)
    log.info("cassandra: keyspace %s e tabelas OK", keyspace)


def bootstrap_all(settings: Settings | None = None) -> None:
    settings = settings or get_settings()
    dbs = Databases.connect(settings)
    try:
        wait_for(dbs.redis.ping, "redis")
        bootstrap_cassandra(dbs, settings.cassandra_keyspace)
        ctx = AppContext(settings, dbs)
        # Espera apenas a CONEXÃO; erros de schema/permissão devem falhar na hora.
        wait_for(lambda: dbs.mongo_client.admin.command("ping"), "mongodb")
        ctx.mongo.ensure_schema()
        log.info("mongodb: coleções, validador $jsonSchema e índices OK")
        wait_for(dbs.neo4j.verify_connectivity, "neo4j")
        ctx.graph.ensure_schema(CYPHER_FILE.read_text(encoding="utf-8"))
        ctx.graph.ensure_locais()
        log.info("neo4j: constraints, índices, locais e vizinhanças OK")
        Projector(ctx).ensure_group()
        log.info("redis: consumer group do stream de eventos OK")
    finally:
        dbs.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    bootstrap_all()
    log.info("bootstrap concluído")
