"""Caronas, geolocalização, ranking e recomendações."""
from typing import Literal

from fastapi import APIRouter, Depends, Query

from app.api.deps import get_ctx, rides
from app.context import AppContext
from app.domain import CAMPI, LOCAIS
from app.schemas import AlteracaoStatus, AvaliacaoCreate, CaronaCreate, SolicitacaoVaga
from app.services.rides import RideService

router = APIRouter()
T_CARONAS = "2. Caronas e status (Redis)"
T_GEO = "3. Geolocalização (Redis GEO)"
T_RANK = "4. Ranking (Redis Sorted Set)"
T_REC = "6. Recomendações (Neo4j)"


@router.get("/locais", tags=[T_CARONAS], summary="Catálogo de campi e bairros (origens/destinos válidos)")
def locais():
    return {"campi": CAMPI, "locais": [vars(loc) for loc in LOCAIS.values()]}


@router.post("/caronas", status_code=201, tags=[T_CARONAS],
             summary="Ofertar carona (HASH com TTL + índices GEO/ZSET + evento no Stream)")
def criar(body: CaronaCreate, svc: RideService = Depends(rides)):
    return svc.criar_carona(body.model_dump())


@router.get("/caronas", tags=[T_CARONAS], summary="Caronas disponíveis (aguardando, com vagas)")
def listar(campus: str | None = None, origem: str | None = None, destino: str | None = None,
           limite: int = Query(20, ge=1, le=100), svc: RideService = Depends(rides)):
    return svc.listar_disponiveis(campus, origem, destino, limite)


@router.get("/caronas/proximas", tags=[T_GEO], summary="Caronas com embarque perto de mim (GEOSEARCH)")
def proximas(lat: float = Query(..., examples=[-15.7642]), lon: float = Query(..., examples=[-47.8838]),
             raio_km: float = Query(3, gt=0, le=50), limite: int = Query(10, ge=1, le=50),
             ctx: AppContext = Depends(get_ctx)):
    return {"comando": f"GEOSEARCH caronas:geo FROMLONLAT {lon} {lat} BYRADIUS {raio_km} km ASC WITHDIST",
            "resultados": ctx.redis.caronas_proximas(lat, lon, raio_km, limite)}


@router.get("/motoristas/proximos", tags=[T_GEO], summary="Motoristas online perto de mim (GEOSEARCH)")
def motoristas_proximos(lat: float = Query(..., examples=[-15.7642]), lon: float = Query(..., examples=[-47.8838]),
                        raio_km: float = Query(3, gt=0, le=50), limite: int = Query(10, ge=1, le=50),
                        ctx: AppContext = Depends(get_ctx)):
    res = ctx.redis.motoristas_proximos(lat, lon, raio_km, limite)
    perfis = ctx.mongo.get_many([m["motorista_id"] for m in res])
    for m in res:
        p = perfis.get(m["motorista_id"], {})
        m["nome"] = p.get("nome")
        m["veiculo"] = (p.get("motorista") or {}).get("veiculo")
        m["avaliacao_media"] = (p.get("avaliacao") or {}).get("media")
    return {"comando": f"GEOSEARCH motoristas:geo FROMLONLAT {lon} {lat} BYRADIUS {raio_km} km ASC WITHDIST WITHCOORD",
            "resultados": res}


@router.get("/caronas/{corrida_id}", tags=[T_CARONAS],
            summary="Estado da corrida (Redis; se o TTL expirou, histórico do Cassandra)")
def obter(corrida_id: str, svc: RideService = Depends(rides)):
    return svc.obter(corrida_id)


@router.post("/caronas/{corrida_id}/solicitacoes", status_code=201, tags=[T_CARONAS],
             summary="Solicitar vaga (Lua atômico: sem overbooking)")
def solicitar(corrida_id: str, body: SolicitacaoVaga, svc: RideService = Depends(rides)):
    return svc.solicitar_vaga(corrida_id, body.passageiro_id)


@router.patch("/caronas/{corrida_id}/status", tags=[T_CARONAS],
              summary="Alterar status: aguardando → em_andamento → concluida (ou cancelada)")
def status(corrida_id: str, body: AlteracaoStatus, svc: RideService = Depends(rides)):
    return svc.alterar_status(corrida_id, body.status, body.ator_id)


@router.post("/caronas/{corrida_id}/avaliacoes", status_code=201, tags=[T_RANK],
             summary="Passageiro avalia o motorista (MongoDB + ZADD no ranking da rota)")
def avaliar(corrida_id: str, body: AvaliacaoCreate, svc: RideService = Depends(rides)):
    return svc.avaliar(corrida_id, body.autor_id, body.nota, body.comentario)


@router.get("/ranking/rotas", tags=[T_RANK], summary="Rotas que possuem ranking")
def rotas(ctx: AppContext = Depends(get_ctx)):
    return ctx.redis.rotas_com_ranking()


@router.get("/ranking/rotas/{rota}", tags=[T_RANK], summary="Ranking de motoristas da rota (ZREVRANGE)")
def ranking(rota: str, criterio: Literal["avaliacao", "corridas"] = "avaliacao",
            limite: int = Query(10, ge=1, le=100), svc: RideService = Depends(rides)):
    return svc.ranking(rota, criterio, limite)


@router.get("/recomendacoes/caronas", tags=[T_REC],
            summary="Recomendar caronas por trajeto semelhante e afinidade (Cypher)")
def recomendar(estudante_id: str, origem: str | None = None, destino: str | None = None,
               limite: int = Query(5, ge=1, le=20), svc: RideService = Depends(rides)):
    return svc.recomendar(estudante_id, origem, destino, limite)


@router.get("/recomendacoes/estudantes/{ra}/afinidades", tags=[T_REC],
            summary="Estudantes com trajetos semelhantes (parceiros de carona)")
def afinidades(ra: str, limite: int = Query(10, ge=1, le=50), svc: RideService = Depends(rides)):
    return svc.afinidades(ra, limite)
