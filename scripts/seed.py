"""Popula os quatro bancos com dados fictícios e coerentes para a demonstração.

    python -m scripts.seed              # idempotente: pode rodar várias vezes sem duplicar
    python -m scripts.seed --reset      # apaga os dados do CampusRide nos 4 bancos antes
    python -m scripts.seed --posicoes   # só renova a posição GEO dos motoristas (heartbeat TTL 5 min)
    python -m scripts.seed --renovar    # posições + caronas "ao vivo" da janela atual (usado pelo
                                        # serviço demo-refresher do deploy público a cada 4 min)

Idempotência:
  * MongoDB: upsert por _id (RA) e avaliações com _id = "<corrida>:<autor>";
  * Cassandra/Neo4j: corridas históricas com UUID determinístico (uuid5 de data+motorista+slot)
    gravadas pelo MESMO código idempotente do projetor;
  * Redis: caronas "ao vivo" com UUID determinístico por janela de 4 h (data + hora//4) — se já
    existem (no Redis ou no histórico), não são recriadas;
    ranking reconstruído a partir do MongoDB/Cassandra (resultado determinístico).
Todos os nomes, RAs, e-mails e placas são fictícios.
"""
from __future__ import annotations

import argparse
import logging
import random
import uuid
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from app.bootstrap import bootstrap_all
from app.config import get_settings
from app.context import AppContext
from app.domain import LOCAIS, VIZINHANCAS, rota_id
from app.services.projector import Projector
from app.services.rides import RideService

log = logging.getLogger("campusride.seed")
NS = uuid.UUID("6f1c2a4e-0b7d-4c1e-9a55-ca3b05e1de00")
DIAS_HISTORICO = 30

# (RA, nome, campus, bairro, estilo, veiculo | None, qualidade média do motorista)
MOTORISTAS = [
    ("22500118", "Carlos Henrique Lima", "ceub_asa_norte", "asa_norte", ["conversa", "musica"],
     ("JKA-1B18", "Fiat Argo", "prata", 2021, 3), 4.8),
    ("22500204", "Fernanda Rocha", "ceub_asa_norte", "noroeste", ["musica", "ar_condicionado"],
     ("PAZ-2C04", "Hyundai HB20", "branco", 2022, 4), 4.6),
    ("22500097", "Rafael Costa", "ceub_asa_norte", "lago_norte", ["silencio", "nao_fumante"],
     ("OVN-0D97", "VW Polo", "preto", 2020, 3), 4.5),
    ("22500131", "Juliana Martins", "ceub_asa_norte", "asa_sul", ["conversa", "pet_friendly"],
     ("JJK-3E31", "Chevrolet Onix", "vermelho", 2023, 4), 4.3),
    ("22500142", "Thiago Alves", "ceub_asa_norte", "sudoeste", ["musica"],
     ("PBR-4F42", "Renault Kwid", "branco", 2019, 3), 4.0),
    ("22500153", "Marina Duarte", "ceub_asa_norte", "sobradinho", ["conversa", "ar_condicionado"],
     ("JHT-5G53", "Toyota Yaris", "cinza", 2022, 4), 4.7),
    ("22500164", "Lucas Pereira", "ceub_asa_norte", "cruzeiro", ["silencio"],
     ("OUT-6H64", "Fiat Mobi", "prata", 2018, 3), 3.9),
    ("22500175", "Patrícia Gomes", "ceub_taguatinga", "aguas_claras", ["conversa", "musica"],
     ("PAA-7I75", "Honda City", "preto", 2021, 4), 4.9),
    ("22500186", "Bruno Carvalho", "ceub_taguatinga", "taguatinga_centro", ["musica", "nao_fumante"],
     ("JGU-8J86", "Nissan Versa", "branco", 2020, 4), 4.4),
    ("22500197", "Aline Ribeiro", "ceub_taguatinga", "ceilandia", ["conversa"],
     ("OVC-9K97", "Chevrolet Prisma", "prata", 2019, 3), 4.2),
    ("22500208", "Diego Nascimento", "ceub_taguatinga", "samambaia", ["silencio", "ar_condicionado"],
     ("PBS-0L08", "Peugeot 208", "azul", 2022, 3), 4.6),
    ("22500219", "Camila Freitas", "ceub_taguatinga", "vicente_pires", ["musica", "pet_friendly"],
     ("JKV-1M19", "Jeep Renegade", "verde", 2021, 4), 4.1),
    ("22500220", "Gustavo Mendes", "ceub_taguatinga", "guara", ["conversa"],
     ("OVG-2N20", "VW Gol", "branco", 2017, 3), 3.8),
]

