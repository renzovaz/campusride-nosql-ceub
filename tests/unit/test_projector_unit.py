"""Testes unitários do projetor com dublês (mocks) — isolam a política de retry/DLQ.
A integração real com Redis/Cassandra/Neo4j é testada em tests/integration."""
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

from cassandra.cluster import NoHostAvailable

from app.repositories.graph_repo import _pares
from app.services.projector import K_TENTATIVAS, Projector, _normalizar


def _projetor(cass_side_effect):
    r = MagicMock()
    r.hincrby.return_value = 1
    ctx = SimpleNamespace(
        dbs=SimpleNamespace(redis=r),
        settings=SimpleNamespace(projector_max_tentativas=1),
        cass=MagicMock(**{"aplicar_evento.side_effect": cass_side_effect}),
        graph=MagicMock(), mongo=MagicMock(),
    )
    return Projector(ctx, consumer="t"), r


EV = {"evento": json.dumps({"tipo": "status_alterado", "corrida_id": "x", "corrida": {}, "passageiros": {}})}


def test_falha_transitoria_nao_vai_para_dlq_nem_confirma():
    p, r = _projetor(NoHostAvailable("cassandra fora", {}))
    assert p._processar([("1-0", EV)]) == 0
    r.xack.assert_not_called()          # continua pendente -> será reprocessado
    r.hincrby.assert_not_called()       # não conta para a DLQ


def test_falha_permanente_vai_para_dlq_no_limite():
    p, r = _projetor(KeyError("campo faltando"))
    p._processar([("1-0", EV)])
    r.hincrby.assert_called_once_with(K_TENTATIVAS, "1-0", 1)
    pipe = r.pipeline.return_value
    assert pipe.xadd.call_args[0][0].endswith(":dlq")
    pipe.xack.assert_called_once()


def test_sucesso_confirma_com_xack():
    p, r = _projetor(None)
    assert p._processar([("1-0", EV)]) == 1
    r.pipeline.return_value.xack.assert_called_once()


def test_normaliza_tabela_lua_vazia():
    assert _normalizar({"passageiros": {}})["passageiros"] == []


def test_pares_de_afinidade_sem_repeticao():
    assert _pares(["b", "a", "c", "a"]) == [["a", "b"], ["a", "c"], ["b", "c"]]
