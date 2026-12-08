# Arquitetura — CampusRide

## 1. Visão geral

Aplicação **modular única** (FastAPI) que usa quatro bancos NoSQL, cada um no papel em que é
mais forte. Não há microserviços: um processo de API com um **projetor de eventos** rodando em
thread (que poderia ser separado num worker sem mudar código).

```
                 ┌───────────────────────────── API FastAPI (app/) ─────────────────────────────┐
  HTTP / WS ───▶ │  api/  ──▶  services/ (students, rides)  ──▶  repositories/                   │
                 │                     │                            │                            │
                 │                     │ síncrono                   │                            │
                 │        ┌────────────┴───────────┐                 │                            │
                 │        ▼                        ▼                 │                            │
                 │   MongoDB (perfil)      Redis (estado+evento)     │                            │
                 │                          │  Lua atômico:          │                            │
                 │                          │  HSET/ZADD/GEOADD      │                            │
                 │                          │  + XADD (Stream)       │                            │
                 │                          │  + PUBLISH (Pub/Sub) ──┼──▶ WebSocket /ws/corridas  │
                 │                          ▼                        │                            │
                 │              projetor (thread, consumer group)    │                            │
                 │                 │ assíncrono, idempotente         │                            │
                 │        ┌────────┴────────┐                        │                            │
                 │        ▼                 ▼                        │                            │
                 │   Cassandra          Neo4j                        │                            │
                 │   (histórico,        (grafo de relacionamentos,   │                            │
                 │    analytics)         recomendação)               │                            │
                 └──────────────────────────────────────────────────────────────────────────────┘
```

## 2. Responsabilidade de cada banco

| Banco | Fonte da verdade de… | Escrito quando | Lido quando |
|---|---|---|---|
| **MongoDB** | perfis (estudante, preferências, veículo) e avaliações | cadastro/edição de perfil; avaliação de corrida | validar motorista/passageiro antes de qualquer operação; enriquecer ranking/geo com nome e veículo |
| **Redis** | estado **atual** das corridas, posição dos motoristas, rankings | criar carona, solicitar vaga, mudar status, publicar localização, avaliar | listar caronas, buscar por proximidade, consultar status, ranking, validar vagas das recomendações |
| **Cassandra** | histórico **durável** e analytics | projetor, a cada evento de corrida | histórico do motorista, linha do tempo da corrida, volume por campus/horário; fallback quando o Hash do Redis já expirou |
| **Neo4j** | relacionamentos (quem anda com quem, trajetos, vizinhança) | projetor (corridas e perfis) | recomendação de caronas e de parceiros de trajeto |

Redis é a fonte da verdade do *agora*; Cassandra do *passado*; MongoDB de *quem é quem*;
Neo4j de *quem se relaciona com quem*. Cada dado tem **um** dono; os outros bancos guardam
projeções derivadas dele.

## 3. Fluxo de dados das operações principais

| Passo do negócio | Endpoint | MongoDB | Redis | Cassandra | Neo4j |
|---|---|---|---|---|---|
| Cadastrar estudante | `POST /estudantes` | **insert** (validador `$jsonSchema`) | XADD `perfil_atualizado` | — | projetor: MERGE `:Estudante`, `ESTUDA_EM`, `PREFERE`, `FAZ_TRAJETO` |
| Ofertar carona | `POST /caronas` | lê motorista/veículo | **Lua**: SET NX corrida ativa, HSET+EXPIRE, ZADD disponíveis, GEOADD, XADD, PUBLISH | projetor: 3 tabelas | projetor: `:Corrida`, `OFERECE`, `PERCORRE` |
| Buscar perto | `GET /caronas/proximas`, `GET /motoristas/proximos` | nomes/veículo | **GEOSEARCH** + HGETALL / heartbeat | — | — |
| Solicitar vaga | `POST /caronas/{id}/solicitacoes` | lê passageiro | **Lua**: checa status/duplicidade/vagas, SADD, HINCRBY −1, XADD, PUBLISH | projetor | projetor: `PARTICIPA_DE` |
| Mudar status | `PATCH /caronas/{id}/status` | — | **Lua** compare-and-set de status, TTL, ZINCRBY (concluída), XADD, PUBLISH | projetor (+ `iniciada_em`/`concluida_em`) | projetor; ao concluir: `CARONA_COM`, `FAZ_TRAJETO` |
| Avaliar | `POST /caronas/{id}/avaliacoes` | **insert** (índice único) + update em pipeline da média | Lua: média por rota no ZSET | — | — |
| Recomendar | `GET /recomendacoes/caronas` | valida estudante | filtra candidatos por vagas/status atuais | — | **Cypher** de semelhança/afinidade |
| Histórico/analytics | `GET /historico/…`, `GET /analytics/…` | — | — | **SELECT por partição** | — |