PASSAGEIROS = [
    ("22500301", "Beatriz Oliveira", "ceub_asa_norte", "noroeste", ["conversa", "musica"]),
    ("22500302", "Pedro Santos", "ceub_asa_norte", "asa_norte", ["musica"]),
    ("22500303", "Larissa Fernandes", "ceub_asa_norte", "asa_norte", ["silencio"]),
    ("22500304", "Mateus Araújo", "ceub_asa_norte", "asa_sul", ["conversa"]),
    ("22500305", "Gabriela Teixeira", "ceub_asa_norte", "lago_norte", ["musica", "ar_condicionado"]),
    ("22500306", "Felipe Barbosa", "ceub_asa_norte", "sudoeste", ["nao_fumante"]),
    ("22500307", "Isabela Moreira", "ceub_asa_norte", "sobradinho", ["conversa", "pet_friendly"]),
    ("22500308", "Rodrigo Cardoso", "ceub_asa_norte", "cruzeiro", ["silencio"]),
    ("22500309", "Amanda Correia", "ceub_asa_norte", "noroeste", ["musica"]),
    ("22500310", "Vinícius Rezende", "ceub_asa_norte", "asa_norte", ["conversa", "musica"]),
    ("22500311", "Letícia Campos", "ceub_asa_norte", "asa_sul", ["ar_condicionado"]),
    ("22500312", "Eduardo Pinto", "ceub_asa_norte", "lago_norte", ["silencio", "nao_fumante"]),
    ("22500313", "Natália Vieira", "ceub_asa_norte", "asa_norte", ["pet_friendly"]),
    ("22500314", "Henrique Lopes", "ceub_asa_norte", "noroeste", ["conversa"]),
    ("22500315", "Sofia Cunha", "ceub_asa_norte", "sudoeste", ["musica"]),
    ("22500316", "André Monteiro", "ceub_taguatinga", "aguas_claras", ["conversa"]),
    ("22500317", "Carolina Dias", "ceub_taguatinga", "aguas_claras", ["musica", "ar_condicionado"]),
    ("22500318", "Leonardo Farias", "ceub_taguatinga", "taguatinga_centro", ["silencio"]),
    ("22500319", "Mariana Azevedo", "ceub_taguatinga", "ceilandia", ["conversa", "musica"]),
    ("22500320", "João Victor Melo", "ceub_taguatinga", "samambaia", ["nao_fumante"]),
    ("22500321", "Bianca Ramos", "ceub_taguatinga", "vicente_pires", ["pet_friendly"]),
    ("22500322", "Caio Moura", "ceub_taguatinga", "guara", ["musica"]),
    ("22500323", "Yasmin Castro", "ceub_taguatinga", "taguatinga_centro", ["conversa"]),
    ("22500324", "Otávio Nunes", "ceub_taguatinga", "ceilandia", ["silencio"]),
    ("22500325", "Lívia Batista", "ceub_taguatinga", "aguas_claras", ["musica"]),
    ("22500326", "Daniel Prado", "ceub_taguatinga", "samambaia", ["conversa", "ar_condicionado"]),
]

