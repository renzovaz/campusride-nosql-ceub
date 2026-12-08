"""Fixtures dos testes.

Testes de integração rodam contra os BANCOS REAIS (docker compose up), mas isolados dos
dados de demonstração:
  Redis db 15 · Cassandra keyspace campusride_test · MongoDB campusride_test ·
  Neo4j (Community tem 1 banco só): IDs exclusivos dos testes, removidos no final.
Se os bancos não estiverem acessíveis, os testes de integração são PULADOS (skip), nunca simulados.
"""
from __future__ import annotations

import itertools
import logging
import os
import random
import time
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from app.config import Settings

logging.getLogger("cassandra").setLevel(logging.ERROR)


def wait_until(fn, timeout: float = 10.0, interval: float = 0.1, msg: str = "condição"):
    """Espera uma condição eventualmente verdadeira (projeções assíncronas)."""
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = fn()
        if last:
            return last
        time.sleep(interval)
    raise AssertionError(f"timeout esperando {msg}; último valor: {last!r}")


@pytest.fixture(scope="session")
def test_settings() -> Settings:
    return Settings(redis_db=15, cassandra_keyspace="campusride_test", mongo_db="campusride_test",
                    projector_idle_retry_ms=500)


@pytest.fixture(scope="session")
def infra(test_settings):
    """Cria as estruturas no ambiente de teste; pula se os bancos não estiverem no ar."""
    from app.bootstrap import bootstrap_all
    from app.db import Databases

    dbs = Databases.connect(test_settings)
    health = dbs.health()
    dbs.close()
    fora = [k for k, v in health.items() if not v["ok"]]
    if fora:
        msg = f"bancos indisponíveis para integração: {fora} — rode `docker compose up -d`"
        # No CI (CAMPUSRIDE_REQUIRE_DBS=1) banco ausente é FALHA, nunca skip: evita aprovação falsa.
        if os.environ.get("CAMPUSRIDE_REQUIRE_DBS") == "1":
            pytest.fail(msg, pytrace=False)
        pytest.skip(msg)
    bootstrap_all(test_settings)
    return test_settings


@pytest.fixture(scope="session")
def client(infra):
    from fastapi.testclient import TestClient

    from app.main import create_app

    app = create_app(infra)
    with TestClient(app) as c:
        c.app_ref = app
        ctx = app.state.ctx
        # Bancos/índices EXCLUSIVOS de teste: começam limpos a cada sessão (sem resíduos de execuções antigas).
        assert ctx.settings.mongo_db.endswith("_test") and ctx.settings.redis_db == 15
        ctx.dbs.redis.flushdb()
        ctx.mongo.estudantes.delete_many({})
        ctx.mongo.avaliacoes.delete_many({})
        ctx.graph._run("MATCH (e:Estudante) WHERE e.id STARTS WITH '97' DETACH DELETE e")
        app.state.projector.ensure_group()
        yield c
        _limpar_neo4j(ctx)


@pytest.fixture(scope="session")
def ctx(client):
    return client.app_ref.state.ctx


@pytest.fixture(scope="session")
def projector(client):
    return client.app_ref.state.projector


_CRIADOS: dict[str, set] = {"estudantes": set(), "corridas": set()}


def _limpar_neo4j(ctx):
    ctx.graph._run("MATCH (e:Estudante) WHERE e.id IN $ids DETACH DELETE e", ids=list(_CRIADOS["estudantes"]))
    ctx.graph._run("MATCH (c:Corrida) WHERE c.id IN $ids DETACH DELETE c", ids=list(_CRIADOS["corridas"]))


_SEQ = itertools.count(random.randint(0, 899_999))


def novo_ra() -> str:
    """RA único na sessão (prefixo 97 = namespace de testes; o seed usa 2250/2259)."""
    ra = f"97{next(_SEQ) % 1_000_000:06d}"
    _CRIADOS["estudantes"].add(ra)
    return ra


def registrar_corrida(cid: str) -> str:
    _CRIADOS["corridas"].add(cid)
    return cid


@pytest.fixture
def make_estudante(client):
    def _make(campus="ceub_asa_norte", bairro="asa_norte", estilo=("musica",), motorista=False, lugares=3,
              nome="Teste") -> dict:
        ra = novo_ra()
        body = {"ra": ra, "nome": f"{nome} {ra}", "email": f"t{ra}@teste.example", "campus": campus,
                "preferencias": {"bairro_origem": bairro, "estilo": list(estilo)}}
        if motorista:
            placa = f"TST-{ra[-4:]}"  # única porque deriva do RA sequencial
            body["motorista"] = {"veiculo": {"placa": placa, "modelo": "Carro Teste", "lugares": lugares}}
        r = client.post("/estudantes", json=body)
        assert r.status_code == 201, r.text
        return r.json()
    return _make


@pytest.fixture
def make_carona(client):
    def _make(motorista_id: str, origem="asa_norte", destino="ceub_asa_norte", vagas=3, minutos=30, **extra) -> dict:
        body = {"motorista_id": motorista_id, "origem": origem, "destino": destino, "vagas": vagas,
                "horario_saida": (datetime.now(timezone.utc) + timedelta(minutes=minutos)).isoformat(), **extra}
        r = client.post("/caronas", json=body)
        assert r.status_code == 201, r.text
        return {**r.json(), "id": registrar_corrida(r.json()["id"])}
    return _make


def uid() -> str:
    return registrar_corrida(str(uuid.uuid4()))
