"""Cassandra — histórico durável e analytics (modelagem query-first).

Todas as escritas vindas de eventos são idempotentes:
  * a chave primária é determinística (corrida_id, evento_id...), então reprocessar
    um evento sobrescreve a mesma linha em vez de duplicar;
  * `USING TIMESTAMP <ts do evento>` faz o last-write-wins do Cassandra usar o
    instante em que o evento OCORREU, não o instante em que chegou. Um evento antigo
    reentregue depois de um mais novo não "regride" o status.
"""
from __future__ import annotations

import re
import uuid
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone

from cassandra.cluster import Session
from cassandra.query import BatchStatement, BatchType

from app.domain import bucket_analitico


def _ts(iso: str) -> datetime:
    return datetime.fromisoformat(iso).astimezone(timezone.utc)


class CassandraRepo:
    def __init__(self, session: Session, keyspace: str, tz: str):
        self.s = session
        self.tz = tz

        def p(cql: str):
            # Nomes totalmente qualificados (keyspace.tabela): evita depender de `USE keyspace`.
            for t in ("eventos_por_corrida", "corridas_por_motorista", "corridas_por_campus_dia"):
                cql = re.sub(rf"\b(FROM|INTO|UPDATE) {t}\b", rf"\1 {keyspace}.{t}", cql)
            return session.prepare(cql)

        self.q_evento = p(
            "INSERT INTO eventos_por_corrida (corrida_id, ocorrido_em, evento_id, tipo, status_anterior, status_novo, "
            "ator_id, detalhes) VALUES (?, ?, ?, ?, ?, ?, ?, ?) USING TIMESTAMP ?")
        self.q_snapshot = p(
            "UPDATE eventos_por_corrida USING TIMESTAMP ? SET motorista_id = ?, origem = ?, destino = ?, rota = ?, "
            "campus = ?, horario_saida = ?, vagas_total = ?, status_atual = ? WHERE corrida_id = ?")
        self.q_motorista = p(
            "UPDATE corridas_por_motorista USING TIMESTAMP ? SET status = ?, origem = ?, destino = ?, rota = ?, "
            "campus = ?, vagas_total = ?, passageiros = ?, atualizado_em = ? "
            "WHERE motorista_id = ? AND data_corrida = ? AND corrida_id = ?")
        self.q_motorista_inicio = p(
            "UPDATE corridas_por_motorista USING TIMESTAMP ? SET iniciada_em = ? "
            "WHERE motorista_id = ? AND data_corrida = ? AND corrida_id = ?")
        self.q_motorista_fim = p(
            "UPDATE corridas_por_motorista USING TIMESTAMP ? SET concluida_em = ? "
            "WHERE motorista_id = ? AND data_corrida = ? AND corrida_id = ?")
        self.q_campus = p(
            "UPDATE corridas_por_campus_dia USING TIMESTAMP ? SET motorista_id = ?, rota = ?, status = ?, "
            "vagas_total = ?, solicitacoes = ? WHERE campus = ? AND dia = ? AND hora = ? AND corrida_id = ?")
        self.q_expirar = p(
            "UPDATE eventos_por_corrida SET status_atual = 'expirada' WHERE corrida_id = ? "
            "IF status_atual IN ('aguardando', 'em_andamento')")
        self.q_hist_motorista = p("SELECT * FROM corridas_por_motorista WHERE motorista_id = ? LIMIT ?")
        self.q_hist_motorista_periodo = p(
            "SELECT * FROM corridas_por_motorista WHERE motorista_id = ? AND data_corrida >= ? AND data_corrida < ? LIMIT ?")
        self.q_eventos = p("SELECT * FROM eventos_por_corrida WHERE corrida_id = ?")
        self.q_volume_hora = p(
            "SELECT hora, COUNT(*) AS corridas, SUM(solicitacoes) AS solicitacoes, SUM(vagas_total) AS vagas_ofertadas "
            "FROM corridas_por_campus_dia WHERE campus = ? AND dia = ? GROUP BY hora")
        self.q_campus_dia = p("SELECT * FROM corridas_por_campus_dia WHERE campus = ? AND dia = ?")

    # ------------------------------------------------------------------ escrita
    def aplicar_evento(self, ev: dict) -> bool:
        """Projeta um evento de corrida nas 3 tabelas. Retorna False se nada foi aplicado."""
        if ev["tipo"] == "corrida_expirada":
            return self._aplicar_expiracao(ev)
        c = ev["corrida"]
        cid = uuid.UUID(ev["corrida_id"])
        ts_us = int(ev["ts_us"])
        ocorrido = _ts(ev["ocorrido_em"])
        saida = datetime.fromtimestamp(float(c["horario_saida_ts"]), tz=timezone.utc)
        passageiros = set(ev.get("passageiros") or [])
        status = c["status"]
        dia, hora = bucket_analitico(saida, self.tz)

        detalhes = {k: str(v) for k, v in {
            "vagas_disponiveis": c.get("vagas_disponiveis"),
            "passageiros": ",".join(sorted(passageiros)),
        }.items() if v is not None}

        # Batch de partição única (eventos_por_corrida): evento + snapshot estático são
        # aplicados de forma atômica e isolada. As tabelas de consulta ficam num batch LOGGED
        # (partições diferentes): o batchlog garante que, cedo ou tarde, todas recebem a escrita.
        b1 = BatchStatement(batch_type=BatchType.UNLOGGED)
        b1.add(self.q_evento, (cid, ocorrido, uuid.UUID(ev["evento_id"]), ev["tipo"], ev.get("status_anterior") or None,
                               ev.get("status_novo"), ev.get("ator_id"), detalhes, ts_us))
        b1.add(self.q_snapshot, (ts_us, c["motorista_id"], c["origem"], c["destino"], c["rota"], c["campus"], saida,
                                 int(c["vagas_total"]), status, cid))
        self.s.execute(b1)

        b2 = BatchStatement(batch_type=BatchType.LOGGED)
        b2.add(self.q_motorista, (ts_us, status, c["origem"], c["destino"], c["rota"], c["campus"], int(c["vagas_total"]),
                                  passageiros, ocorrido, c["motorista_id"], saida, cid))
        if ev.get("status_novo") == "em_andamento" and ev["tipo"] == "status_alterado":
            b2.add(self.q_motorista_inicio, (ts_us, ocorrido, c["motorista_id"], saida, cid))
        if ev.get("status_novo") == "concluida" and ev["tipo"] == "status_alterado":
            b2.add(self.q_motorista_fim, (ts_us, ocorrido, c["motorista_id"], saida, cid))
        b2.add(self.q_campus, (ts_us, c["motorista_id"], c["rota"], status, int(c["vagas_total"]), len(passageiros),
                               c["campus"], dia, hora, cid))
        self.s.execute(b2)
        return True

    def _aplicar_expiracao(self, ev: dict) -> bool:
        """TTL do Redis expirou. Usa LWT (Paxos) para só marcar 'expirada' se a corrida
        ainda estava ativa no histórico — uma corrida concluída nunca vira expirada."""
        cid = uuid.UUID(ev["corrida_id"])
        rows = list(self.s.execute(self.q_eventos, (cid,)))
        if not rows:
            return False  # nunca projetada (ex.: dados de teste); nada a reconciliar
        snap = rows[0]
        res = self.s.execute(self.q_expirar, (cid,)).one()
        if not res["[applied]"]:
            return False
        ts_us = int(ev["ts_us"])
        ocorrido = _ts(ev["ocorrido_em"])
        saida = snap["horario_saida"].replace(tzinfo=timezone.utc)
        dia, hora = bucket_analitico(saida, self.tz)
        ultimo = rows[-1]
        passageiros = set(filter(None, (ultimo.get("detalhes") or {}).get("passageiros", "").split(",")))
        self.s.execute(self.q_evento, (cid, ocorrido, uuid.UUID(ev["evento_id"]), "corrida_expirada",
                                       snap["status_atual"], "expirada", "sistema", {"motivo": "ttl_redis"}, ts_us))
        b = BatchStatement(batch_type=BatchType.LOGGED)
        b.add(self.q_motorista, (ts_us, "expirada", snap["origem"], snap["destino"], snap["rota"], snap["campus"],
                                 snap["vagas_total"], passageiros, ocorrido, snap["motorista_id"], saida, cid))
        b.add(self.q_campus, (ts_us, snap["motorista_id"], snap["rota"], "expirada", snap["vagas_total"],
                              len(passageiros), snap["campus"], dia, hora, cid))
        self.s.execute(b)
        return True

    # ------------------------------------------------------------------ leitura
    def historico_motorista(self, motorista_id: str, limite: int = 50,
                            inicio: datetime | None = None, fim: datetime | None = None) -> list[dict]:
        if inicio or fim:
            inicio = inicio or datetime(2000, 1, 1, tzinfo=timezone.utc)
            fim = fim or datetime.now(timezone.utc) + timedelta(days=8)
            rows = self.s.execute(self.q_hist_motorista_periodo, (motorista_id, inicio, fim, limite))
        else:
            rows = self.s.execute(self.q_hist_motorista, (motorista_id, limite))
        return [_clean(r) for r in rows]

    def resumo_motorista(self, motorista_id: str) -> dict:
        """Agrega a partição inteira do motorista (pequena por construção — 1 partição, 1 leitura)."""
        por_status: dict[str, int] = defaultdict(int)
        por_rota: dict[str, int] = defaultdict(int)
        passageiros = 0
        for r in self.s.execute(self.q_hist_motorista, (motorista_id, 100_000)):
            por_status[r["status"]] += 1
            if r["status"] == "concluida":
                por_rota[r["rota"]] += 1
                passageiros += len(r["passageiros"] or ())
        return {"motorista_id": motorista_id, "total_corridas": sum(por_status.values()),
                "por_status": dict(por_status), "concluidas_por_rota": dict(por_rota),
                "passageiros_transportados": passageiros}

    def eventos_corrida(self, corrida_id: str) -> dict | None:
        rows = list(self.s.execute(self.q_eventos, (uuid.UUID(corrida_id),)))
        if not rows:
            return None
        snap_cols = ("motorista_id", "origem", "destino", "rota", "campus", "horario_saida", "vagas_total", "status_atual")
        snapshot = {k: rows[0][k] for k in snap_cols}
        eventos = [{k: r[k] for k in ("ocorrido_em", "evento_id", "tipo", "status_anterior", "status_novo",
                                      "ator_id", "detalhes")} for r in rows if r["evento_id"] is not None]
        return {"corrida_id": corrida_id, "snapshot": _clean(snapshot), "eventos": [_clean(e) for e in eventos]}

    def volume_por_hora(self, campus: str, dia: date) -> list[dict]:
        return [{"hora": r["hora"], "corridas": r["corridas"], "solicitacoes": r["solicitacoes"] or 0,
                 "vagas_ofertadas": r["vagas_ofertadas"] or 0}
                for r in self.s.execute(self.q_volume_hora, (campus, dia))]

    def volume_periodo(self, campus: str, inicio: date, fim: date) -> dict:
        """Uma leitura de partição por dia (bucket). Executadas em paralelo (execute_async)."""
        dias = [inicio + timedelta(days=i) for i in range((fim - inicio).days + 1)]
        futures = [(d, self.s.execute_async(self.q_campus_dia, (campus, d))) for d in dias]
        por_dia, por_hora = [], defaultdict(lambda: {"corridas": 0, "solicitacoes": 0})
        por_status: dict[str, int] = defaultdict(int)
        for d, fut in futures:
            rows = list(fut.result())
            if rows:
                por_dia.append({"dia": d.isoformat(), "corridas": len(rows),
                                "solicitacoes": sum(r["solicitacoes"] or 0 for r in rows)})
            for r in rows:
                por_hora[r["hora"]]["corridas"] += 1
                por_hora[r["hora"]]["solicitacoes"] += r["solicitacoes"] or 0
                por_status[r["status"]] += 1
        return {
            "campus": campus, "inicio": inicio.isoformat(), "fim": fim.isoformat(),
            "particoes_lidas": len(dias),
            "total_corridas": sum(d["corridas"] for d in por_dia),
            "total_solicitacoes": sum(d["solicitacoes"] for d in por_dia),
            "por_status": dict(por_status),
            "por_dia": por_dia,
            "por_hora": [{"hora": h, **v} for h, v in sorted(por_hora.items())],
        }

    def contagem_concluidas_por_rota(self, motoristas: list[str]) -> dict[str, dict[str, int]]:
        out: dict[str, dict[str, int]] = defaultdict(dict)
        for m in motoristas:
            for rota, n in self.resumo_motorista(m)["concluidas_por_rota"].items():
                out[rota][m] = n
        return out


def _clean(row: dict) -> dict:
    out = {}
    for k, v in row.items():
        if isinstance(v, uuid.UUID):
            v = str(v)
        elif isinstance(v, datetime):
            v = v.replace(tzinfo=timezone.utc).isoformat()
        elif isinstance(v, date):
            v = v.isoformat()
        elif isinstance(v, (set, frozenset)) or type(v).__name__ in ("SortedSet", "OrderedSetSerializedKey"):
            v = sorted(v)
        elif type(v).__name__ == "OrderedMapSerializedKey":
            v = dict(v)
        out[k] = v
    return out