HORARIOS_IDA = [(7, 0), (7, 20), (7, 40), (12, 50), (18, 40)]
HORARIOS_VOLTA = [(11, 50), (12, 10), (17, 30), (22, 20)]
COMENTARIOS = {5: ["Pontual e muito educado!", "Ótima viagem.", "Carro limpo, recomendo."],
               4: ["Tudo certo.", "Boa carona.", None], 3: ["Atrasou um pouco.", None],
               2: ["Atrasou bastante."], 1: ["Não compareceu no ponto combinado."]}


def _vizinhos(local: str) -> set[str]:
    return {b for a, b in VIZINHANCAS if a == local} | {a for a, b in VIZINHANCAS if b == local}


def _uid(*parts) -> str:
    return str(uuid.uuid5(NS, "|".join(map(str, parts))))


def _ev(tipo, cid, corrida, passageiros, quando: datetime, ator, st_ant, st_novo, slot):
    return {"evento_id": _uid("ev", cid, tipo, slot), "tipo": tipo, "corrida_id": cid,
            "ts_us": int(quando.timestamp() * 1_000_000), "ocorrido_em": quando.isoformat(), "ator_id": ator,
            "status_anterior": st_ant, "status_novo": st_novo, "corrida": dict(corrida),
            "passageiros": list(passageiros)}


# ----------------------------------------------------------------------------- etapas
def reset(ctx: AppContext) -> None:
    s = ctx.settings
    ctx.dbs.redis.flushdb()
    for t in ("corridas_por_motorista", "corridas_por_campus_dia", "eventos_por_corrida"):
        ctx.dbs.cassandra.execute(f"TRUNCATE {s.cassandra_keyspace}.{t}", timeout=60)
    ctx.mongo.estudantes.delete_many({})
    ctx.mongo.avaliacoes.delete_many({})
    ctx.graph._run("MATCH (n) WHERE NOT n:Local DETACH DELETE n")
    log.info("reset: dados do CampusRide removidos dos 4 bancos")


def seed_estudantes(ctx: AppContext) -> None:
    for ra, nome, campus, bairro, estilo, v, _q in MOTORISTAS:
        doc = _perfil(ra, nome, campus, bairro, estilo)
        doc["motorista"] = {"cnh_validada": True, "veiculo": {"placa": v[0], "modelo": v[1], "cor": v[2],
                                                              "ano": v[3], "lugares": v[4]}}
        ctx.mongo.upsert_seed(doc)
    for ra, nome, campus, bairro, estilo in PASSAGEIROS:
        ctx.mongo.upsert_seed(_perfil(ra, nome, campus, bairro, estilo))
        ctx.mongo.estudantes.update_one({"_id": ra}, {"$unset": {"motorista": ""}})
    for doc in ctx.mongo.estudantes.find({"_id": {"$in": [m[0] for m in MOTORISTAS] + [p[0] for p in PASSAGEIROS]}}):
        ctx.graph.upsert_estudante(doc)  # projeção síncrona no seed
    log.info("mongodb/neo4j: %d motoristas e %d passageiros", len(MOTORISTAS), len(PASSAGEIROS))


def _perfil(ra, nome, campus, bairro, estilo) -> dict:
    primeiro, *resto = nome.lower().replace("í", "i").replace("á", "a").replace("ú", "u").replace("ó", "o") \
        .replace("â", "a").replace("ô", "o").replace("é", "e").replace("ç", "c").split()
    manha = random.Random(ra).choice(["07:00", "07:20", "07:40"])
    return {"_id": ra, "nome": nome, "email": f"{primeiro}.{resto[-1]}.{ra[-3:]}@sempreceub.example",
            "curso": random.Random(ra + "c").choice(["Ciência da Computação", "Direito", "Medicina", "Arquitetura",
                                                     "Administração", "Psicologia", "Engenharia Civil"]),
            "campus": campus,
            "preferencias": {"bairro_origem": bairro, "horarios": [manha, "18:30"],
                             "dias_semana": ["seg", "ter", "qua", "qui", "sex"], "estilo": sorted(estilo)}}


