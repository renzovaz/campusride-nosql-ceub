"""Histórico e analytics — Apache Cassandra."""
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Query

from app.api.deps import get_ctx
from app.context import AppContext
from app.domain import CAMPI, DomainError, NotFound, validar_campus

router = APIRouter(tags=["5. Histórico e analytics (Cassandra)"])


def _hoje(ctx: AppContext) -> date:
    return datetime.now(ZoneInfo(ctx.settings.timezone)).date()


@router.get("/historico/motoristas/{motorista_id}", summary="Histórico de corridas do motorista (1 partição, DESC)")
def historico_motorista(motorista_id: str, limite: int = Query(20, ge=1, le=500),
                        inicio: datetime | None = None, fim: datetime | None = None,
                        ctx: AppContext = Depends(get_ctx)):
    return {"tabela": "corridas_por_motorista", "partition_key": {"motorista_id": motorista_id},
            "cql": "SELECT * FROM corridas_por_motorista WHERE motorista_id = ? [AND data_corrida >= ? AND data_corrida < ?] LIMIT ?",
            "corridas": ctx.cass.historico_motorista(motorista_id, limite, inicio, fim)}


@router.get("/historico/corridas/{corrida_id}", summary="Linha do tempo (eventos) de uma corrida")
def historico_corrida(corrida_id: str, ctx: AppContext = Depends(get_ctx)):
    try:
        res = ctx.cass.eventos_corrida(corrida_id)
    except ValueError:
        raise DomainError("corrida_id deve ser um UUID.") from None
    if not res:
        raise NotFound("Sem histórico para esta corrida (o projetor pode ainda não ter processado o evento).")
    return {"tabela": "eventos_por_corrida", **res}


@router.get("/analytics/motoristas/{motorista_id}/resumo", summary="Indicadores do motorista (agregação de 1 partição)")
def resumo_motorista(motorista_id: str, ctx: AppContext = Depends(get_ctx)):
    return ctx.cass.resumo_motorista(motorista_id)


@router.get("/analytics/campus/{campus}/horarios", summary="Volume por horário num dia (GROUP BY hora)")
def volume_por_hora(campus: str, dia: date | None = None, ctx: AppContext = Depends(get_ctx)):
    validar_campus(campus)
    dia = dia or _hoje(ctx)
    linhas = ctx.cass.volume_por_hora(campus, dia)
    return {"tabela": "corridas_por_campus_dia", "partition_key": {"campus": campus, "dia": dia.isoformat()},
            "cql": "SELECT hora, COUNT(*), SUM(solicitacoes), SUM(vagas_total) FROM corridas_por_campus_dia "
                   "WHERE campus = ? AND dia = ? GROUP BY hora",
            "total_corridas": sum(x["corridas"] for x in linhas), "por_hora": linhas}


@router.get("/analytics/campus/{campus}", summary="Volume do campus num período (1 partição por dia)")
def volume_campus(campus: str, inicio: date | None = None, fim: date | None = None,
                  ctx: AppContext = Depends(get_ctx)):
    validar_campus(campus)
    fim = fim or _hoje(ctx)
    inicio = inicio or fim - timedelta(days=29)
    if inicio > fim or (fim - inicio).days > 92:
        raise DomainError("Período inválido (máximo de 93 dias).")
    return {"tabela": "corridas_por_campus_dia", **ctx.cass.volume_periodo(campus, inicio, fim)}


@router.get("/analytics/campi", summary="Comparativo de volume entre campi no período")
def volume_campi(inicio: date | None = None, fim: date | None = None, ctx: AppContext = Depends(get_ctx)):
    fim = fim or _hoje(ctx)
    inicio = inicio or fim - timedelta(days=29)
    if inicio > fim or (fim - inicio).days > 92:
        raise DomainError("Período inválido (máximo de 93 dias).")
    out = []
    for c in CAMPI:
        v = ctx.cass.volume_periodo(c, inicio, fim)
        pico = max(v["por_hora"], key=lambda h: h["corridas"], default=None)
        out.append({"campus": c, "total_corridas": v["total_corridas"], "total_solicitacoes": v["total_solicitacoes"],
                    "hora_de_pico": pico["hora"] if pico else None, "por_status": v["por_status"]})
    return {"inicio": inicio.isoformat(), "fim": fim.isoformat(), "gerado_em": datetime.now(timezone.utc).isoformat(),
            "campi": out}
