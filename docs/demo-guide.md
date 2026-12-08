# Roteiro de demonstração — CampusRide (Marco 2)

Duração sugerida: **8–10 minutos** de demonstração, dentro da apresentação de 10–12 minutos.
Cada passo indica **qual banco** está sendo usado e **o que provar**.

Há dois jeitos de conduzir:
- **Automático**: `docker compose exec -it api python -m scripts.demo --pausar` executa os 12 passos
  abaixo, imprimindo o banco usado em cada um e esperando ENTER entre eles. É o recomendado ao vivo.
- **Manual**: Swagger em <http://localhost:8000/docs> (endpoints numerados por banco) ou os `curl` abaixo.

> Dica: deixe abertas três abas: Swagger (`/docs`), tempo real (`/demo`) e Neo4j Browser (`:7474`).

### Usando a versão online (sem instalar nada)
Os mesmos passos funcionam contra a demonstração pública, trocando `localhost:8000` por
`https://campusride-demo-wrxx694gx44v2p44-8000.app.github.dev` (Swagger em `/docs`, tempo real em `/demo`).
O roteiro automático também aceita a URL pública:
```bash
python -m scripts.demo --api https://campusride-demo-wrxx694gx44v2p44-8000.app.github.dev
```
Na versão online, os bancos não têm portas expostas (sem `redis-cli`/`cqlsh`/Neo4j Browser externos);
use `GET /demo/corridas/{id}/evidencias` para mostrar o conteúdo de cada banco. Os perfis da massa de
demonstração (RA `2250…`) não podem ser editados/excluídos: cadastre um estudante novo (ex.: RA `2259xxxx`).

---

## Preparação (antes da aula)

```bash
cp .env.example .env
docker compose up -d --build --wait          # ~2 min na 1ª vez
docker compose exec api python -m scripts.seed --reset
docker compose exec api pytest -q            # esperado: 54 passed
```
Imediatamente antes de apresentar (posições GEO expiram em 5 min, de propósito):
```bash
docker compose exec api python -m scripts.seed --posicoes
```

---

## 1. Iniciar os quatro bancos e a aplicação · *todos*
```bash
docker compose ps -a
curl -s localhost:8000/health
```
**Esperado**: `redis`, `cassandra`, `mongo`, `neo4j` e `api` *healthy*; `init` *Exited (0)*.
`/health` → `"status": "ok"` com versão e latência de cada banco (ex.: Cassandra `4.1.x`, Mongo `7.0.x`, `Neo4j/5.26.x`).
**Mensagem**: o serviço `init` criou keyspace/tabelas, validador Mongo, constraints Neo4j e consumer group do Stream.
Volumes persistentes e nó único (não é alta disponibilidade, ver architecture.md §7).

## 2. Popular os bancos · *todos*
```bash
docker compose exec api python -m scripts.seed
```
**Esperado**: 13 motoristas + 26 passageiros, ~235 corridas históricas, ~360 avaliações, 9 caronas ao vivo.
Rodar de novo não duplica (idempotente).

## 3. Consultar/cadastrar estudante · **MongoDB**
```bash
curl -s localhost:8000/estudantes/22500118     # motorista 118 do Marco 1
curl -s localhost:8000/estudantes/22500301     # passageira Beatriz (sem subdocumento "motorista")
curl -s -X POST localhost:8000/estudantes -H 'Content-Type: application/json' -d '{
  "ra":"22599001","nome":"Ana Souza","email":"ana.souza@sempreceub.example","campus":"ceub_asa_norte",
  "preferencias":{"bairro_origem":"noroeste","estilo":["conversa","musica"]},
  "motorista":{"veiculo":{"placa":"ANA-1B23","modelo":"Fiat Pulse","lugares":3}}}'
```
**Provar**: documento com subdocumentos (`preferencias`, `motorista.veiculo`, `avaliacao.ultimas`);
passageiro e motorista na mesma coleção com formatos diferentes (schema flexível).
Mostrar o validador: `POST` com `"lugares": 9` → 422; e-mail repetido → 409.
No `mongosh` (opcional):
```bash
docker compose exec mongo mongosh -u root -p <MONGO_ROOT_PASSWORD> --quiet \
  --eval 'db.getSiblingDB("campusride").estudantes.findOne({_id:"22500118"},{motorista:1,avaliacao:1})'
```

