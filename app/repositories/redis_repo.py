"""Redis — estado volátil, geolocalização, ranking, eventos e Pub/Sub.

Estruturas (ver docs/data-model.md):
  corrida:id:{id}                    HASH   estado atual da corrida (TTL)
  corrida:id:{id}:passageiros        SET    passageiros confirmados (mesmo TTL)
  corridas:disponiveis               ZSET   corridas aguardando com vaga; score = horário de saída (epoch)
  caronas:geo                        GEO    ponto de embarque das corridas disponíveis
  motoristas:geo                     GEO    última posição dos motoristas
  motorista:{id}:online              STRING heartbeat de localização (TTL 300 s)
  motorista:{id}:corrida_ativa       STRING impede 2 ofertas simultâneas do mesmo motorista (TTL)
  ranking:rota:{rota}                ZSET   motorista:{id} -> média das avaliações na rota
  ranking:rota:{rota}:stats          HASH   {id}:soma / {id}:n  (base da média)
  ranking:rota:{rota}:corridas       ZSET   motorista:{id} -> nº de corridas concluídas na rota
  stream:corridas:eventos            STREAM log de eventos (outbox) consumido pelo projetor
  canal:corridas / canal:corrida:{id} PUB/SUB atualização em tempo real (WebSocket)

Toda mudança de estado de uma corrida acontece num script Lua: o Redis executa o
script de forma atômica, então "checar status + alterar + registrar evento + publicar"
nunca intercala com outra requisição (consistência forte por chave, como no Marco 1).
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

import redis

from app.domain import Conflict, DomainError, NotFound

K_DISPONIVEIS = "corridas:disponiveis"
K_CARONAS_GEO = "caronas:geo"
K_MOTORISTAS_GEO = "motoristas:geo"
STREAM_EVENTOS = "stream:corridas:eventos"
STREAM_DLQ = "stream:corridas:eventos:dlq"
CANAL_GERAL = "canal:corridas"


def k_corrida(cid: str) -> str:
    return f"corrida:id:{cid}"


def k_passageiros(cid: str) -> str:
    return f"corrida:id:{cid}:passageiros"


def k_online(mid: str) -> str:
    return f"motorista:{mid}:online"


def k_ativa(mid: str) -> str:
    return f"motorista:{mid}:corrida_ativa"


def k_ranking(rota: str) -> str:
    return f"ranking:rota:{rota}"


def k_ranking_stats(rota: str) -> str:
    return f"ranking:rota:{rota}:stats"


def k_ranking_corridas(rota: str) -> str:
    return f"ranking:rota:{rota}:corridas"


def canal_corrida(cid: str) -> str:
    return f"canal:corrida:{cid}"


# --------------------------------------------------------------------------- Lua
# Função auxiliar comum: monta o evento JSON a partir do HASH atual (snapshot atômico).
_LUA_HELPERS = r"""
local function snapshot(key)
  local flat = redis.call('HGETALL', key)
  local t = {}
  for i = 1, #flat, 2 do t[flat[i]] = flat[i + 1] end
  return t
end
local function emitir(stream, canal_geral, canal, ev)
  local payload = cjson.encode(ev)
  redis.call('XADD', stream, '*', 'evento', payload)
  redis.call('PUBLISH', canal_geral, payload)
  redis.call('PUBLISH', canal, payload)
end
"""

# KEYS: corrida, disponiveis, caronas_geo, motorista_ativa, stream, canal_geral, canal_corrida
# ARGV: id, ttl, score, lon, lat, evento_id, ts_us, iso, ator, campos...(pares)
LUA_CRIAR = _LUA_HELPERS + r"""
local ok = redis.call('SET', KEYS[4], ARGV[1], 'NX', 'EX', ARGV[2])
if not ok then
  return redis.error_reply('MOTORISTA_OCUPADO ' .. tostring(redis.call('GET', KEYS[4])))