## 4. Consistência entre bancos (sem transação distribuída)

Os quatro bancos **não** participam de uma transação comum. A implementação assume isso
explicitamente, seguindo o modelo **BASE / AP** definido no Marco 1:

### 4.1 Outbox no Redis (atomicidade local)
Toda mudança de estado de corrida é **um script Lua** (`app/repositories/redis_repo.py`): o Redis
executa o script inteiro sem intercalar outros comandos. No mesmo script: valida a regra, muda o
Hash, atualiza índices, **anexa o evento ao Stream** `stream:corridas:eventos` e publica no Pub/Sub.
Não existe a janela "gravou o estado mas perdeu o evento".

### 4.2 Projetor com entrega pelo menos uma vez
`app/services/projector.py` consome o Stream com **consumer group** (`XREADGROUP`). Só confirma
(`XACK`) depois que **Cassandra e Neo4j** aplicaram o evento. Se a API cair no meio, a mensagem
continua na *pending entries list* e é reivindicada com `XAUTOCLAIM`.

### 4.3 Duplicidade de eventos → escritas idempotentes
- **Cassandra**: chave primária determinística (`corrida_id`, `evento_id`); reprocessar sobrescreve a
  mesma linha. Analytics usa **uma linha por corrida** com valores absolutos (`solicitacoes = nº de
  passageiros`) em vez de tabela `COUNTER`, que não é idempotente.
- **Neo4j**: `MERGE` em tudo; contadores de relacionamento (`CARONA_COM.vezes`, `FAZ_TRAJETO.vezes`)
  são derivados da **lista de corridas** que os geraram, então o mesmo evento não incrementa duas vezes.
- **MongoDB** (avaliação): `_id = "<corrida>:<autor>"` + índice único → a 2ª tentativa recebe HTTP 409.

Teste que comprova: `test_fluxo_completo_da_carona` reaplica todos os eventos da corrida e verifica
que nada mudou; `test_evento_reentregue_nao_duplica`.

### 4.4 Eventos fora de ordem → `USING TIMESTAMP`
O Cassandra resolve conflitos por *last-write-wins*. Gravamos com `USING TIMESTAMP <instante em que
o evento ocorreu>`, não o instante de chegada; um evento antigo reentregue depois de um novo perde.
No Neo4j, `Corrida.ts_us` guarda o timestamp do último evento aplicado e o upsert ignora eventos
mais antigos. Teste: `test_evento_antigo_fora_de_ordem_nao_regride_status` (e um teste de mutação
confirmou que, sem isso, o status regride para `aguardando`).

