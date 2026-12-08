# CampusRide — Entrega do Marco 2

**Projeto Incremental · Bancos de Dados NoSQL: Persistência e Distribuição de Big Data · CEUB**

## 1. Projeto

**CampusRide**: aplicativo de carona solidária universitária que conecta estudantes que precisam de
transporte a estudantes que oferecem caronas, reduzindo o custo de deslocamento e o fluxo de
veículos no entorno dos campi.

## 2. Solução

Uma API (FastAPI) que implementa o fluxo completo de caronas: cadastro de estudantes e motoristas,
oferta de carona, busca por proximidade, solicitação de vaga, mudança de status em tempo real
(`aguardando → em andamento → concluída`), avaliação, ranking de motoristas por rota, histórico e
indicadores por campus/horário, e recomendação de caronas por afinidade. Cada uma das quatro
famílias NoSQL atende ao tipo de dado e de consulta para o qual é mais adequada, e as quatro estão
integradas no mesmo fluxo de negócio.

## 3. Tecnologias

| Camada | Tecnologia |
|---|---|
| API e documentação | Python 3.12 · FastAPI · Swagger/OpenAPI · WebSocket |
| Chave-valor | Redis 7.4 (Hash + TTL, GEO, Sorted Set, Pub/Sub, Streams, Lua) |
| Wide-column | Apache Cassandra 4.1 |
| Documentos | MongoDB 7.0 |
| Grafos | Neo4j 5.26 Community (Cypher) |
| Infraestrutura | Docker Compose · GitHub Actions (CI) · GitHub Codespaces (demonstração online) · Caddy (HTTPS em VM) |
| Testes | Pytest: 54 testes, sendo 32 de integração contra os quatro bancos reais |

## 4. Arquitetura implementada

| Responsabilidade | Banco | Estrutura |
|---|---|---|
| Perfis de estudante, preferências, veículo e avaliações | MongoDB | coleção `estudantes` com subdocumentos + `avaliacoes` (índice único) |
| Estado atual da corrida | Redis | Hash `corrida:id:{id}` com TTL; mudanças atômicas por script Lua |
| Busca por proximidade | Redis | `GEOSEARCH` em `motoristas:geo` / `caronas:geo` |
| Ranking de motoristas por rota | Redis | Sorted Set `ranking:rota:{rota}` |
| Tempo real | Redis | Pub/Sub → WebSocket (`/ws/corridas`, página `/demo`) |
| Histórico e analytics | Cassandra | `corridas_por_motorista`, `corridas_por_campus_dia`, `eventos_por_corrida` (query-first) |
| Relacionamentos e recomendação | Neo4j | `(:Estudante)-[:CARONA_COM]-(:Estudante)`, `(:Trajeto)`, `(:Local)-[:VIZINHO_DE]-(:Local)` |

**Integração e consistência (modelo BASE/AP do Marco 1):** toda mudança de corrida grava, numa
única operação atômica do Redis, o estado, o evento num Redis Stream (*outbox*) e a publicação
em tempo real. Um projetor consome o Stream e grava no Cassandra e no Neo4j com escritas
idempotentes (`USING TIMESTAMP` do evento, `MERGE`). Eventos duplicados ou fora de ordem não
corrompem o histórico, e a queda de um banco não interrompe as caronas: os eventos ficam pendentes
e são reprocessados quando ele volta.

Detalhes: [`docs/architecture.md`](architecture.md) · [`docs/data-model.md`](data-model.md).

## 5. Repositório público

<https://github.com/renzovaz/campusride-nosql-ceub>

Integração contínua (testes contra os quatro bancos reais a cada push):
<https://github.com/renzovaz/campusride-nosql-ceub/actions/workflows/ci.yml>

## 6. Demonstração online

Página de eventos em tempo real:
<https://campusride-demo-wrxx694gx44v2p44-8000.app.github.dev/demo>

## 7. Documentação Swagger

<https://campusride-demo-wrxx694gx44v2p44-8000.app.github.dev/docs>

Saúde dos quatro bancos: <https://campusride-demo-wrxx694gx44v2p44-8000.app.github.dev/health>

## 8. Como acessar e testar

1. Abra o Swagger. Na **primeira** visita, o GitHub mostra o aviso *"You are about to access a
   development port served by someone's codespace"*: clique em **Continue** (aparece uma vez por sessão).
