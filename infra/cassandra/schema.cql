-- CampusRide — schema Cassandra (modelagem query-first).
-- Aplicado de forma idempotente por `python -m app.bootstrap` (serviço `init` do Compose).
-- O nome do keyspace é substituído pelo valor de CASSANDRA_KEYSPACE (testes usam campusride_test).
--
-- Ambiente local: 1 nó, RF=1. Em produção: NetworkTopologyStrategy com RF=3 por DC
-- e escrita/leitura LOCAL_QUORUM (ver docs/architecture.md).

CREATE KEYSPACE IF NOT EXISTS campusride
  WITH replication = {'class': 'NetworkTopologyStrategy', 'dc1': 1}
  AND durable_writes = true;

USE campusride;

-- Q1 — "Histórico de corridas de um motorista, mais recentes primeiro."
--   SELECT * FROM corridas_por_motorista WHERE motorista_id = ? LIMIT ?;
-- Partition key: motorista_id (hash -> distribui motoristas pelo anel).
-- Clustering: data_corrida DESC (histórico já ordenado no disco) + corrida_id
--   (desempate: dois registros no mesmo instante não se sobrescrevem).
-- Sem bucket de tempo: ~4 corridas/dia/motorista ≈ 1.500 linhas/ano (< 1 MB/ano);
-- a partição continua pequena por décadas (ver docs/data-model.md).
CREATE TABLE IF NOT EXISTS corridas_por_motorista (
  motorista_id  text,
  data_corrida  timestamp,
  corrida_id    uuid,
  status        text,
  origem        text,
  destino       text,
  rota          text,
  campus        text,
  vagas_total   int,
  passageiros   set<text>,
  iniciada_em   timestamp,
  concluida_em  timestamp,
  atualizado_em timestamp,
  PRIMARY KEY ((motorista_id), data_corrida, corrida_id)
) WITH CLUSTERING ORDER BY (data_corrida DESC, corrida_id ASC);

-- Q2/Q3 — "Volume de corridas/solicitações por campus e por horário."
--   SELECT hora, COUNT(*), SUM(solicitacoes) FROM corridas_por_campus_dia
--     WHERE campus = ? AND dia = ? GROUP BY hora;
-- Evolução da tabela solicitacoes_por_campus_hora do Marco 1: particionar só por
-- (campus, hora-do-dia) criaria partições que crescem para sempre (hora 7 de todos os
-- dias numa única partição). Usamos bucket diário: partição = (campus, dia), e a hora
-- vira clustering column, o que permite GROUP BY hora numa única leitura de partição.
-- Uma linha por corrida (upsert idempotente) em vez de tabela COUNTER: contadores do
-- Cassandra não são idempotentes, e reprocessar um evento duplicado contaria duas vezes.
CREATE TABLE IF NOT EXISTS corridas_por_campus_dia (
  campus        text,
  dia           date,
  hora          int,
  corrida_id    uuid,
  motorista_id  text,
  rota          text,
  status        text,
  vagas_total   int,
  solicitacoes  int,
  PRIMARY KEY ((campus, dia), hora, corrida_id)
) WITH CLUSTERING ORDER BY (hora ASC, corrida_id ASC);

-- Q4 — "Linha do tempo (auditoria) de uma corrida" + snapshot da corrida.
--   SELECT * FROM eventos_por_corrida WHERE corrida_id = ?;
-- Colunas STATIC guardam o snapshot (1 valor por partição): quando o Hash do Redis
-- expira (TTL), a API ainda consegue responder GET /corridas/{id} a partir daqui.
-- evento_id na chave torna a gravação idempotente (evento reentregue = mesma linha).
CREATE TABLE IF NOT EXISTS eventos_por_corrida (
  corrida_id      uuid,
  ocorrido_em     timestamp,
  evento_id       uuid,
  tipo            text,
  status_anterior text,
  status_novo     text,
  ator_id         text,
  detalhes        map<text, text>,
  motorista_id    text static,
  origem          text static,
  destino         text static,
  rota            text static,
  campus          text static,
  horario_saida   timestamp static,
  vagas_total     int static,
  status_atual    text static,
  PRIMARY KEY ((corrida_id), ocorrido_em, evento_id)
) WITH CLUSTERING ORDER BY (ocorrido_em ASC, evento_id ASC);