### 4.5 Falha parcial
| Falha | Comportamento |
|---|---|
| Cassandra ou Neo4j fora do ar | Caronas continuam funcionando (Redis). Eventos ficam pendentes no Stream e são reprocessados quando o banco volta. Erros de conexão **não** contam para a DLQ (`TRANSITORIAS` no projetor; teste unitário `test_falha_transitoria_nao_vai_para_dlq_nem_confirma`). |
| Evento malformado / bug | Após 5 tentativas vai para `stream:corridas:eventos:dlq`; `POST /admin/projetor/dlq/reprocessar` devolve ao stream após a correção. |
| Redis fora ao propagar perfil | Perfil já está salvo no MongoDB; tenta-se atualizar o Neo4j direto; se também falhar, resposta indica `sincronizacao_grafo: "pendente"` e `POST /admin/reconciliar/grafo` ressincroniza a partir do MongoDB. |
| Redis falha após avaliação salva no MongoDB | Ranking fica defasado; `POST /admin/ranking/reconstruir` recalcula os Sorted Sets a partir do MongoDB (notas) e Cassandra (corridas concluídas). |
| Perda total do Redis | Estado de corridas ativas é perdido (dado volátil por natureza); histórico continua no Cassandra e `GET /caronas/{id}` passa a responder do Cassandra (`"fonte": "cassandra"`). AOF habilitado reduz esse risco. |

### 4.6 Divergência temporária (consistência eventual) visível e tratada
- O grafo pode estar alguns milissegundos atrás do Redis. A recomendação **consulta o Neo4j e depois
  revalida vagas/status no Redis**, descartando o que já lotou (`descartadas_por_estado_desatualizado`).
  Teste: `test_recomendacao_descarta_carona_lotada_no_redis` (para o projetor de propósito).
- Logo após uma escrita, o histórico do Cassandra pode ainda não ter o evento; os testes usam
  `wait_until` e a demonstração chama `POST /admin/projetor/drenar`.
- `GET /admin/projetor` mostra pendentes, não lidos e DLQ.

### 4.7 Soft state (TTL) e reconciliação
- Corrida `aguardando`: TTL = tempo até a saída + 2 h (solicitação órfã expira sozinha, Marco 1).
- `em_andamento`: 4 h; `concluida`/`cancelada`: 1 h no Redis e depois some (já está no Cassandra).
- Heartbeat de motorista `motorista:{id}:online`: 5 min; sem heartbeat, some do `GEOSEARCH`.
- Quando o Hash expira, o Redis emite notificação (`notify-keyspace-events Ex`); o listener gera
  `corrida_expirada`, e o Cassandra marca `expirada` com **LWT** (`IF status_atual IN ('aguardando',
  'em_andamento')`), então uma corrida concluída nunca é rebaixada para expirada. Teste:
  `test_ttl_expira_corrida_e_historico_reflete_expirada`.
- Limitação: Pub/Sub de expiração não é durável; se a API estiver parada no instante da expiração,
  o histórico fica com o último status conhecido (a corrida some do Redis normalmente).

### 4.8 Consistência forte onde importa
Dentro de uma corrida (uma chave Redis), as regras críticas são atômicas: não há overbooking
(`test_lua_impede_overbooking_com_requisicoes_concorrentes`: 10 pedidos concorrentes para 3 vagas →
exatamente 3 aceitos), o motorista não tem duas ofertas ativas (`SET NX`), e transições de status são
*compare-and-set*.

## 5. Particionamento e consultas

### Cassandra (query-first, sem `ALLOW FILTERING`)
| Consulta | Tabela | Partition key | Clustering | Custo |
|---|---|---|---|---|
| Histórico do motorista (recentes primeiro) | `corridas_por_motorista` | `motorista_id` | `data_corrida DESC, corrida_id` | 1 partição, leitura sequencial |
| Volume por hora num dia | `corridas_por_campus_dia` | `(campus, dia)` | `hora, corrida_id` | 1 partição + `GROUP BY hora` no servidor |
| Volume num período | idem | idem | idem | 1 partição por dia, em paralelo (`execute_async`) |
| Linha do tempo da corrida | `eventos_por_corrida` | `corrida_id` | `ocorrido_em, evento_id` | 1 partição |

**Buckets de tempo** (avaliação pedida):
- `corridas_por_motorista` **sem bucket**: ~4 corridas/dia/motorista ≈ 1.500 linhas/ano (< 1 MB/ano);
  a partição fica pequena por décadas. Um bucket só acrescentaria leituras multi-partição.