## 4. Cadastrar uma carona · **Redis** (+ MongoDB na validação)
```bash
curl -s -X POST localhost:8000/caronas -H 'Content-Type: application/json' -d '{
  "motorista_id":"22599001","origem":"noroeste","destino":"ceub_asa_norte",
  "horario_saida":"<daqui a 20 min, ex.: 2026-12-08T19:40:00-03:00>","vagas":3}'
```
Guarde o `id` retornado (`CID`). **Provar no Redis**:
```bash
docker compose exec redis redis-cli -a <REDIS_PASSWORD> HGETALL corrida:id:<CID>
docker compose exec redis redis-cli -a <REDIS_PASSWORD> TTL corrida:id:<CID>
```
**Mensagem**: Hash com TTL (solicitação órfã expira sozinha); um único script Lua gravou Hash,
índices GEO/ZSET, evento no Stream e Pub/Sub. Ofertar uma 2ª carona com a mesma motorista → 409.

## 5. Localização de motoristas · **Redis GEOSEARCH**
```bash
curl -s -X PUT localhost:8000/estudantes/22599001/localizacao -H 'Content-Type: application/json' \
  -d '{"lat":-15.7448,"lon":-47.9105}'
curl -s "localhost:8000/motoristas/proximos?lat=-15.7672&lon=-47.8925&raio_km=5"
curl -s "localhost:8000/caronas/proximas?lat=-15.7440&lon=-47.9130&raio_km=3"
```
**Esperado**: lista ordenada por distância (km) e o comando executado
(`GEOSEARCH motoristas:geo FROMLONLAT … BYRADIUS 5 km ASC WITHDIST WITHCOORD`). Motoristas sem
heartbeat (TTL de 5 min) não aparecem; diminuir `raio_km` reduz a lista.

## 6. Ranking de motoristas · **Redis Sorted Set**
```bash
curl -s localhost:8000/ranking/rotas/asa_norte-ceub_asa_norte
curl -s "localhost:8000/ranking/rotas/asa_norte-ceub_asa_norte?criterio=corridas"
docker compose exec redis redis-cli -a <REDIS_PASSWORD> ZREVRANGE ranking:rota:asa_norte-ceub_asa_norte 0 -1 WITHSCORES
```
**Esperado**: vários motoristas na rota (no seed de 08/12/2026: 204, 131, 118 e 097, os mesmos do exemplo do Marco 1) ordenados pela média; os valores variam conforme a data do seed, pois o histórico cobre os 30 dias anteriores.

## 7. Solicitar vaga e atualizar status · **Redis** · 8. Tempo real · **Pub/Sub + WebSocket**
Abra <http://localhost:8000/demo?corrida=CID> **antes**. Depois:
```bash
curl -s -X POST localhost:8000/caronas/<CID>/solicitacoes -H 'Content-Type: application/json' -d '{"passageiro_id":"22500301"}'
curl -s -X PATCH localhost:8000/caronas/<CID>/status -H 'Content-Type: application/json' -d '{"status":"em_andamento","ator_id":"22599001"}'
curl -s -X PATCH localhost:8000/caronas/<CID>/status -H 'Content-Type: application/json' -d '{"status":"concluida","ator_id":"22599001"}'
curl -s -X POST localhost:8000/caronas/<CID>/avaliacoes -H 'Content-Type: application/json' -d '{"autor_id":"22500301","nota":5}'
```
**Esperado**: cada comando aparece **na hora** na página `/demo`:
`vaga_solicitada (vagas 2/3)` → `aguardando → em_andamento` → `em_andamento → concluida`.
Regras para mostrar: repetir a solicitação → 409; `concluida` direto de `aguardando` → 409;
outra pessoa mudar o status → 403; iniciar sem passageiro → 422.
A avaliação grava no MongoDB e atualiza o ZSET (repetir o passo 6 mostra a motorista no ranking de `noroeste-ceub_asa_norte`).

