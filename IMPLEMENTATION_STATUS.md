# Status da implementação — CampusRide (Marco 2)

Última atualização: 08/12/2026. **Status: concluído, publicado e validado externamente.**

## Etapa 2 — Publicação e deploy (08/12/2026)

| Item | Resultado |
|---|---|
| Repositório público | <https://github.com/renzovaz/campusride-nosql-ceub> (branch `main`) |
| CI | <https://github.com/renzovaz/campusride-nosql-ceub/actions/workflows/ci.yml> — execuções reais com sucesso (ver abaixo) |
| Demonstração online | <https://campusride-demo-wrxx694gx44v2p44-8000.app.github.dev/demo> |
| Swagger | <https://campusride-demo-wrxx694gx44v2p44-8000.app.github.dev/docs> |
| Plataforma | GitHub Codespaces (`basicLinux32gb`: 2 vCPU, 8 GB), pilha completa via Docker Compose + override de produção |

### Auditoria antes da publicação
- Sem `.env` real, `.venv`, caches, logs, PDFs, tokens ou chaves no Git (verificado no staging e por `.gitignore`).
- Nenhum nome/RA real dos integrantes no código; e-mails de exemplo trocados para o domínio reservado `.example`.
- Teste instável encontrado e corrigido: RAs aleatórios colidiam com resíduos do banco de teste
  (25/25 execuções verdes após a correção). Modo CI: `CAMPUSRIDE_REQUIRE_DBS=1` transforma "banco ausente" em erro.

### Mudanças para a versão pública (desligadas no desenvolvimento)
Rate limit por IP (Redis), `X-Admin-Token` nas rotas administrativas, perfis do seed (RA `2250…`)
protegidos, `demo-refresher` (heartbeat simulado dos motoristas fictícios, TTL real de 5 min mantido),
seed com caronas "ao vivo" por janela de 4 h. +3 testes (54 no total).

### Validação externa executada (pela internet, contra o domínio público)
1. `/`, `/docs`, `/openapi.json` (31 rotas), `/demo`, `/health` → 200; health com os 4 bancos `ok`.
2. Navegador automatizado: Swagger renderizado (9 grupos, 36 operações); página `/demo` conectou o
   WebSocket e exibiu ao vivo `perfil_atualizado`, `corrida_criada` e `vaga_solicitada` disparados
   por outro cliente; sem erros de console.
3. `scripts/demo.py --api <url pública>`: 12 passos OK — MongoDB (perfil/cadastro), Redis (carona,
   GEOSEARCH, ranking), WebSocket `wss://` (4 eventos), fluxo completo da carona, avaliação,
   Cassandra (linha do tempo + analytics), Neo4j (recomendação Cypher), evidências nos 4 bancos.
4. Proteções: DELETE em perfil do seed → 403; rota admin sem token → 403; porta 7474 (Neo4j) não
   acessível externamente; rate limit registra o IP real do visitante.
5. Persistência: contagens idênticas (MongoDB 41 estudantes, Cassandra 23 corridas do motorista 118,
   Neo4j 339 nós, carona ativa no Redis) antes/depois de **parar e religar** o codespace e depois de
   um **novo deploy (rebuild)**. Após o rebuild, a porta voltou a ser pública automaticamente e o
   health respondeu 200 em 99 s.
6. Deploy de produção com Caddy/HTTPS testado localmente a partir de uma cópia limpa do repositório
   (bancos sem portas no host, HSTS, `wss://`, persistência após `down`/`up`).

### Limitações do deploy atual e ações manuais
- **Codespaces não é hospedagem contínua:** desliga após **4 h sem atividade no editor/terminal**
  (requisições HTTP não contam) e, desligado, a URL responde **401**. Religar: <https://github.com/codespaces>
  → *Start* (conta `renzovaz`); a pilha e a porta pública voltam sozinhas em ~2 min.
- Cota gratuita do GitHub Free: 120 core-hours/mês (≈ 60 h nesta máquina de 2 núcleos) e 15 GB de
  armazenamento. Sem forma de pagamento cadastrada, o GitHub suspende ao fim da cota (sem cobrança).
- Na primeira visita, o navegador mostra o aviso de "development port" do GitHub: clicar em **Continue**.
- **Para hospedagem 24/7** é necessária uma conta de nuvem, que só o titular pode criar.
  Recomendado: **Oracle Cloud Always Free** (VM Ampere A1, até 4 OCPU/24 GB, gratuita
  permanentemente; exige cartão apenas para verificação). Alternativa: **Azure for Students**
  (US$ 100 de crédito sem cartão, VM B2s). Com a VM criada e as portas 80/443 liberadas:
  `sudo bash deploy/vm-setup.sh` (testado localmente; **não executado numa VM real**).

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

## Como continuar
1. `docker compose up -d --build --wait && docker compose exec api python -m scripts.seed --reset`
2. `docker compose exec api pytest -q` (esperado: 54 passed)
3. Evoluções possíveis: autenticação (JWT), réplica de leitura Redis e cluster Cassandra de 3 nós no
   Compose para demonstrar `LOCAL_QUORUM` com falha de nó.
