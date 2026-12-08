"""MongoDB — perfis de estudantes/motoristas (documentos com estruturas aninhadas).

Coleções:
  estudantes   1 documento por estudante (_id = RA). Subdocumentos opcionais:
               preferencias, motorista.veiculo, avaliacao (resumo embutido), historico_preferencias.
  avaliacoes   1 documento por (corrida, autor). Índice único = idempotência da avaliação;
               é a fonte durável para reconstruir o ranking do Redis.
"""
from __future__ import annotations

from datetime import datetime, timezone

from pymongo import ASCENDING, DESCENDING, ReturnDocument
from pymongo.database import Database
from pymongo.errors import CollectionInvalid, DuplicateKeyError

from app.domain import CAMPI, Conflict, NotFound

VALIDADOR_ESTUDANTES = {
    "$jsonSchema": {
        "bsonType": "object",
        "required": ["_id", "nome", "email", "campus", "criado_em"],
        "properties": {
            "_id": {"bsonType": "string", "description": "RA do estudante"},
            "nome": {"bsonType": "string", "minLength": 2},
            "email": {"bsonType": "string", "pattern": "^[^@\\s]+@[^@\\s]+\\.[^@\\s]+$"},
            "campus": {"enum": CAMPI},
            "preferencias": {
                "bsonType": "object",
                "properties": {
                    "bairro_origem": {"bsonType": ["string", "null"]},
                    "horarios": {"bsonType": "array", "items": {"bsonType": "string"}},
                    "dias_semana": {"bsonType": "array", "items": {"bsonType": "string"}},
                    "estilo": {"bsonType": "array", "items": {"bsonType": "string"}},
                },
            },
            "motorista": {
                "bsonType": ["object", "null"],
                "required": ["veiculo"],
                "properties": {
                    "cnh_validada": {"bsonType": "bool"},
                    "veiculo": {
                        "bsonType": "object",
                        "required": ["placa", "modelo", "lugares"],
                        "properties": {"lugares": {"bsonType": "int", "minimum": 1, "maximum": 6}},
                    },
                },
            },
        },
        # Sem additionalProperties=false: o schema é evolutivo (novos campos não quebram nada).
    }
}


def _agora() -> datetime:
    return datetime.now(timezone.utc)


