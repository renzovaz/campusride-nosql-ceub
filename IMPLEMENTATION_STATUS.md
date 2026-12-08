# Status da implementação — CampusRide (Marco 2)

Última atualização: 08/12/2026. **Status: concluído e validado** contra os bancos reais.

## Critérios de conclusão

| Critério | Situação | Evidência |
|---|---|---|
| Quatro bancos integrados à aplicação | ✅ | `GET /health`; `test_health_conecta_aos_quatro_bancos` |
| Cada banco com funcionalidade real | ✅ | MongoDB perfis/avaliações · Redis estado/GEO/ranking/Pub/Sub/Stream · Cassandra histórico/analytics · Neo4j recomendação |
| Fluxo principal de caronas | ✅ | `test_fluxo_completo_da_carona` (oferta → vagas → em_andamento → concluída → avaliação) |
| Inserir e recuperar dados | ✅ | testes de integração por banco |
| Busca geoespacial | ✅ | `GEOSEARCH` em `/caronas/proximas` e `/motoristas/proximos`; `test_geosearch_respeita_raio` |
| Histórico e analytics | ✅ | `/historico/*`, `/analytics/*`; `test_volume_por_campus_e_hora_com_group_by` |
| Recomendações com Cypher real | ✅ | `graph_repo.CYPHER_RECOMENDAR_CARONAS`; `test_recomendacao_prioriza_trajeto_exato_e_afinidade` |
| Inicialização documentada | ✅ | README; `docker compose up -d --build --wait` |
| Dados fictícios | ✅ | `scripts/seed.py` (idempotente) |
| Testes executados e registrados | ✅ | seção abaixo |
| Documentação e roteiro | ✅ | `docs/*.md`, `scripts/demo.py` |

## Validação executada

Ambiente: WSL2 (Linux 6.18), Docker 29.9.2, Compose 5.6.1, Python 3.12.3. Imagens: `redis:7.4-alpine`,
`cassandra:4.1` (4.1.12), `mongo:7.0` (7.0.48), `neo4j:5.26-community` (5.26.34), `python:3.12-slim`.

1. **Subida do zero** (`docker compose down -v && docker compose up -d --build --wait`): todos os
   serviços *healthy*, `init` *Exited (0)*, em **97 s**. Bootstrap reexecutado sobre volumes existentes: *Exited (0)*.
2. **Seed** no container: 39 estudantes, 235 corridas históricas, 361 avaliações, 9 caronas ao vivo,
   10 posições GEO, projetor sem pendências.
3. **Idempotência do seed**: contagens nos 4 bancos antes/depois de rodar o seed de novo foram **idênticas**
   (`mongo.estudantes 39, mongo.avaliacoes 361, cass.corridas_por_motorista 244, cass.eventos_por_corrida 1171,
   neo4j.nos 333, neo4j.rels 1751, CARONA_COM.vezes 788, redis.disponiveis 6`).
4. **Testes**: `51 passed` no host e `51 passed` dentro do container (3 execuções seguidas no host, sem instabilidade).

   | Arquivo | Testes | Tipo |
   |---|---|---|
   | `tests/unit/test_domain.py` | 17 | regras de negócio puras |
   | `tests/unit/test_projector_unit.py` | 5 | retry/DLQ do projetor (com dublês) |
   | `tests/integration/test_redis.py` | 10 | Hash+TTL, GEOSEARCH, heartbeat, Lua concorrente, Sorted Set, expiração→Cassandra |
   | `tests/integration/test_cassandra.py` | 5 | idempotência, eventos fora de ordem, ordenação DESC, GROUP BY, sem ALLOW FILTERING |
   | `tests/integration/test_mongo.py` | 5 | CRUD, índices únicos, regras, validador `$jsonSchema`, schema flexível |
   | `tests/integration/test_neo4j.py` | 5 | projeção de perfil, recomendação, descarte por estado do Redis, afinidades, exclusão |
   | `tests/integration/test_fluxo_completo.py` | 4 | health, fluxo completo 4 bancos + WebSocket, fallback Cassandra, projetor drenado |

5. **Teste de mutação** (manual, revertido): ao desabilitar a checagem de vagas no Lua, o teste de concorrência
   falhou (`assert 10 == 3`); ao trocar o timestamp do evento pelo de chegada no Cassandra, o teste de ordem
   falhou (`'aguardando' == 'concluida'`). Os testes detectam regressões reais.
6. **Roteiro** `python -m scripts.demo` (no container): 12 passos sem erro; WebSocket recebeu os 4 eventos;
   evidência final mostrou a mesma corrida com `status=concluida` em Redis, Cassandra e Neo4j e média 5.0 no MongoDB.
7. `GET /docs` → 200 (31 rotas no OpenAPI); `GET /demo` → 200.

Não verificado: a página `/demo` foi validada por HTTP 200 e pelo mesmo WebSocket usado nos testes/roteiro,
mas **não** foi inspecionada visualmente num navegador nesta sessão.

## Decisões técnicas registradas
Ver `docs/architecture.md` §4 (consistência) e §6 (correções em relação ao Marco 1: bucket diário no
analytics, `corrida_id` na clustering, linhas idempotentes em vez de COUNTER, TTL relativo ao horário de
saída, UUID para corridas, chave GEO única).

## Limitações e pendências
- **Nó único por banco**: não demonstra alta disponibilidade/replicação (documentado, não executado).
- **Sem autenticação de usuários** na API: o `ator_id`/`autor_id` é informado no corpo (adequado à
  demonstração acadêmica; em produção viria de um token).
- **Cassandra sem autenticação** no ambiente local (padrão da imagem); Redis, MongoDB e Neo4j usam senha do `.env`.
- **Notificação de expiração** (Pub/Sub) não é durável: se a API estiver parada quando o TTL expirar, o
  histórico mantém o último status conhecido.
- `GET /ranking/rotas` e a remoção de motorista dos rankings usam `SCAN` (adequado à escala de ~30 rotas).
- O projetor roda dentro do processo da API; com várias réplicas da API, cada uma vira um consumidor do
  mesmo grupo (funciona), mas não foi testado com mais de uma réplica.
- O repositório não está sob Git (o diretório não era um repositório); nenhum commit foi criado.

## Como continuar
1. `docker compose up -d --build --wait && docker compose exec api python -m scripts.seed --reset`
2. `docker compose exec api pytest -q` (esperado: 51 passed)
3. Evoluções possíveis: autenticação (JWT), réplica de leitura Redis e cluster Cassandra de 3 nós no
   Compose para demonstrar `LOCAL_QUORUM` com falha de nó.
