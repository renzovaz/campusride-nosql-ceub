"""CampusRide — API FastAPI. Swagger em /docs."""
from __future__ import annotations

import logging
import time
from contextlib import asynccontextmanager

import redis.asyncio as aredis
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse

from app.api import caronas, estudantes, historico, sistema
from app.config import Settings, get_settings
from app.context import AppContext
from app.db import wait_for
from app.domain import DomainError
from app.services.projector import Projector

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

DESCRICAO = """
**CampusRide** — carona solidária universitária com arquitetura NoSQL poliglota.

| Operação | Banco |
|---|---|
| Perfil de estudante e veículo | **MongoDB** |
| Estado atual da corrida, busca geoespacial, ranking, Pub/Sub | **Redis** |
| Histórico de corridas e analytics por motorista/campus | **Cassandra** |
| Relacionamentos e recomendações | **Neo4j** |

Tempo real: abra `/demo` no navegador (WebSocket ligado ao Redis Pub/Sub).
"""


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        ctx = AppContext(settings)
        wait_for(lambda: ctx.cass, "cassandra (keyspace)", timeout=120)
        app.state.ctx = ctx
        app.state.aredis = aredis.Redis(host=settings.redis_host, port=settings.redis_port,
                                        password=settings.redis_password, db=settings.redis_db,
                                        decode_responses=True)
        app.state.projector = Projector(ctx)
        if settings.projector_enabled:
            app.state.projector.start()
        else:
            app.state.projector.ensure_group()
        yield
        app.state.projector.stop()
        await app.state.aredis.aclose()
        ctx.close()

    app = FastAPI(title="CampusRide API", version="2.0.0", description=DESCRICAO, lifespan=lifespan)

    if settings.rate_limit_por_minuto > 0:
        limite = settings.rate_limit_por_minuto

        @app.middleware("http")
        async def rate_limit(request: Request, call_next):
            """Limite simples por IP (janela fixa de 1 min) com INCR+EXPIRE no próprio Redis.
            Atrás de proxy, o IP vem de X-Forwarded-For (uvicorn --proxy-headers)."""
            if request.url.path == "/health":
                return await call_next(request)
            ip = request.client.host if request.client else "desconhecido"
            chave = f"ratelimit:{ip}:{int(time.time() // 60)}"
            try:
                n = await app.state.aredis.incr(chave)
                if n == 1:
                    await app.state.aredis.expire(chave, 70)
            except Exception:  # fail-open: o limitador nunca derruba a API
                return await call_next(request)
            if n > limite:
                return JSONResponse(status_code=429, headers={"Retry-After": "60"},
                                    content={"detail": f"Limite de {limite} requisições por minuto excedido."})
            return await call_next(request)

    @app.exception_handler(DomainError)
    async def domain_error(_: Request, exc: DomainError):
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.message})

    @app.get("/", include_in_schema=False)
    def root():
        return RedirectResponse("/docs")

    for r in (sistema.router, estudantes.router, caronas.router, historico.router):
        app.include_router(r)
    return app


app = create_app()