class MongoRepo:
    def __init__(self, db: Database):
        self.db = db
        self.estudantes = db["estudantes"]
        self.avaliacoes = db["avaliacoes"]

    # ------------------------------------------------------------------ setup
    def ensure_schema(self) -> None:
        try:
            self.db.create_collection("estudantes", validator=VALIDADOR_ESTUDANTES, validationLevel="moderate")
        except CollectionInvalid:
            self.db.command("collMod", "estudantes", validator=VALIDADOR_ESTUDANTES, validationLevel="moderate")
        self.estudantes.create_index("email", unique=True, name="uniq_email")
        self.estudantes.create_index([("campus", ASCENDING), ("preferencias.bairro_origem", ASCENDING)],
                                     name="campus_bairro")
        self.estudantes.create_index("motorista.veiculo.placa", unique=True, name="uniq_placa",
                                     partialFilterExpression={"motorista.veiculo.placa": {"$exists": True}})
        self.avaliacoes.create_index([("corrida_id", ASCENDING), ("autor_id", ASCENDING)], unique=True,
                                     name="uniq_avaliacao_por_corrida")
        self.avaliacoes.create_index([("motorista_id", ASCENDING), ("criada_em", DESCENDING)], name="por_motorista")

    # ------------------------------------------------------------------ estudantes
    def criar(self, doc: dict) -> dict:
        now = _agora()
        doc = {**doc, "criado_em": now, "atualizado_em": now,
               "avaliacao": {"media": None, "total": 0, "soma": 0, "ultimas": []},
               "historico_preferencias": []}
        try:
            self.estudantes.insert_one(doc)
        except DuplicateKeyError as exc:
            campo = "RA" if "_id_" in str(exc) else ("placa" if "placa" in str(exc) else "email")
            raise Conflict(f"Já existe estudante com este {campo}.") from None
        return doc

    def upsert_seed(self, doc: dict) -> None:
        """Upsert idempotente para o seed (não duplica em execuções repetidas)."""
        now = _agora()
        self.estudantes.update_one(
            {"_id": doc["_id"]},
            {"$set": {**doc, "atualizado_em": now},
             "$setOnInsert": {"criado_em": now, "historico_preferencias": [],
                              "avaliacao": {"media": None, "total": 0, "soma": 0, "ultimas": []}}},
            upsert=True,
        )

    def get(self, estudante_id: str) -> dict:
        doc = self.estudantes.find_one({"_id": estudante_id})
        if not doc:
            raise NotFound(f"Estudante '{estudante_id}' não encontrado.")
        return doc

    def get_many(self, ids: list[str]) -> dict[str, dict]:
        return {d["_id"]: d for d in self.estudantes.find({"_id": {"$in": ids}},
                                                          {"nome": 1, "campus": 1, "avaliacao.media": 1,
                                                           "avaliacao.total": 1, "motorista.veiculo": 1})}

    def listar(self, campus: str | None, motorista: bool | None, bairro: str | None, limite: int, pular: int) -> list[dict]:
        filtro: dict = {}
        if campus:
            filtro["campus"] = campus
        if bairro:
            filtro["preferencias.bairro_origem"] = bairro
        if motorista is True:
            filtro["motorista.veiculo"] = {"$exists": True}
        elif motorista is False:
            filtro["motorista.veiculo"] = {"$exists": False}
        return list(self.estudantes.find(filtro, {"historico_preferencias": 0}).sort("nome", 1).skip(pular).limit(limite))

    def atualizar(self, estudante_id: str, campos: dict) -> dict:
        atual = self.get(estudante_id)
        update: dict = {"$set": {**campos, "atualizado_em": _agora()}}
        if "preferencias" in campos and campos["preferencias"] != atual.get("preferencias"):
            # Histórico resumido das preferências anteriores (últimas 10), embutido no próprio documento.
            update["$push"] = {"historico_preferencias": {
                "$each": [{"em": _agora(), "preferencias": atual.get("preferencias")}], "$slice": -10}}
        try:
            return self.estudantes.find_one_and_update({"_id": estudante_id}, update,
                                                       return_document=ReturnDocument.AFTER)
        except DuplicateKeyError:
            raise Conflict("Email ou placa já utilizados por outro estudante.") from None

    def remover_motorista(self, estudante_id: str) -> dict:
        self.get(estudante_id)
        return self.estudantes.find_one_and_update(
            {"_id": estudante_id}, {"$unset": {"motorista": ""}, "$set": {"atualizado_em": _agora()}},
            return_document=ReturnDocument.AFTER)

    def excluir(self, estudante_id: str) -> None:
        if self.estudantes.delete_one({"_id": estudante_id}).deleted_count == 0:
            raise NotFound(f"Estudante '{estudante_id}' não encontrado.")

    # ------------------------------------------------------------------ avaliações
    def registrar_avaliacao(self, av: dict) -> dict:
        """Insere a avaliação (idempotente via índice único) e atualiza o resumo embutido no
        documento do motorista com um update em pipeline de agregação (atômico no documento)."""
        av = {**av, "_id": f"{av['corrida_id']}:{av['autor_id']}", "criada_em": _agora()}
        try:
            self.avaliacoes.insert_one(av)
        except DuplicateKeyError:
            raise Conflict("Este passageiro já avaliou esta corrida.") from None
        resumo = {"corrida_id": av["corrida_id"], "autor_id": av["autor_id"], "nota": av["nota"],
                  "comentario": av.get("comentario"), "em": av["criada_em"]}
        doc = self.estudantes.find_one_and_update(
            {"_id": av["motorista_id"]},
            [
                {"$set": {
                    "avaliacao.soma": {"$add": [{"$ifNull": ["$avaliacao.soma", 0]}, av["nota"]]},
                    "avaliacao.total": {"$add": [{"$ifNull": ["$avaliacao.total", 0]}, 1]},
                    "avaliacao.ultimas": {"$slice": [
                        {"$concatArrays": [{"$ifNull": ["$avaliacao.ultimas", []]}, [{"$literal": resumo}]]}, -5]},
                    "atualizado_em": "$$NOW",
                }},
                {"$set": {"avaliacao.media": {"$round": [{"$divide": ["$avaliacao.soma", "$avaliacao.total"]}, 2]}}},
            ],
            return_document=ReturnDocument.AFTER,
        )
        return {"avaliacao": av, "motorista_avaliacao": (doc or {}).get("avaliacao")}

    def upsert_avaliacao_seed(self, av: dict) -> bool:
        res = self.avaliacoes.update_one({"_id": f"{av['corrida_id']}:{av['autor_id']}"},
                                         {"$setOnInsert": {**av, "criada_em": _agora()}}, upsert=True)
        return res.upserted_id is not None

    def recalcular_resumos(self) -> None:
        """Recalcula avaliacao.{soma,total,media} de todos os motoristas a partir da coleção avaliacoes."""
        for g in self.avaliacoes.aggregate([{"$group": {"_id": "$motorista_id", "soma": {"$sum": "$nota"},
                                                        "total": {"$sum": 1}}}]):
            self.estudantes.update_one({"_id": g["_id"]}, {"$set": {
                "avaliacao.soma": g["soma"], "avaliacao.total": g["total"],
                "avaliacao.media": round(g["soma"] / g["total"], 2)}})

    def agregado_ranking(self) -> list[dict]:
        """Soma e quantidade de notas por (rota, motorista) — reconstrução do ranking do Redis."""
        return [{"rota": g["_id"]["rota"], "motorista_id": g["_id"]["motorista_id"], "soma": g["soma"], "n": g["n"]}
                for g in self.avaliacoes.aggregate([
                    {"$group": {"_id": {"rota": "$rota", "motorista_id": "$motorista_id"},
                                "soma": {"$sum": "$nota"}, "n": {"$sum": 1}}}])]

    def avaliacoes_do_motorista(self, motorista_id: str, limite: int = 20) -> list[dict]:
        return list(self.avaliacoes.find({"motorista_id": motorista_id}).sort("criada_em", -1).limit(limite))