end
local campos = {}
for i = 10, #ARGV do table.insert(campos, ARGV[i]) end
redis.call('HSET', KEYS[1], unpack(campos))
redis.call('EXPIRE', KEYS[1], ARGV[2])
redis.call('ZADD', KEYS[2], ARGV[3], ARGV[1])
redis.call('GEOADD', KEYS[3], ARGV[4], ARGV[5], ARGV[1])
local ev = {evento_id = ARGV[6], tipo = 'corrida_criada', corrida_id = ARGV[1], ts_us = tonumber(ARGV[7]),
            ocorrido_em = ARGV[8], ator_id = ARGV[9], status_anterior = '', status_novo = 'aguardando',
            corrida = snapshot(KEYS[1]), passageiros = {}}
emitir(KEYS[5], KEYS[6], KEYS[7], ev)
return 1
"""

# KEYS: corrida, passageiros, disponiveis, caronas_geo, stream, canal_geral, canal_corrida
# ARGV: passageiro, evento_id, ts_us, iso
LUA_SOLICITAR_VAGA = _LUA_HELPERS + r"""
if redis.call('EXISTS', KEYS[1]) == 0 then return redis.error_reply('NAO_ENCONTRADA corrida') end
local st = redis.call('HGET', KEYS[1], 'status')
if st ~= 'aguardando' then return redis.error_reply('CONFLITO corrida com status ' .. st) end
if redis.call('HGET', KEYS[1], 'motorista_id') == ARGV[1] then
  return redis.error_reply('REGRA o motorista nao pode solicitar vaga na propria carona')
end
if redis.call('SISMEMBER', KEYS[2], ARGV[1]) == 1 then
  return redis.error_reply('CONFLITO passageiro ja confirmado nesta carona')
end
local vagas = tonumber(redis.call('HGET', KEYS[1], 'vagas_disponiveis'))
if vagas <= 0 then return redis.error_reply('CONFLITO carona lotada') end
redis.call('SADD', KEYS[2], ARGV[1])
vagas = redis.call('HINCRBY', KEYS[1], 'vagas_disponiveis', -1)
redis.call('HSET', KEYS[1], 'atualizada_em', ARGV[4])
redis.call('PEXPIRE', KEYS[2], redis.call('PTTL', KEYS[1]))
if vagas == 0 then
  redis.call('ZREM', KEYS[3], redis.call('HGET', KEYS[1], 'id'))
  redis.call('ZREM', KEYS[4], redis.call('HGET', KEYS[1], 'id'))
end
local ev = {evento_id = ARGV[2], tipo = 'vaga_solicitada', corrida_id = redis.call('HGET', KEYS[1], 'id'),
            ts_us = tonumber(ARGV[3]), ocorrido_em = ARGV[4], ator_id = ARGV[1],
            status_anterior = st, status_novo = st, corrida = snapshot(KEYS[1]),
            passageiros = redis.call('SMEMBERS', KEYS[2])}
emitir(KEYS[5], KEYS[6], KEYS[7], ev)
return vagas
"""

# Compare-and-set de status. A validação da máquina de estados fica em app/domain.py;
# aqui garantimos que ninguém mudou o status entre a leitura e a escrita.
# KEYS: corrida, passageiros, disponiveis, caronas_geo, motorista_ativa, stream, canal_geral,
#       canal_corrida, ranking_corridas
# ARGV: esperado, novo, ator, evento_id, ts_us, iso, ttl, campo_data(opcional)
LUA_TRANSICAO = _LUA_HELPERS + r"""
if redis.call('EXISTS', KEYS[1]) == 0 then return redis.error_reply('NAO_ENCONTRADA corrida') end
local st = redis.call('HGET', KEYS[1], 'status')
if st ~= ARGV[1] then return redis.error_reply('CONFLITO status atual e ' .. st) end
local id = redis.call('HGET', KEYS[1], 'id')
local novo = ARGV[2]
if novo == 'em_andamento' and redis.call('SCARD', KEYS[2]) == 0 then
  return redis.error_reply('REGRA a corrida precisa de pelo menos 1 passageiro para iniciar')