def seed_historico(ctx: AppContext, hoje: date, tz: ZoneInfo) -> list[dict]:
    """Corridas dos últimos 30 dias, gravadas no Cassandra e no Neo4j pelo código idempotente do projetor."""
    passageiros_por_campus: dict[str, list] = {}
    for p in PASSAGEIROS:
        passageiros_por_campus.setdefault(p[2], []).append(p)
    avaliacoes, total = [], 0
    for delta in range(DIAS_HISTORICO, 0, -1):
        dia = hoje - timedelta(days=delta)
        if dia.weekday() == 6:  # domingo sem aula
            continue
        for ra, nome, campus, bairro, _e, v, qualidade in MOTORISTAS:
            rng = random.Random(f"{dia}|{ra}")
            if rng.random() < 0.45 or (dia.weekday() == 5 and rng.random() < 0.7):
                continue
            for slot, ida in enumerate([True, False]):
                if not ida and rng.random() < 0.5:
                    continue
                h, mi = rng.choice(HORARIOS_IDA if ida else HORARIOS_VOLTA)
                saida = datetime.combine(dia, time(h, mi), tz).astimezone(timezone.utc)
                # 40% das vezes o motorista parte/chega de um bairro vizinho (ex.: 204 e 097 também
                # fazem Asa Norte -> CEUB), o que cria rotas com vários motoristas competindo no ranking.
                vizinhos = sorted(v for v in _vizinhos(bairro) if LOCAIS[v].tipo == "bairro")
                ponto = rng.choice(vizinhos) if vizinhos and rng.random() < 0.4 else bairro
                origem, destino = (ponto, campus) if ida else (campus, ponto)
                cid = _uid("hist", dia, ra, slot)
                vagas = v[4]
                proximos = [p for p in passageiros_por_campus[campus] if p[3] == ponto or p[3] in _vizinhos(ponto)]
                outros = [p for p in passageiros_por_campus[campus] if p not in proximos]
                pool = proximos * 3 + outros
                escolhidos = []
                for _ in range(rng.randint(1, vagas)):
                    cand = rng.choice(pool)[0]
                    if cand not in escolhidos:
                        escolhidos.append(cand)
                r = rng.random()
                status_final = "concluida" if r < 0.85 else ("cancelada" if r < 0.93 else "expirada")
                if status_final != "concluida" and rng.random() < 0.5:
                    escolhidos = []
                corrida = {"id": cid, "motorista_id": ra, "motorista_nome": nome, "origem": origem, "destino": destino,
                           "rota": rota_id(origem, destino), "campus": campus, "horario_saida": saida.isoformat(),
                           "horario_saida_ts": saida.timestamp(), "vagas_total": vagas, "vagas_disponiveis": vagas,
                           "status": "aguardando"}
                criada = saida - timedelta(hours=rng.randint(2, 20))
                eventos = [_ev("corrida_criada", cid, corrida, [], criada, ra, "", "aguardando", 0)]
                atuais: list[str] = []
                for i, pid in enumerate(escolhidos):
                    atuais.append(pid)
                    corrida["vagas_disponiveis"] = vagas - len(atuais)
                    eventos.append(_ev("vaga_solicitada", cid, corrida, atuais,
                                       criada + timedelta(minutes=10 * (i + 1)), pid, "aguardando", "aguardando", i + 1))
                if status_final == "concluida":
                    corrida["status"] = "em_andamento"
                    eventos.append(_ev("status_alterado", cid, corrida, atuais, saida + timedelta(minutes=2), ra,
                                       "aguardando", "em_andamento", 10))
                    corrida["status"] = "concluida"
                    eventos.append(_ev("status_alterado", cid, corrida, atuais,
                                       saida + timedelta(minutes=rng.randint(20, 45)), ra, "em_andamento", "concluida", 11))
                    for pid in atuais:
                        if rng.random() < 0.85:
                            nota = max(1, min(5, round(rng.gauss(qualidade, 0.5))))
                            avaliacoes.append({"corrida_id": cid, "autor_id": pid, "motorista_id": ra,
                                               "rota": corrida["rota"], "nota": nota,
                                               "comentario": rng.choice(COMENTARIOS[nota])})
                elif status_final == "cancelada":
                    corrida["status"] = "cancelada"
                    eventos.append(_ev("status_alterado", cid, corrida, atuais, saida - timedelta(minutes=30), ra,
                                       "aguardando", "cancelada", 10))
                else:
                    eventos.append({"evento_id": _uid("ev", cid, "expirada"), "tipo": "corrida_expirada",
                                    "corrida_id": cid, "ts_us": int((saida + timedelta(hours=2)).timestamp() * 1e6),
                                    "ocorrido_em": (saida + timedelta(hours=2)).isoformat(), "status_novo": "expirada"})
                for ev in eventos:
                    ctx.cass.aplicar_evento(ev)
                    ctx.graph.aplicar_evento(ev)
                total += 1
    log.info("cassandra/neo4j: %d corridas históricas (%d dias)", total, DIAS_HISTORICO)
    return avaliacoes


