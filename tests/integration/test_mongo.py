"""MongoDB real: CRUD de perfis, validador $jsonSchema, índices únicos, subdocumentos."""
import pytest
from pymongo.errors import WriteError

from tests.conftest import novo_ra


def test_crud_de_estudante(client, ctx, make_estudante):
    e = make_estudante(motorista=True, lugares=4)
    doc = ctx.mongo.estudantes.find_one({"_id": e["ra"]})          # leitura direta no MongoDB
    assert doc["motorista"]["veiculo"]["lugares"] == 4
    assert doc["avaliacao"] == {"media": None, "total": 0, "soma": 0, "ultimas": []}

    r = client.patch(f"/estudantes/{e['ra']}", json={"preferencias": {"bairro_origem": "asa_sul",
                                                                       "estilo": ["silencio"]}})
    assert r.status_code == 200
    doc = ctx.mongo.estudantes.find_one({"_id": e["ra"]})
    assert doc["preferencias"]["bairro_origem"] == "asa_sul"
    # histórico resumido de preferências fica embutido no documento
    assert doc["historico_preferencias"][-1]["preferencias"]["bairro_origem"] == "asa_norte"

    lista = client.get("/estudantes", params={"bairro": "asa_sul", "motorista": True, "limite": 200}).json()
    assert e["ra"] in [x["ra"] for x in lista]

    assert client.patch(f"/estudantes/{e['ra']}", json={"motorista": None}).status_code == 200
    assert "motorista" not in ctx.mongo.estudantes.find_one({"_id": e["ra"]})

    assert client.delete(f"/estudantes/{e['ra']}").status_code == 200
    assert ctx.mongo.estudantes.find_one({"_id": e["ra"]}) is None
    assert client.get(f"/estudantes/{e['ra']}").status_code == 404


def test_email_e_ra_unicos(client, make_estudante):
    e = make_estudante()
    dup = {"ra": novo_ra(), "nome": "Dup", "email": e["email"], "campus": "ceub_asa_norte"}
    assert client.post("/estudantes", json=dup).status_code == 409
    dup2 = {"ra": e["ra"], "nome": "Dup", "email": "outro@teste.example", "campus": "ceub_asa_norte"}
    assert client.post("/estudantes", json=dup2).status_code == 409


def test_regras_de_perfil(client):
    base = {"ra": novo_ra(), "nome": "X Y", "email": "xy@teste.example"}
    assert client.post("/estudantes", json={**base, "campus": "unb"}).status_code == 422
    assert client.post("/estudantes", json={**base, "campus": "ceub_asa_norte",
                                            "preferencias": {"estilo": ["conversa", "silencio"]}}).status_code == 422


def test_validador_jsonschema_do_banco_rejeita_documento_invalido(ctx):
    """Mesmo escrevendo direto no banco (sem a API), o MongoDB aplica o $jsonSchema."""
    with pytest.raises(WriteError):
        ctx.mongo.estudantes.insert_one({"_id": novo_ra(), "nome": "Sem campus", "email": "a@b.co",
                                         "criado_em": None})
    with pytest.raises(WriteError):
        ctx.mongo.estudantes.insert_one({"_id": novo_ra(), "nome": "Carro grande", "email": "c@d.co",
                                         "campus": "ceub_asa_norte", "criado_em": None,
                                         "motorista": {"veiculo": {"placa": "AAA-0000", "modelo": "Van",
                                                                   "lugares": 12}}})


def test_schema_flexivel_aceita_campos_novos(ctx):
    ra = novo_ra()
    ctx.mongo.estudantes.insert_one({"_id": ra, "nome": "Flex", "email": f"{ra}@flex.example",
                                     "campus": "ceub_asa_norte", "criado_em": None,
                                     "acessibilidade": {"cadeirante": True}})
    assert ctx.mongo.estudantes.find_one({"_id": ra})["acessibilidade"]["cadeirante"] is True
    ctx.mongo.estudantes.delete_one({"_id": ra})
