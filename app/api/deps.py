from fastapi import Request

from app.context import AppContext
from app.services.rides import RideService
from app.services.students import StudentService


def get_ctx(request: Request) -> AppContext:
    return request.app.state.ctx


def rides(request: Request) -> RideService:
    return RideService(request.app.state.ctx)


def students(request: Request) -> StudentService:
    return StudentService(request.app.state.ctx)


def estudante_out(doc: dict) -> dict:
    """Documento MongoDB -> JSON da API (_id vira `ra`)."""
    doc = dict(doc)
    doc["ra"] = doc.pop("_id")
    return doc
