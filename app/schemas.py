"""Modelos de entrada da API (validação de formato). Regras de negócio ficam em app/domain.py."""
from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field

HORA = r"^([01]\d|2[0-3]):[0-5]\d$"


class Veiculo(BaseModel):
    placa: str = Field(..., pattern=r"^[A-Z]{3}-?\d[A-Z0-9]\d{2}$", examples=["JKL-4E21"])
    modelo: str = Field(..., min_length=2, examples=["Fiat Argo"])
    cor: str | None = Field(None, examples=["prata"])
    ano: int | None = Field(None, ge=1990, le=2030)
    lugares: int = Field(..., ge=1, le=6, description="Lugares disponíveis para passageiros")


class Motorista(BaseModel):
    cnh_validada: bool = True
    veiculo: Veiculo


class Preferencias(BaseModel):
    bairro_origem: str | None = Field(None, examples=["asa_norte"])
    horarios: list[str] = Field(default_factory=list, examples=[["07:10", "18:30"]])
    dias_semana: list[Literal["seg", "ter", "qua", "qui", "sex", "sab"]] = Field(default_factory=list)
    estilo: list[str] = Field(default_factory=list, examples=[["conversa", "musica"]],
                              description="conversa | silencio | musica | ar_condicionado | pet_friendly | nao_fumante")


class EstudanteCreate(BaseModel):
    model_config = ConfigDict(json_schema_extra={"example": {
        "ra": "22599001", "nome": "Ana Souza", "email": "ana.souza@sempreceub.example", "curso": "Ciência da Computação",
        "campus": "ceub_asa_norte",
        "preferencias": {"bairro_origem": "asa_norte", "horarios": ["07:10"], "dias_semana": ["seg", "qua"],
                         "estilo": ["conversa", "musica"]},
        "motorista": {"cnh_validada": True, "veiculo": {"placa": "JKL-4E21", "modelo": "Fiat Argo", "cor": "prata",
                                                        "ano": 2021, "lugares": 3}}}})
    ra: str = Field(..., pattern=r"^\d{6,10}$")
    nome: str = Field(..., min_length=2, max_length=120)
    email: EmailStr
    curso: str | None = None
    campus: str
    telefone: str | None = None
    preferencias: Preferencias = Field(default_factory=Preferencias)
    motorista: Motorista | None = None


class EstudanteUpdate(BaseModel):
    nome: str | None = Field(None, min_length=2, max_length=120)
    email: EmailStr | None = None
    curso: str | None = None
    campus: str | None = None
    telefone: str | None = None
    preferencias: Preferencias | None = None
    motorista: Motorista | None = Field(None, description="Envie null explicitamente para deixar de ser motorista")


class CaronaCreate(BaseModel):
    model_config = ConfigDict(json_schema_extra={"example": {
        "motorista_id": "22500118", "origem": "asa_norte", "destino": "ceub_asa_norte",
        "horario_saida": "2026-12-09T07:10:00-03:00", "vagas": 3}})
    motorista_id: str
    origem: str
    destino: str
    horario_saida: datetime
    vagas: int = Field(..., ge=1, le=6)
    lat: float | None = Field(None, ge=-90, le=90, description="Ponto de embarque (padrão: centro da origem)")
    lon: float | None = Field(None, ge=-180, le=180)


class SolicitacaoVaga(BaseModel):
    passageiro_id: str


class AlteracaoStatus(BaseModel):
    status: Literal["em_andamento", "concluida", "cancelada"]
    ator_id: str = Field(..., description="Motorista que está alterando o status")


class Localizacao(BaseModel):
    lat: float = Field(..., ge=-90, le=90, examples=[-15.7642])
    lon: float = Field(..., ge=-180, le=180, examples=[-47.8838])


class AvaliacaoCreate(BaseModel):
    autor_id: str
    nota: int = Field(..., ge=1, le=5)
    comentario: str | None = Field(None, max_length=500)
