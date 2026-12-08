"""Saúde, tempo real (WebSocket), administração e evidências para a demonstração."""
import asyncio
import hmac
import json
from pathlib import Path

from fastapi import APIRouter, Depends, Header, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse

from app.api.deps import get_ctx, rides
from app.context import AppContext
from app.domain import DomainError
from app.repositories.redis_repo import CANAL_GERAL, canal_corrida
from app.services.rides import RideService

router = APIRouter()
T_SIS = "0. Sistema"
T_RT = "7. Tempo real (Redis Pub/Sub + WebSocket)"
T_ADM = "8. Administração e evidências"


def exigir_admin(request: Request, x_admin_token: str | None = Header(None)) -> None:
    """Rotas administrativas: se ADMIN_TOKEN estiver configurado (deploy público), exige o cabeçalho."""
    token = request.app.state.ctx.settings.admin_token
    if token and not hmac.compare_digest(x_admin_token or "", token):
        raise DomainError("Operação administrativa: requer cabeçalho X-Admin-Token válido.", status_code=403)


@router.get("/health", tags=[T_SIS], summary="Conectividade com os quatro bancos")
def health(ctx: AppContext = Depends(get_ctx)):
    res = ctx.dbs.health()
    ok = all(v["ok"] for v in res.values())
    return JSONResponse(status_code=200 if ok else 503, content={"status": "ok" if ok else "degradado", "bancos": res})


@router.get("/demo", tags=[T_RT], summary="Página que mostra eventos em tempo real via WebSocket",
            response_class=HTMLResponse)
def demo_page():
    return HTMLResponse((Path(__file__).resolve().parent.parent / "static" / "realtime.html").read_text("utf-8"))


async def _relay(ws: WebSocket, canal: str):
    """Assina um canal Redis Pub/Sub e repassa cada mensagem ao cliente WebSocket."""
    await ws.accept()
    pubsub = ws.app.state.aredis.pubsub(ignore_subscribe_messages=True)
    await pubsub.subscribe(canal)
    await ws.send_json({"tipo": "inscrito", "canal": canal})

    async def cliente_fechou():
        try:
            while True:
                await ws.receive_text()
        except WebSocketDisconnect:
            return

    fechou = asyncio.create_task(cliente_fechou())
    try:
        while not fechou.done():
            msg = await pubsub.get_message(timeout=1.0)
            if msg:
                await ws.send_text(msg["data"])
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        fechou.cancel()
        await pubsub.unsubscribe(canal)
        await pubsub.aclose()


@router.websocket("/ws/corridas")
async def ws_todas(ws: WebSocket):
    await _relay(ws, CANAL_GERAL)


@router.websocket("/ws/corridas/{corrida_id}")
async def ws_corrida(ws: WebSocket, corrida_id: str):
    await _relay(ws, canal_corrida(corrida_id))


@router.get("/admin/projetor", tags=[T_ADM], summary="Estado do Stream de eventos (pendentes, DLQ)")
def projetor_status(request: Request):
    return request.app.state.projector.status()


@router.post("/admin/projetor/drenar", tags=[T_ADM], summary="Processa já os eventos pendentes (Cassandra/Neo4j)")
def projetor_drenar(request: Request):
    return request.app.state.projector.drenar(timeout=15)


@router.post("/admin/projetor/dlq/reprocessar", tags=[T_ADM], summary="Devolve eventos da DLQ ao stream",
             dependencies=[Depends(exigir_admin)])
def projetor_dlq(request: Request):
    return {"reenfileirados": request.app.state.projector.reprocessar_dlq()}


@router.post("/admin/ranking/reconstruir", tags=[T_ADM],
             summary="Reconstrói os Sorted Sets a partir do MongoDB (avaliações) e Cassandra (corridas)",
             dependencies=[Depends(exigir_admin)])
def reconstruir_ranking(svc: RideService = Depends(rides)):
    return svc.reconstruir_ranking()


@router.post("/admin/reconciliar/grafo", tags=[T_ADM],
             summary="Ressincroniza todos os perfis do MongoDB para o Neo4j",
             dependencies=[Depends(exigir_admin)])
def reconciliar_grafo(ctx: AppContext = Depends(get_ctx)):
    n = 0
    for doc in ctx.mongo.estudantes.find({}):
        ctx.graph.upsert_estudante(doc)
        n += 1
    return {"perfis_sincronizados": n}


@router.get("/admin/neo4j/estatisticas", tags=[T_ADM], summary="Contagem de nós e relacionamentos no grafo")
def neo4j_stats(ctx: AppContext = Depends(get_ctx)):
    return ctx.graph.estatisticas()


@router.get("/demo/corridas/{corrida_id}/evidencias", tags=[T_ADM],
            summary="O que CADA banco guarda sobre a corrida (prova da integração)")
def evidencias(corrida_id: str, svc: RideService = Depends(rides)):
    return json.loads(json.dumps(svc.evidencias(corrida_id), default=str))