end
redis.call('HSET', KEYS[1], 'status', novo, 'atualizada_em', ARGV[6])
if ARGV[8] and ARGV[8] ~= '' then redis.call('HSET', KEYS[1], ARGV[8], ARGV[6]) end
redis.call('ZREM', KEYS[3], id)
redis.call('ZREM', KEYS[4], id)
redis.call('EXPIRE', KEYS[1], ARGV[7])
if redis.call('EXISTS', KEYS[2]) == 1 then redis.call('EXPIRE', KEYS[2], ARGV[7]) end
if novo == 'em_andamento' then
  redis.call('EXPIRE', KEYS[5], ARGV[7])
else
  if redis.call('GET', KEYS[5]) == id then redis.call('DEL', KEYS[5]) end
end
if novo == 'concluida' then
  redis.call('ZINCRBY', KEYS[9], 1, 'motorista:' .. redis.call('HGET', KEYS[1], 'motorista_id'))
end
local ev = {evento_id = ARGV[4], tipo = 'status_alterado', corrida_id = id, ts_us = tonumber(ARGV[5]),
            ocorrido_em = ARGV[6], ator_id = ARGV[3], status_anterior = st, status_novo = novo,
            corrida = snapshot(KEYS[1]), passageiros = redis.call('SMEMBERS', KEYS[2])}
