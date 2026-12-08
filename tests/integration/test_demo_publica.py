"""Proteções da versão pública (ligadas por variável de ambiente; desligadas no desenvolvimento)."""
import pytest
from fastapi.testclient import TestClient

from app.main import create_app


@pytest.fixture
def publico(infra):
    s = infra.model_copy(update={"rate_limit_por_minuto": 5, "admin_token": "segredo-de-teste",
                                 "perfis_protegidos_prefixo": "22500", "projector_enabled": False,
                                 "expiry_listener_enabled": False})
    with TestClient(create_app(s)) as c:
        r = c.app.state.ctx.dbs.redis  # db 15 (testes): zera contadores de execuções anteriores
        for k in r.scan_iter(match="ratelimit:*"):
            r.delete(k)
        yield c


def test_rate_limit_por_ip_retorna_429(publico):
    codigos = [publico.get("/locais").status_code for _ in range(7)]
    assert codigos[:5] == [200] * 5 and codigos[-1] == 429
    assert publico.get("/health").status_code in (200, 503)  # health não é limitado


def test_rotas_administrativas_exigem_token(infra):
    s = infra.model_copy(update={"admin_token": "segredo-de-teste", "projector_enabled": False,
                                 "expiry_listener_enabled": False})
    with TestClient(create_app(s)) as c:
        assert c.post("/admin/reconciliar/grafo").status_code == 403
        assert c.post("/admin/ranking/reconstruir", headers={"X-Admin-Token": "errado"}).status_code == 403
        assert c.post("/admin/projetor/dlq/reprocessar", headers={"X-Admin-Token": "segredo-de-teste"}).status_code == 200


def test_perfis_do_seed_sao_protegidos(infra, client):
    s = infra.model_copy(update={"perfis_protegidos_prefixo": "22500", "projector_enabled": False,
                                 "expiry_listener_enabled": False})
    with TestClient(create_app(s)) as c:
        assert c.delete("/estudantes/22500118").status_code == 403
        assert c.patch("/estudantes/22500118", json={"nome": "Invasor"}).status_code == 403