2. Abra `/demo` em outra aba: ela recebe os eventos em tempo real.
3. No Swagger, use **Try it out** na sequência abaixo:

| Passo | Endpoint | Banco | O que observar |
|---|---|---|---|
| 1 | `GET /health` | todos | os quatro bancos com `"ok": true` |
| 2 | `GET /estudantes/22500118` | MongoDB | documento com `motorista.veiculo` e `avaliacao` |
| 3 | `POST /estudantes` (exemplo pronto; troque `ra`, `email` e `placa`) | MongoDB | perfil novo de motorista |
| 4 | `POST /caronas` com o seu RA, `origem: noroeste`, `destino: ceub_asa_norte`, horário futuro | Redis | `status: aguardando`, `ttl_segundos` |
| 5 | `GET /motoristas/proximos` (lat `-15.7672`, lon `-47.8925`, raio 5) | Redis GEO | motoristas ordenados por distância |
| 6 | `GET /ranking/rotas/asa_norte-ceub_asa_norte` | Redis ZSET | ranking por média de avaliação |
| 7 | `POST /caronas/{id}/solicitacoes` com `passageiro_id: 22500301` | Redis | evento aparece na página `/demo` |
| 8 | `PATCH /caronas/{id}/status`: `em_andamento` e depois `concluida` (`ator_id` = seu RA) | Redis | transições ao vivo na `/demo` |
| 9 | `GET /historico/corridas/{id}` e `GET /historico/motoristas/22500118` | Cassandra | linha do tempo e histórico em ordem decrescente |
| 10 | `GET /analytics/campus/ceub_asa_norte` e `GET /analytics/campi` | Cassandra | volume por dia/hora e hora de pico |
| 11 | `GET /recomendacoes/caronas?estudante_id=22500301&origem=noroeste&destino=ceub_asa_norte` | Neo4j | caronas pontuadas por trajeto e afinidade |
| 12 | `GET /demo/corridas/{id}/evidencias` | todos | a mesma corrida vista pelos quatro bancos |

Usuários fictícios úteis: motorista **22500118** (Carlos) e passageira **22500301** (Beatriz).
Roteiro detalhado: [`docs/demo-guide.md`](demo-guide.md).

## 9. Funcionalidades demonstráveis

- CRUD de perfis com subdocumentos, validador `$jsonSchema` e índices únicos (MongoDB).
- Oferta de carona com TTL, sem overbooking (Lua atômico) e sem duas ofertas simultâneas do mesmo motorista (Redis).
- Busca de motoristas e caronas próximas com `GEOSEARCH` (Redis).
- Ranking por rota com Sorted Set, por avaliação e por número de corridas (Redis).
- Atualização de status em tempo real via Pub/Sub + WebSocket, visível na página `/demo`.
- Histórico do motorista, linha do tempo da corrida e volume por campus/hora com `GROUP BY` numa partição (Cassandra).
- Recomendação de caronas e de parceiros de trajeto por consultas Cypher (Neo4j).
- Endpoint de evidências que mostra a mesma corrida nos quatro bancos.

## 10. Observações técnicas

- **Dados fictícios.** Nomes, RAs, e-mails (`*.example`) e placas da massa de demonstração são inventados.
- **Ambiente de demonstração online.** A pilha completa (API + 4 bancos, volumes persistentes,
  bancos acessíveis só pela rede privada) roda num GitHub Codespace com HTTPS. O Codespace **desliga
  após 4 h sem uso** e tem cota mensal gratuita limitada; se o link estiver fora do ar,
  o dono do Codespace (conta GitHub `renzovaz`) o religa em <https://github.com/codespaces>
  (*Start*); a pilha sobe sozinha, a porta volta a ser pública e os dados são preservados.
  Para hospedagem contínua, o repositório inclui `deploy/vm-setup.sh` (VM Linux + Caddy/HTTPS).
- **Proteções da versão pública:** limite de requisições por IP, rotas administrativas com token,
  perfis da massa de demonstração protegidos contra edição/exclusão. Não há autenticação de
  usuários (fora do escopo acadêmico).
- **Posições GEO:** o TTL de 5 min dos motoristas reais foi mantido; um serviço simula o
  *heartbeat* dos motoristas fictícios a cada 4 min, mantendo a busca demonstrável.
- **Nó único por banco:** demonstra modelagem e integração, não alta disponibilidade/replicação
  (a topologia de produção está descrita em `docs/architecture.md` §7).