emitir(KEYS[6], KEYS[7], KEYS[8], ev)
return novo
"""

# KEYS: ranking, stats ; ARGV: membro(motorista:{id}), nota
LUA_AVALIAR = r"""
local soma = redis.call('HINCRBYFLOAT', KEYS[2], ARGV[1] .. ':soma', ARGV[2])
local n = redis.call('HINCRBY', KEYS[2], ARGV[1] .. ':n', 1)
local media = tonumber(soma) / n
redis.call('ZADD', KEYS[1], media, ARGV[1])
return tostring(media)
"""


def _traduzir_erro(exc: redis.ResponseError) -> DomainError:
    msg = str(exc)
    code, _, detail = msg.partition(" ")
    if code == "NAO_ENCONTRADA":
        return NotFound("Corrida não encontrada no estado ativo (Redis).")
    if code in ("CONFLITO", "MOTORISTA_OCUPADO"):
        if code == "MOTORISTA_OCUPADO":
            detail = f"o motorista já possui uma corrida ativa ({detail})"
        return Conflict(detail)
    if code == "REGRA":
        return DomainError(detail)
    raise exc


def agora_iso() -> tuple[str, int]:
    now = datetime.now(timezone.utc)
    return now.isoformat(), int(now.timestamp() * 1_000_000)


class RedisRepo:
    def __init__(self, r: redis.Redis):
        self.r = r
        self._criar = r.register_script(LUA_CRIAR)
        self._solicitar = r.register_script(LUA_SOLICITAR_VAGA)
        self._transicao = r.register_script(LUA_TRANSICAO)
        self._avaliar = r.register_script(LUA_AVALIAR)

    # ---------------------------------------------------------------- corridas
    def criar_corrida(self, corrida: dict, ttl: int, evento_id: str) -> None:
        iso, ts = agora_iso()
        cid = corrida["id"]
        campos: list[str] = []
        for k, v in corrida.items():
            campos += [k, str(v)]
        try:
            self._criar(
                keys=[k_corrida(cid), K_DISPONIVEIS, K_CARONAS_GEO, k_ativa(corrida["motorista_id"]),
                      STREAM_EVENTOS, CANAL_GERAL, canal_corrida(cid)],
                args=[cid, ttl, corrida["horario_saida_ts"], corrida["lon"], corrida["lat"], evento_id, ts, iso,
                      corrida["motorista_id"], *campos],
            )
        except redis.ResponseError as exc:
            raise _traduzir_erro(exc) from None

    def solicitar_vaga(self, cid: str, passageiro_id: str, evento_id: str) -> int:
        iso, ts = agora_iso()
        try:
            return int(self._solicitar(
                keys=[k_corrida(cid), k_passageiros(cid), K_DISPONIVEIS, K_CARONAS_GEO,
                      STREAM_EVENTOS, CANAL_GERAL, canal_corrida(cid)],
                args=[passageiro_id, evento_id, ts, iso],
            ))
        except redis.ResponseError as exc:
            raise _traduzir_erro(exc) from None

    def transicionar(self, corrida: dict, esperado: str, novo: str, ator: str, evento_id: str,
                     ttl: int, campo_data: str = "") -> str:
        iso, ts = agora_iso()
        cid = corrida["id"]
        try:
            return self._transicao(
                keys=[k_corrida(cid), k_passageiros(cid), K_DISPONIVEIS, K_CARONAS_GEO,
                      k_ativa(corrida["motorista_id"]), STREAM_EVENTOS, CANAL_GERAL, canal_corrida(cid),
                      k_ranking_corridas(corrida["rota"])],
                args=[esperado, novo, ator, evento_id, ts, iso, ttl, campo_data],
            )
        except redis.ResponseError as exc:
            raise _traduzir_erro(exc) from None

    def get_corrida(self, cid: str) -> dict | None:
        pipe = self.r.pipeline()
        pipe.hgetall(k_corrida(cid))
        pipe.smembers(k_passageiros(cid))
        pipe.ttl(k_corrida(cid))
        data, passageiros, ttl = pipe.execute()
        if not data:
            return None
        return _parse_corrida(data, passageiros, ttl)

    def get_corridas(self, ids: list[str]) -> dict[str, dict]:
        if not ids:
            return {}
        pipe = self.r.pipeline()
        for cid in ids:
            pipe.hgetall(k_corrida(cid))
            pipe.smembers(k_passageiros(cid))
            pipe.ttl(k_corrida(cid))
        res = pipe.execute()
        out = {}
        for i, cid in enumerate(ids):
            data, pas, ttl = res[3 * i: 3 * i + 3]
            if data:
                out[cid] = _parse_corrida(data, pas, ttl)
        return out

    def listar_disponiveis(self, de_ts: float, ate_ts: float, limite: int) -> list[dict]:
        ids = self.r.zrangebyscore(K_DISPONIVEIS, de_ts, ate_ts, start=0, num=limite * 2)
        corridas = self.get_corridas(ids)
        # Limpeza preguiçosa: o HASH expirou (TTL) mas o id ainda estava no índice.
        orfaos = [cid for cid in ids if cid not in corridas]
        if orfaos:
            self.remover_dos_indices(orfaos)
        return [corridas[c] for c in ids if c in corridas][:limite]

    def remover_dos_indices(self, ids: list[str]) -> None:
        pipe = self.r.pipeline()
        pipe.zrem(K_DISPONIVEIS, *ids)
        pipe.zrem(K_CARONAS_GEO, *ids)
        pipe.execute()

    # ---------------------------------------------------------------- geo
    def atualizar_localizacao_motorista(self, mid: str, lat: float, lon: float, ttl: int) -> None:
        pipe = self.r.pipeline(transaction=True)
        pipe.geoadd(K_MOTORISTAS_GEO, (lon, lat, mid))
        pipe.set(k_online(mid), datetime.now(timezone.utc).isoformat(), ex=ttl)
        pipe.execute()

    def motoristas_proximos(self, lat: float, lon: float, raio_km: float, limite: int) -> list[dict]:
        res = self.r.geosearch(K_MOTORISTAS_GEO, longitude=lon, latitude=lat, radius=raio_km, unit="km",
                               sort="ASC", count=limite * 3, withdist=True, withcoord=True)
        if not res:
            return []
        pipe = self.r.pipeline()
        for mid, _dist, _coord in res:
            pipe.get(k_online(mid))
            pipe.get(k_ativa(mid))
        flags = pipe.execute()
        out = []
        for i, (mid, dist, (lo, la)) in enumerate(res):
            visto, ativa = flags[2 * i], flags[2 * i + 1]
            if visto is None:  # heartbeat expirou (TTL) -> motorista offline
                continue
            out.append({"motorista_id": mid, "distancia_km": round(dist, 3), "lat": la, "lon": lo,
                        "visto_em": visto, "corrida_ativa": ativa})
        return out[:limite]

    def caronas_proximas(self, lat: float, lon: float, raio_km: float, limite: int) -> list[dict]:
        res = self.r.geosearch(K_CARONAS_GEO, longitude=lon, latitude=lat, radius=raio_km, unit="km",
                               sort="ASC", count=limite * 3, withdist=True)
        if not res:
            return []
        ids = [cid for cid, _ in res]
        corridas = self.get_corridas(ids)
        orfaos = [cid for cid in ids if cid not in corridas]
        if orfaos:
            self.remover_dos_indices(orfaos)
        out = []
        for cid, dist in res:
            c = corridas.get(cid)
            if c and c["status"] == "aguardando" and c["vagas_disponiveis"] > 0:
                out.append({**c, "distancia_km": round(dist, 3)})
        return out[:limite]

    # ---------------------------------------------------------------- ranking
    def registrar_avaliacao(self, rota: str, motorista_id: str, nota: int) -> float:
        return float(self._avaliar(keys=[k_ranking(rota), k_ranking_stats(rota)],
                                   args=[f"motorista:{motorista_id}", nota]))

    def ranking(self, rota: str, criterio: str, limite: int) -> list[tuple[str, float]]:
        key = k_ranking(rota) if criterio == "avaliacao" else k_ranking_corridas(rota)
        return [(m.split(":", 1)[1], s) for m, s in self.r.zrevrange(key, 0, limite - 1, withscores=True)]

    def rotas_com_ranking(self) -> list[str]:
        rotas = set()
        for key in self.r.scan_iter(match="ranking:rota:*", count=500):
            rota = key.removeprefix("ranking:rota:")
            rotas.add(rota.removesuffix(":stats").removesuffix(":corridas"))
        return sorted(rotas)

    def reconstruir_ranking(self, linhas: list[dict], corridas_por_rota: dict[str, dict[str, int]] | None = None) -> None:
        """Recria os rankings a partir de dados duráveis (MongoDB/Cassandra) — usado após perda do Redis."""
        pipe = self.r.pipeline(transaction=True)
        for key in self.r.scan_iter(match="ranking:rota:*", count=500):
            if corridas_por_rota is None and key.endswith(":corridas"):
                continue
            pipe.delete(key)
        for ln in linhas:
            membro = f"motorista:{ln['motorista_id']}"
            pipe.hset(k_ranking_stats(ln["rota"]), mapping={f"{membro}:soma": ln["soma"], f"{membro}:n": ln["n"]})
            pipe.zadd(k_ranking(ln["rota"]), {membro: ln["soma"] / ln["n"]})
        for rota, contagem in (corridas_por_rota or {}).items():
            if contagem:
                pipe.zadd(k_ranking_corridas(rota), {f"motorista:{m}": n for m, n in contagem.items()})
        pipe.execute()

    def remover_motorista(self, mid: str) -> None:
        pipe = self.r.pipeline()
        pipe.zrem(K_MOTORISTAS_GEO, mid)
        pipe.delete(k_online(mid))
        for key in self.r.scan_iter(match="ranking:rota:*", count=500):
            if key.endswith(":stats"):
                pipe.hdel(key, f"motorista:{mid}:soma", f"motorista:{mid}:n")
            else:
                pipe.zrem(key, f"motorista:{mid}")
        pipe.execute()

    def corrida_ativa_do_motorista(self, mid: str) -> str | None:
        return self.r.get(k_ativa(mid))

    # ---------------------------------------------------------------- eventos
    def publicar_evento_simples(self, evento: dict) -> str:
        """Eventos que não mudam estado de corrida (perfil criado/alterado/removido, expiração)."""
        payload = json.dumps(evento, ensure_ascii=False)
        pipe = self.r.pipeline(transaction=True)
        pipe.xadd(STREAM_EVENTOS, {"evento": payload})
        pipe.publish(CANAL_GERAL, payload)
        if evento.get("corrida_id"):
            pipe.publish(canal_corrida(evento["corrida_id"]), payload)
        return pipe.execute()[0]


def _parse_corrida(data: dict, passageiros: set, ttl: int) -> dict:
    out = dict(data)
    for k in ("vagas_total", "vagas_disponiveis"):
        if k in out:
            out[k] = int(out[k])
    for k in ("lat", "lon", "horario_saida_ts"):
        if k in out:
            out[k] = float(out[k])
    out["passageiros"] = sorted(passageiros)
    out["ttl_segundos"] = ttl
    out["fonte"] = "redis"
    return out
