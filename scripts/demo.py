"""Roteiro de demonstração executável — percorre o fluxo de negócio indicando o banco usado em cada passo.

    python -m scripts.demo                 # contra http://localhost:8000
    python -m scripts.demo --pausar        # espera ENTER entre os passos (apresentação ao vivo)
    python -m scripts.demo --api http://localhost:8000

Pré-requisitos: `docker compose up -d` e `python -m scripts.seed` (ou via container).
Cria uma motorista nova a cada execução (RA aleatório), então pode ser repetido.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import random
import threading
from datetime import datetime, timedelta, timezone

import httpx

BEATRIZ = "22500301"
ROTA = "asa_norte-ceub_asa_norte"
CEUB_ASA_NORTE = (-15.7672, -47.8925)

COR = {"Redis": "\033[91m", "Cassandra": "\033[94m", "MongoDB": "\033[92m", "Neo4j": "\033[95m", "API": "\033[93m"}
FIM = "\033[0m"


class Demo:
    def __init__(self, api: str, pausar: bool):
        self.api = api.rstrip("/")
        self.http = httpx.Client(base_url=self.api, timeout=30)
        self.pausar = pausar
        self.n = 0

    def passo(self, banco: str, titulo: str):
        self.n += 1
        if self.pausar and self.n > 1:
            input("\n[ENTER para o próximo passo] ")
        print(f"\n{COR.get(banco, '')}━━━ Passo {self.n} · [{banco}] {titulo} ━━━{FIM}")

    def show(self, r: httpx.Response, campos: list[str] | None = None, limite: int = 1200):
        body = r.json()
        if campos and isinstance(body, dict):
            body = {k: body[k] for k in campos if k in body}
        txt = json.dumps(body, ensure_ascii=False, indent=2, default=str)
        print(f"  {r.request.method} {r.request.url.path} -> HTTP {r.status_code}")
        print("  " + (txt if len(txt) <= limite else txt[:limite] + "\n  ...").replace("\n", "\n  "))
        r.raise_for_status()
        return r.json()

    # ------------------------------------------------------------------ tempo real
    def ouvir_websocket(self, corrida_id: str, pronto: threading.Event, parar: threading.Event):
        import websockets

        async def run():
            url = self.api.replace("http", "ws", 1) + f"/ws/corridas/{corrida_id}"
            async with websockets.connect(url) as ws:
                print(f"  {COR['Redis']}[WebSocket] {json.loads(await ws.recv())}{FIM}")
                pronto.set()
                while not parar.is_set():
                    try:
                        ev = json.loads(await asyncio.wait_for(ws.recv(), 0.5))
                    except asyncio.TimeoutError:
                        continue
                    c = ev.get("corrida", {})
                    print(f"  {COR['Redis']}[WebSocket ⚡ tempo real] {ev['tipo']}: "
                          f"{ev.get('status_anterior') or '-'} → {ev.get('status_novo')} · "
                          f"vagas {c.get('vagas_disponiveis')}/{c.get('vagas_total')}{FIM}")
        asyncio.run(run())

    # ------------------------------------------------------------------ roteiro
    def run(self):
        h = self.http
        self.passo("API", "Os quatro bancos estão no ar (GET /health)")
        self.show(h.get("/health"))

        self.passo("MongoDB", "Consultar perfil de estudante (documento com subdocumentos)")
        self.show(h.get(f"/estudantes/{BEATRIZ}"), ["ra", "nome", "campus", "preferencias", "historico_preferencias"])
        self.show(h.get("/estudantes/22500118"), ["ra", "nome", "motorista", "avaliacao"], limite=900)

        self.passo("MongoDB", "Cadastrar uma nova motorista com veículo")
        ra = "2259" + "".join(random.choices("0123456789", k=4))
        placa = f"DMO-{random.randint(1, 9)}A{random.randint(10, 99)}"
        ana = self.show(h.post("/estudantes", json={
            "ra": ra, "nome": "Ana Demonstração", "email": f"ana.{ra}@sempreceub.example", "curso": "Direito",
            "campus": "ceub_asa_norte",
            "preferencias": {"bairro_origem": "noroeste", "horarios": ["07:10"], "dias_semana": ["seg", "qua", "sex"],
                             "estilo": ["conversa", "musica"]},
            "motorista": {"cnh_validada": True, "veiculo": {"placa": placa, "modelo": "Fiat Pulse", "cor": "cinza",
                                                            "ano": 2023, "lugares": 3}}}),
            ["ra", "nome", "motorista", "sincronizacao_grafo"])

        self.passo("Redis", "Ofertar carona: HASH corrida:id:<id> com TTL + GEOADD + ZADD + evento no Stream")
        saida = (datetime.now(timezone.utc) + timedelta(minutes=20)).isoformat()
        c = self.show(h.post("/caronas", json={"motorista_id": ana["ra"], "origem": "noroeste",
                                               "destino": "ceub_asa_norte", "horario_saida": saida, "vagas": 3}),
                      ["id", "rota", "status", "vagas_disponiveis", "horario_saida", "ttl_segundos", "fonte"])
        cid = c["id"]
        h.put(f"/estudantes/{ana['ra']}/localizacao", json={"lat": -15.7448, "lon": -47.9105})

        self.passo("Redis", "Busca geoespacial: GEOSEARCH de motoristas e caronas perto do CEUB Asa Norte")
        lat, lon = CEUB_ASA_NORTE
        r = h.get("/motoristas/proximos", params={"lat": lat, "lon": lon, "raio_km": 5})
        body = r.json()
        print(f"  {body['comando']}")
        for m in body["resultados"]:
            print(f"    {m['distancia_km']:>6} km  {m['nome']:<24} ({m['motorista_id']})  nota {m['avaliacao_media']}")
        r = h.get("/caronas/proximas", params={"lat": -15.7440, "lon": -47.9130, "raio_km": 3})
        print(f"  {r.json()['comando']}")
        for x in r.json()["resultados"]:
            print(f"    {x['distancia_km']:>6} km  {x['rota']:<28} vagas {x['vagas_disponiveis']}  {x['motorista_nome']}")

        self.passo("Redis", f"Ranking de motoristas da rota {ROTA} (Sorted Set, ZREVRANGE)")
        self.show(h.get(f"/ranking/rotas/{ROTA}", params={"limite": 5}))
        self.show(h.get(f"/ranking/rotas/{ROTA}", params={"limite": 3, "criterio": "corridas"}))

        self.passo("Redis", "Solicitar vaga e mudar status — acompanhando o WebSocket (Pub/Sub) em tempo real")
        pronto, parar = threading.Event(), threading.Event()
        t = threading.Thread(target=self.ouvir_websocket, args=(cid, pronto, parar), daemon=True)
        t.start()
        pronto.wait(10)
        self.show(h.post(f"/caronas/{cid}/solicitacoes", json={"passageiro_id": BEATRIZ}),
                  ["passageiro_id", "vagas_restantes"])
        self.show(h.post(f"/caronas/{cid}/solicitacoes", json={"passageiro_id": "22500309"}),
                  ["passageiro_id", "vagas_restantes"])
        for st in ("em_andamento", "concluida"):
            self.show(h.patch(f"/caronas/{cid}/status", json={"status": st, "ator_id": ana["ra"]}),
                      ["id", "status", "iniciada_em", "concluida_em", "ttl_segundos"])
        threading.Event().wait(1.0)
        parar.set()
        t.join(3)

        self.passo("MongoDB", "Beatriz avalia a motorista: avaliação no MongoDB + média no Sorted Set da rota")
        self.show(h.post(f"/caronas/{cid}/avaliacoes", json={"autor_id": BEATRIZ, "nota": 5,
                                                              "comentario": "Pontual e simpática!"}),
                  ["motorista_avaliacao", "ranking"])

        self.passo("Cassandra", "Histórico durável da corrida (eventos_por_corrida) — escrito pelo projetor")
        h.post("/admin/projetor/drenar")
        hist = self.show(h.get(f"/historico/corridas/{cid}"), ["tabela", "snapshot"])
        for e in hist["eventos"]:
            print(f"    {e['ocorrido_em'][11:23]}  {e['tipo']:<16} {e['status_anterior'] or '-':>12} → {e['status_novo']}"
                  f"  por {e['ator_id']}")
        r = h.get("/historico/motoristas/22500118", params={"limite": 5}).json()
        print(f"  Histórico do motorista 118 (partition key motorista_id, clustering data_corrida DESC):")
        for x in r["corridas"]:
            print(f"    {x['data_corrida'][:16]}  {x['rota']:<28} {x['status']:<10} passageiros={len(x['passageiros'] or [])}")

        self.passo("Cassandra", "Indicadores analíticos por campus e horário (GROUP BY hora numa partição)")
        r = h.get("/analytics/campus/ceub_asa_norte").json()
        print(f"  Últimos 30 dias · {r['particoes_lidas']} partições (campus, dia) lidas · "
              f"total {r['total_corridas']} corridas / {r['total_solicitacoes']} solicitações")
        for x in r["por_hora"]:
            print(f"    {x['hora']:02d}h  {'█' * max(1, x['corridas'] // 3)} {x['corridas']}")
        self.show(h.get("/analytics/campi"), ["campi"])
        self.show(h.get("/analytics/motoristas/22500118/resumo"))

        self.passo("Neo4j", "Recomendação de caronas para a Beatriz (noroeste → CEUB Asa Norte) via Cypher")
        rec = h.get("/recomendacoes/caronas", params={"estudante_id": BEATRIZ, "origem": "noroeste",
                                                      "destino": "ceub_asa_norte"}).json()
        print(f"  fonte: {rec['fonte']} · descartadas por estado desatualizado: {rec['descartadas_por_estado_desatualizado']}")
        for x in rec["recomendacoes"]:
            print(f"    score {x['score']:>5}  {x['motorista_nome']:<22} {x['rota']:<28} exato={x['trajeto_exato']!s:<5} "
                  f"caronas_juntos={x['caronas_juntos']} prefs_comuns={x['preferencias_comuns']} "
                  f"amigos={x['amigos_em_comum']}")
        afin = h.get(f"/recomendacoes/estudantes/{BEATRIZ}/afinidades", params={"limite": 5}).json()
        print("  Estudantes com trajetos semelhantes:")
        for x in afin["estudantes_com_trajetos_semelhantes"]:
            print(f"    score {x['score']:>5}  {x['nome']:<22} mesmo_trajeto={x['mesmo_trajeto']!s:<5} "
                  f"caronas_juntos={x['caronas_juntos']}")

        self.passo("API", "Evidência final: a MESMA corrida vista por cada um dos quatro bancos")
        ev = h.get(f"/demo/corridas/{cid}/evidencias").json()
        print(f"  Redis     corrida:id:{cid[:8]}…  status={ev['redis']['hash'].get('status')}  "
              f"TTL={ev['redis']['ttl_segundos']}s  passageiros={ev['redis']['passageiros_set']}")
        print(f"  Cassandra status_atual={ev['cassandra']['snapshot']['status_atual']}  "
              f"eventos={len(ev['cassandra']['eventos'])}")
        print(f"  Neo4j     (:Corrida {{status:'{ev['neo4j']['corrida']['status']}'}}) motorista={ev['neo4j']['motorista']} "
              f"passageiros={ev['neo4j']['passageiros']}")
        print(f"  MongoDB   motorista {ev['mongodb_motorista']['nome']} avaliação={ev['mongodb_motorista']['avaliacao']['media']}")
        print(f"\nCorrida da demonstração: {cid}\nTempo real no navegador: {self.api}/demo?corrida={cid}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--api", default="http://localhost:8000")
    ap.add_argument("--pausar", action="store_true")
    a = ap.parse_args()
    Demo(a.api, a.pausar).run()


if __name__ == "__main__":
    main()
