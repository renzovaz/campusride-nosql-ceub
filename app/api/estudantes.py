"""Estudantes e motoristas — MongoDB (perfil) + Redis (localização) + Neo4j (projeção)."""
from fastapi import APIRouter, Depends, Query

from app.api.deps import estudante_out, students
from app.schemas import EstudanteCreate, EstudanteUpdate, Localizacao
from app.services.students import StudentService

router = APIRouter(prefix="/estudantes", tags=["1. Estudantes (MongoDB)"])


@router.post("", status_code=201, summary="Cadastrar estudante (documento no MongoDB)")
def criar(body: EstudanteCreate, svc: StudentService = Depends(students)):
    return estudante_out(svc.criar(body.model_dump(mode="python")))


@router.get("", summary="Listar estudantes (filtros por campus, bairro e motorista)")
def listar(campus: str | None = None, bairro: str | None = None, motorista: bool | None = None,
           limite: int = Query(20, ge=1, le=200), pular: int = Query(0, ge=0),
           svc: StudentService = Depends(students)):
    return [estudante_out(d) for d in svc.listar(campus=campus, motorista=motorista, bairro=bairro,
                                                 limite=limite, pular=pular)]


@router.get("/{ra}", summary="Consultar perfil completo")
def obter(ra: str, svc: StudentService = Depends(students)):
    return estudante_out(svc.obter(ra))


@router.patch("/{ra}", summary="Atualizar perfil, preferências ou veículo")
def atualizar(ra: str, body: EstudanteUpdate, svc: StudentService = Depends(students)):
    campos = body.model_dump(mode="python", exclude_unset=True)
    return estudante_out(svc.atualizar(ra, campos))


@router.delete("/{ra}", summary="Excluir estudante (bloqueado se houver carona ativa)")
def excluir(ra: str, svc: StudentService = Depends(students)):
    return svc.excluir(ra)


@router.get("/{ra}/avaliacoes", summary="Avaliações recebidas como motorista (MongoDB)")
def avaliacoes(ra: str, limite: int = Query(20, ge=1, le=100), svc: StudentService = Depends(students)):
    res = svc.avaliacoes(ra, limite)
    return res


@router.put("/{ra}/localizacao", tags=["3. Geolocalização (Redis GEO)"],
            summary="Motorista publica sua posição (GEOADD + heartbeat com TTL)")
def localizacao(ra: str, body: Localizacao, svc: StudentService = Depends(students)):
    return svc.atualizar_localizacao(ra, body.lat, body.lon)
