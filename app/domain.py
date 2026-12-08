"""Regras de negócio puras do CampusRide (sem acesso a banco).

Tudo aqui é determinístico e coberto por testes unitários (tests/unit).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from enum import StrEnum
from zoneinfo import ZoneInfo


class DomainError(Exception):
    """Violação de regra de negócio (mapeada para HTTP 4xx pela API)."""

    status_code = 422

    def __init__(self, message: str, status_code: int | None = None):
        super().__init__(message)
        self.message = message
        if status_code is not None:
            self.status_code = status_code


class NotFound(DomainError):
    status_code = 404


class Conflict(DomainError):
    status_code = 409


# --------------------------------------------------------------------------- locais
@dataclass(frozen=True)
class Local:
    id: str
    nome: str
    tipo: str  # "campus" | "bairro"
    lat: float
    lon: float


# Catálogo de referência (coordenadas aproximadas no DF). Espelhado no Neo4j como nós :Local.
LOCAIS: dict[str, Local] = {
    loc.id: loc
    for loc in [
        Local("ceub_asa_norte", "CEUB — Campus Asa Norte", "campus", -15.7672, -47.8925),
        Local("ceub_taguatinga", "CEUB — Campus Taguatinga", "campus", -15.8412, -48.0408),
        Local("asa_norte", "Asa Norte", "bairro", -15.7608, -47.8830),
        Local("asa_sul", "Asa Sul", "bairro", -15.8150, -47.9020),
        Local("noroeste", "Noroeste", "bairro", -15.7440, -47.9130),
        Local("lago_norte", "Lago Norte", "bairro", -15.7300, -47.8500),
        Local("sobradinho", "Sobradinho", "bairro", -15.6530, -47.7900),
        Local("sudoeste", "Sudoeste", "bairro", -15.7980, -47.9250),
        Local("cruzeiro", "Cruzeiro", "bairro", -15.7910, -47.9400),
        Local("guara", "Guará", "bairro", -15.8230, -47.9770),
        Local("aguas_claras", "Águas Claras", "bairro", -15.8390, -48.0270),
        Local("vicente_pires", "Vicente Pires", "bairro", -15.8030, -48.0280),
        Local("taguatinga_centro", "Taguatinga Centro", "bairro", -15.8330, -48.0560),
        Local("ceilandia", "Ceilândia", "bairro", -15.8190, -48.1080),
        Local("samambaia", "Samambaia", "bairro", -15.8760, -48.0870),
    ]
}

# Vizinhança entre locais (aresta :VIZINHO_DE no Neo4j) — base para "trajetos semelhantes".
VIZINHANCAS: list[tuple[str, str]] = [
    ("asa_norte", "noroeste"), ("asa_norte", "lago_norte"), ("asa_norte", "asa_sul"),
    ("asa_norte", "ceub_asa_norte"), ("noroeste", "ceub_asa_norte"),
    ("asa_sul", "sudoeste"), ("sudoeste", "cruzeiro"), ("sudoeste", "noroeste"),
    ("cruzeiro", "guara"), ("lago_norte", "sobradinho"),
    ("guara", "aguas_claras"), ("aguas_claras", "taguatinga_centro"),
    ("aguas_claras", "vicente_pires"), ("vicente_pires", "taguatinga_centro"),
    ("taguatinga_centro", "ceilandia"), ("taguatinga_centro", "samambaia"),
    ("aguas_claras", "ceub_taguatinga"), ("taguatinga_centro", "ceub_taguatinga"),
]

CAMPI = [loc.id for loc in LOCAIS.values() if loc.tipo == "campus"]

PREFERENCIAS_VALIDAS = {"conversa", "silencio", "musica", "ar_condicionado", "pet_friendly", "nao_fumante"}


def get_local(local_id: str) -> Local:
    try:
        return LOCAIS[local_id]
    except KeyError:
        raise DomainError(f"Local desconhecido: '{local_id}'. Válidos: {sorted(LOCAIS)}") from None


def validar_campus(campus_id: str) -> str:
    if campus_id not in CAMPI:
        raise DomainError(f"Campus inválido: '{campus_id}'. Válidos: {CAMPI}")
    return campus_id


def rota_id(origem: str, destino: str) -> str:
    """Identificador estável da rota, usado em chaves Redis (ranking:rota:<rota>) e no grafo."""
    return f"{origem}-{destino}"


def resolver_rota(origem: str, destino: str) -> tuple[str, str]:
    """Valida origem/destino e retorna (rota_id, campus de referência).

    Regra: o CampusRide é um app de carona *universitária*; toda carona tem pelo
    menos uma ponta em um campus. O campus de referência (para analytics) é o destino
    quando o destino é campus; caso contrário, a origem.
    """
    o, d = get_local(origem), get_local(destino)
    if o.id == d.id:
        raise DomainError("Origem e destino devem ser diferentes.")
    if d.tipo == "campus":
        campus = d.id
    elif o.tipo == "campus":
        campus = o.id
    else:
        raise DomainError("A carona precisa ter origem ou destino em um campus.")
    return rota_id(o.id, d.id), campus


# --------------------------------------------------------------------------- status
class Status(StrEnum):
    AGUARDANDO = "aguardando"
    EM_ANDAMENTO = "em_andamento"
    CONCLUIDA = "concluida"
    CANCELADA = "cancelada"
    EXPIRADA = "expirada"  # atribuído pelo sistema quando o TTL do Redis expira


# Máquina de estados: aguardando -> em_andamento -> concluida (fluxo do Marco 1),
# com cancelamento permitido apenas antes de iniciar.
TRANSICOES: dict[Status, set[Status]] = {
    Status.AGUARDANDO: {Status.EM_ANDAMENTO, Status.CANCELADA},
    Status.EM_ANDAMENTO: {Status.CONCLUIDA},
    Status.CONCLUIDA: set(),
    Status.CANCELADA: set(),
    Status.EXPIRADA: set(),
}
STATUS_FINAIS = {Status.CONCLUIDA, Status.CANCELADA, Status.EXPIRADA}
STATUS_ATIVOS = {Status.AGUARDANDO, Status.EM_ANDAMENTO}


def validar_transicao(atual: str, novo: str) -> None:
    try:
        a, n = Status(atual), Status(novo)
    except ValueError as exc:
        raise DomainError(f"Status inválido: {exc}") from None
    if n not in TRANSICOES[a]:
        permitidos = sorted(s.value for s in TRANSICOES[a]) or ["nenhum (status final)"]
        raise Conflict(f"Transição inválida: {a.value} -> {n.value}. Permitidas a partir de {a.value}: {permitidos}")


# --------------------------------------------------------------------------- caronas
MAX_VAGAS = 6
ANTECEDENCIA_MAXIMA = timedelta(days=7)
TOLERANCIA_ATRASO = timedelta(minutes=30)


def validar_vagas(vagas: int, lugares_veiculo: int) -> None:
    if not 1 <= vagas <= MAX_VAGAS:
        raise DomainError(f"Vagas deve estar entre 1 e {MAX_VAGAS}.")
    if vagas > lugares_veiculo:
        raise DomainError(f"O veículo tem {lugares_veiculo} lugares para passageiros; não é possível ofertar {vagas} vagas.")


def validar_horario_saida(horario: datetime, agora: datetime | None = None) -> datetime:
    """Normaliza para UTC e garante uma janela razoável (até 7 dias à frente)."""
    agora = agora or datetime.now(timezone.utc)
    if horario.tzinfo is None:
        raise DomainError("horario_saida deve conter fuso horário (ex.: 2026-12-08T07:30:00-03:00).")
    h = horario.astimezone(timezone.utc)
    if h < agora - TOLERANCIA_ATRASO:
        raise DomainError("horario_saida está no passado.")
    if h > agora + ANTECEDENCIA_MAXIMA:
        raise DomainError("Caronas podem ser ofertadas com no máximo 7 dias de antecedência.")
    return h


def bucket_analitico(instante: datetime, tz: str) -> tuple[date, int]:
    """(dia, hora) no fuso do campus — chave de partição/clustering do analytics."""
    local = instante.astimezone(ZoneInfo(tz))
    return local.date(), local.hour


def validar_nota(nota: int) -> None:
    if not 1 <= nota <= 5:
        raise DomainError("A nota deve estar entre 1 e 5.")


def validar_preferencias(prefs: list[str]) -> list[str]:
    invalidas = set(prefs) - PREFERENCIAS_VALIDAS
    if invalidas:
        raise DomainError(f"Preferências inválidas: {sorted(invalidas)}. Válidas: {sorted(PREFERENCIAS_VALIDAS)}")
    if "conversa" in prefs and "silencio" in prefs:
        raise DomainError("Preferências 'conversa' e 'silencio' são mutuamente exclusivas.")
    return sorted(set(prefs))