def seed_avaliacoes(ctx: AppContext, avaliacoes: list[dict]) -> None:
    novas = sum(ctx.mongo.upsert_avaliacao_seed(a) for a in avaliacoes)
    ctx.mongo.recalcular_resumos()
    for ra, *_ in MOTORISTAS:  # últimas 5 avaliações embutidas no perfil (subdocumento)
        ultimas = [{"corrida_id": a["corrida_id"], "autor_id": a["autor_id"], "nota": a["nota"],
                    "comentario": a.get("comentario"), "em": a["criada_em"]}
                   for a in reversed(ctx.mongo.avaliacoes_do_motorista(ra, 5))]
        ctx.mongo.estudantes.update_one({"_id": ra}, {"$set": {"avaliacao.ultimas": ultimas}})
    res = RideService(ctx).reconstruir_ranking()
    log.info("mongodb: %d avaliações (%d novas); redis: rankings reconstruídos %s", len(avaliacoes), novas, res)


# (motorista, origem, destino, minutos até a saída, vagas, passageiros, status final)
CARONAS_AO_VIVO = [
    ("22500118", "asa_norte", "ceub_asa_norte", 25, 3, ["22500302"], "aguardando"),
    ("22500204", "noroeste", "ceub_asa_norte", 40, 4, [], "aguardando"),
    ("22500097", "lago_norte", "ceub_asa_norte", 55, 3, ["22500305", "22500312"], "aguardando"),
    ("22500131", "asa_sul", "ceub_asa_norte", 35, 2, ["22500304", "22500311"], "aguardando"),  # lotada
    ("22500153", "sobradinho", "ceub_asa_norte", 70, 4, [], "aguardando"),
    ("22500175", "aguas_claras", "ceub_taguatinga", 30, 4, ["22500316"], "aguardando"),
    ("22500186", "taguatinga_centro", "ceub_taguatinga", 45, 3, [], "aguardando"),
    ("22500142", "sudoeste", "ceub_asa_norte", 5, 3, ["22500306", "22500315"], "em_andamento"),
    ("22500208", "samambaia", "ceub_taguatinga", 0, 3, ["22500320", "22500326"], "concluida"),
]


def janela_atual(tz: ZoneInfo) -> str:
    """Janela de 4 h: numa demonstração longa (deploy público), um novo lote de caronas "ao vivo"
    é criado quando o anterior já expirou/concluiu, sem duplicar dentro da mesma janela."""
    agora = datetime.now(tz)
    return f"{agora.date()}-j{agora.hour // 4}"