- `corridas_por_campus_dia` **com bucket diário**: o Marco 1 previa `solicitacoes_por_campus_hora`
  particionada por (campus, hora). Se "hora" for hora-do-dia, a partição "campus X às 7h" cresceria
  para sempre (partição quente e ilimitada). **Correção**: partição `(campus, dia)` com `hora` como
  clustering; ~750 corridas/dia/campus no volume estimado (1.500/dia), partição limitada.
- `eventos_por_corrida`: limitada naturalmente (~5–10 eventos por corrida).

Distribuição: o particionador Murmur3 faz hash da partition key e espalha motoristas, dias e corridas
pelo anel (*hash sharding*). Em produção: `NetworkTopologyStrategy` com RF=3 e `LOCAL_QUORUM`
(a aplicação já usa `LOCAL_QUORUM`, que no nó local equivale a 1 réplica).

### Redis
Chaves por entidade (`corrida:id:{id}`) → acesso O(1). Ranking em ZSET: atualização O(log N),
top-N O(log N + N). GEO é um ZSET com geohash: `GEOSEARCH` O(N + log M).
Num Redis Cluster, os scripts Lua tocam várias chaves e exigiriam *hash tags* (ex.: `{corrida:id}`)
para cair no mesmo slot; no ambiente local de nó único isso não se aplica.

### MongoDB
Índices: `email` (único), `motorista.veiculo.placa` (único parcial), `(campus, preferencias.bairro_origem)`,
`avaliacoes(corrida_id, autor_id)` (único), `avaliacoes(motorista_id, criada_em)`. Em produção a
shard key natural é `_id` (hashed) para perfis.

### Neo4j
Constraints de unicidade em `id` de `Estudante`, `Local`, `Trajeto`, `Corrida`, `Preferencia`
(também servem de índice para os `MATCH` iniciais) e índice em `Corrida.status`.

## 6. Decisões e correções em relação ao Marco 1

| Marco 1 | Implementação | Motivo |
|---|---|---|
| `solicitacoes_por_campus_hora` particionada por (campus, hora) | `corridas_por_campus_dia` com partição `(campus, dia)` e clustering `hora` | evitar partição ilimitada; permitir `GROUP BY hora` numa leitura |
| `PRIMARY KEY (motorista_id, data_corrida)` | `+ corrida_id` na clustering | duas corridas com o mesmo `data_corrida` se sobrescreveriam |
| `motorista_id int` | `text` (RA) | o RA é a identidade natural do estudante e é o `_id` no MongoDB |
| contadores para volume | linhas com valores absolutos | idempotência sob reentrega de eventos |
| chave GEO por região (`motoristas:geo:asa_norte`) | `motoristas:geo` e `caronas:geo` únicos | a busca parte de coordenadas, não de região; com 8 mil alunos o conjunto é pequeno (GEOSEARCH é sub-ms). Sharding por região fica como evolução em cluster |
| TTL fixo de 7200 s | tempo até a saída + 7200 s | uma carona ofertada para amanhã não pode expirar hoje |
| corrida com ID numérico sequencial (`7231`) | UUID | um contador no Redis (volátil) poderia reiniciar e colidir com IDs já gravados no Cassandra |

## 7. O que este ambiente **não** demonstra

> Vale também para a demonstração online (GitHub Codespaces): é a mesma pilha de nó único, com
> bancos só na rede privada do Compose e a API exposta por HTTPS (ver README, seção Deploy).

O `docker-compose.yml` sobe **um nó de cada banco**, RF=1 no Cassandra, sem réplicas Redis, sem
replica set Mongo e Neo4j Community (sem cluster). Isso demonstra **modelagem, integração e as
estratégias de consistência na aplicação**; não comprova alta disponibilidade, tolerância a falha
de nó nem replicação real. A configuração de produção proposta no Marco 1 (anel Cassandra com
RF=3, réplicas de leitura Redis) é descrita aqui, mas não foi executada.