## 9. Histórico da corrida · **Cassandra**
```bash
curl -s -X POST localhost:8000/admin/projetor/drenar         # garante que o projetor alcançou (eventual)
curl -s localhost:8000/historico/corridas/<CID>
curl -s "localhost:8000/historico/motoristas/22500118?limite=5"
docker compose exec cassandra cqlsh -e "SELECT * FROM campusride.corridas_por_motorista WHERE motorista_id='22500118' LIMIT 5;"
```
**Esperado**: 5 eventos em ordem (`corrida_criada`, `vaga_solicitada`, `status_alterado`×2) e snapshot
`status_atual: concluida`; histórico do motorista em ordem **decrescente** sem `ORDER BY` (clustering DESC).
**Mensagem**: o Cassandra foi escrito pelo projetor a partir do Redis Stream (outbox), não pela requisição.

## 10. Indicadores analíticos · **Cassandra**
```bash
curl -s localhost:8000/analytics/campus/ceub_asa_norte/horarios        # GROUP BY hora numa partição (hoje)
curl -s localhost:8000/analytics/campus/ceub_asa_norte                 # últimos 30 dias, 1 partição/dia
curl -s localhost:8000/analytics/campi                                 # comparativo + hora de pico
curl -s localhost:8000/analytics/motoristas/22500118/resumo
```
**Esperado**: pico às 7h e às 12h/18h; cada resposta mostra a tabela, a partition key e o CQL usado.

## 11. Recomendação baseada em relacionamentos · **Neo4j**
```bash
curl -s "localhost:8000/recomendacoes/caronas?estudante_id=22500301&origem=noroeste&destino=ceub_asa_norte"
curl -s localhost:8000/recomendacoes/estudantes/22500301/afinidades
```
**Esperado**: caronas ordenadas por `score`, com a justificativa vinda do grafo
(`trajeto_exato`, `caronas_juntos`, `preferencias_comuns`, `amigos_em_comum`). No seed de 08/12/2026:
Carlos (`asa_norte`, trajeto apenas *semelhante*, 5 caronas com a Beatriz, 2 preferências em comum)
fica com score 13,0, à frente de Fernanda (`noroeste`, trajeto exato, 2 caronas juntas) com 12,0.
**Mensagem**: a afinidade no grafo pesou mais que a rota exata, e uma carona de Taguatinga nunca
aparece (sem semelhança de trajeto).
No Neo4j Browser (<http://localhost:7474>):
```cypher
MATCH (b:Estudante {id:'22500301'})-[r:CARONA_COM]-(m:Estudante) RETURN b, r, m;
MATCH p=(:Estudante {id:'22500301'})-[:FAZ_TRAJETO]->(:Trajeto)-[:PARTE_DE|CHEGA_EM]->(:Local) RETURN p;
```

## Fecho: a mesma corrida nos quatro bancos
```bash
curl -s localhost:8000/demo/corridas/<CID>/evidencias
```
Mostra lado a lado: Hash/TTL/Set/GEO no Redis, eventos e snapshot no Cassandra, nó e relações no
Neo4j, perfil e média no MongoDB.

---

## Perguntas prováveis e onde está a resposta
| Pergunta | Resposta curta | Onde |
|---|---|---|
| E se o Cassandra cair? | Caronas continuam (Redis); eventos ficam no Stream e são reprocessados | architecture.md §4.5 · `GET /admin/projetor` |
| Como evitam duplicar histórico? | Chaves determinísticas + `USING TIMESTAMP` do evento | architecture.md §4.3–4.4 |
| Dois alunos pegam a última vaga ao mesmo tempo? | Script Lua atômico; teste com 10 threads | `test_lua_impede_overbooking…` |
| Por que não `COUNTER` no analytics? | Contadores não são idempotentes | schema.cql, architecture.md §5 |
| A recomendação é regra fixa? | Não, é um Cypher sobre o grafo; o backend só repassa parâmetros | `graph_repo.py` |
| Isso é alta disponibilidade? | Não; é nó único. A topologia de produção está descrita, não executada | architecture.md §7 |