def seed_ao_vivo(ctx: AppContext, janela: str) -> list[str]:
    """Caronas atuais no Redis, criadas pelo fluxo real da aplicação (Lua + Stream + Pub/Sub)."""
    svc = RideService(ctx)
    agora = datetime.now(timezone.utc)
    ids = []
    for i, (mot, o, d, minutos, vagas, pas, status) in enumerate(CARONAS_AO_VIVO):
        cid = _uid("live", janela, i)
        ids.append(cid)
        if ctx.redis.get_corrida(cid) or ctx.cass.eventos_corrida(cid) or ctx.redis.corrida_ativa_do_motorista(mot):
            continue  # já criada nesta janela (no Redis ou já no histórico) -> idempotente
        svc.criar_carona({"id": cid, "motorista_id": mot, "origem": o, "destino": d, "vagas": vagas,
                          "horario_saida": agora + timedelta(minutes=minutos)}, agora=agora)
        for p in pas:
            svc.solicitar_vaga(cid, p)
        if status in ("em_andamento", "concluida"):
            svc.alterar_status(cid, "em_andamento", mot)
        if status == "concluida":
            svc.alterar_status(cid, "concluida", mot)
    log.info("redis: %d caronas ao vivo", len(ids))
    return ids


# Posição atual dos motoristas (alguns perto do campus Asa Norte, outros em Taguatinga).
POSICOES = {
    "22500118": (-15.7615, -47.8842), "22500204": (-15.7452, -47.9101), "22500097": (-15.7342, -47.8611),
    "22500131": (-15.8101, -47.9012), "22500153": (-15.6581, -47.7932), "22500164": (-15.7899, -47.9388),
    "22500175": (-15.8372, -48.0261), "22500186": (-15.8341, -48.0541), "22500219": (-15.8049, -48.0302),
    "22500220": (-15.8240, -47.9790),
}


def seed_posicoes(ctx: AppContext) -> None:
    for mid, (lat, lon) in POSICOES.items():
        ctx.redis.atualizar_localizacao_motorista(mid, lat, lon, ctx.settings.ttl_motorista_online)
    log.info("redis: %d motoristas com posição GEO (online por %ds)", len(POSICOES), ctx.settings.ttl_motorista_online)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("cassandra").setLevel(logging.ERROR)
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--reset", action="store_true", help="apaga os dados do CampusRide antes de popular")
    ap.add_argument("--posicoes", action="store_true", help="apenas renova as posições GEO dos motoristas")
    ap.add_argument("--renovar", action="store_true",
                    help="renova posições GEO e caronas ao vivo da janela atual (sem histórico/bootstrap)")
    args = ap.parse_args()

    settings = get_settings()
    if not (args.posicoes or args.renovar):
        bootstrap_all(settings)
    ctx = AppContext(settings)
    try:
        if args.posicoes:
            seed_posicoes(ctx)
            return
        if args.renovar:
            # Simula o app dos motoristas fictícios enviando heartbeat: o TTL de 5 min continua
            # valendo (motorista real sem heartbeat some da busca), mas a demo nunca fica vazia.
            seed_posicoes(ctx)
            seed_ao_vivo(ctx, janela_atual(ZoneInfo(settings.timezone)))
            return
        if args.reset:
            reset(ctx)
            bootstrap_all(settings)  # recria o consumer group do stream
        tz = ZoneInfo(settings.timezone)
        hoje = datetime.now(tz).date()
        seed_estudantes(ctx)
        seed_avaliacoes(ctx, seed_historico(ctx, hoje, tz))
        ao_vivo = seed_ao_vivo(ctx, janela_atual(tz))
        seed_posicoes(ctx)
        proj = Projector(ctx, consumer="seed")
        proj.ensure_group()
        log.info("projetor: %s", proj.drenar(timeout=30))
        RideService(ctx).reconstruir_ranking()  # inclui a corrida concluída ao vivo no ranking por volume
        print("\n=== IDs úteis para a demonstração ===")
        print("Motorista 118 (Carlos, asa_norte -> ceub_asa_norte):", "22500118")
        print("Passageira Beatriz (noroeste -> ceub_asa_norte):     ", "22500301")
        for (mot, o, d, _m, _v, _p, st), cid in zip(CARONAS_AO_VIVO, ao_vivo):
            print(f"  carona {cid}  {o:>17} -> {d:<16} motorista {mot}  [{st}]")
    finally:
        ctx.close()


if __name__ == "__main__":
    main()
