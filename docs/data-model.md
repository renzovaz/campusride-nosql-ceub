# Modelagem de dados — CampusRide

Os exemplos abaixo foram **extraídos dos bancos** após `seed` + `scripts.demo` em 08/12/2026
(IDs de caronas "ao vivo" e o histórico de 30 dias mudam conforme a data em que o seed roda).

---

## 1. Redis — chave-valor (estado volátil, geo, ranking, eventos)

| Chave | Tipo | Conteúdo | TTL |
|---|---|---|---|
| `corrida:id:{uuid}` | Hash | estado atual da corrida | saída + 2 h (aguardando) · 4 h (em andamento) · 1 h (final) |
| `corrida:id:{uuid}:passageiros` | Set | RAs dos passageiros confirmados | igual ao Hash |
| `corridas:disponiveis` | Sorted Set | id → horário de saída (epoch) das corridas com vaga | — (limpeza preguiçosa) |
| `caronas:geo` | GEO | id → ponto de embarque | — |
| `motoristas:geo` | GEO | RA → última posição do motorista | — |
| `motorista:{ra}:online` | String | heartbeat da posição | 300 s |
| `motorista:{ra}:corrida_ativa` | String | id da corrida ativa (impede 2 ofertas) | igual à corrida |
| `ranking:rota:{rota}` | Sorted Set | `motorista:{ra}` → média das notas na rota | — |
| `ranking:rota:{rota}:stats` | Hash | `motorista:{ra}:soma`, `:n` (base da média) | — |
| `ranking:rota:{rota}:corridas` | Sorted Set | `motorista:{ra}` → nº de corridas concluídas na rota | — |
| `stream:corridas:eventos` | Stream | log de eventos (outbox) — consumer group `projetor` | — |
| `stream:corridas:eventos:dlq` | Stream | eventos que falharam de forma permanente | — |
| `canal:corridas`, `canal:corrida:{uuid}` | Pub/Sub | eventos em tempo real → WebSocket | — |

`rota` = `"{origem}-{destino}"`, ex.: `asa_norte-ceub_asa_norte` (equivalente ao `asa_norte_ceub` do Marco 1).

**Hash de uma corrida** (`HGETALL corrida:id:987ac02a-…`):
```
id                 987ac02a-0a00-58d4-8011-15f12995158a
motorista_id       22500118
motorista_nome     Carlos Henrique Lima
veiculo            Fiat Argo (JKA-1B18)
origem             asa_norte
destino            ceub_asa_norte
rota               asa_norte-ceub_asa_norte
campus             ceub_asa_norte
horario_saida      2026-12-08T15:59:27.863879+00:00
horario_saida_ts   1796745567.863879
vagas_total        3
vagas_disponiveis  2
status             aguardando
lat / lon          -15.7608 / -47.883
criada_em, atualizada_em (+ iniciada_em / concluida_em / cancelada_em)
TTL                8603 s
```

**Ranking** (`ZREVRANGE ranking:rota:asa_norte-ceub_asa_norte 0 -1 WITHSCORES`, após o seed):
```
motorista:22500204  5
motorista:22500131  5
motorista:22500118  4.7
motorista:22500097  4.5
```
A média é atualizada atomicamente por um script Lua (`HINCRBYFLOAT soma`, `HINCRBY n`, `ZADD soma/n`).

**Evento no Stream** (campo `evento`, JSON gerado dentro do Lua com o snapshot da corrida):
```json
{"evento_id":"…","tipo":"status_alterado","corrida_id":"…","ts_us":1796744137809000,
 "ocorrido_em":"2026-12-08T15:35:37.809+00:00","ator_id":"22500118",
 "status_anterior":"aguardando","status_novo":"em_andamento",
 "corrida":{…campos do Hash…},"passageiros":["22500301","22500309"]}
```
Tipos: `corrida_criada`, `vaga_solicitada`, `status_alterado`, `corrida_expirada`, `perfil_atualizado`, `perfil_removido`.

---

## 2. Apache Cassandra — wide-column (histórico e analytics)

Keyspace `campusride` (`NetworkTopologyStrategy {'dc1': 1}` local). Schema em `infra/cassandra/schema.cql`.

### `corridas_por_motorista` — "histórico de corridas de um motorista"
```sql
PRIMARY KEY ((motorista_id), data_corrida, corrida_id)
WITH CLUSTERING ORDER BY (data_corrida DESC, corrida_id ASC)
-- colunas: status, origem, destino, rota, campus, vagas_total, passageiros set<text>,
--          iniciada_em, concluida_em, atualizado_em
SELECT * FROM corridas_por_motorista WHERE motorista_id = '22500118' LIMIT 3;
```
```
 motorista_id | data_corrida                    | corrida_id   | rota                     | status     | passageiros
     22500118 | 2026-12-08 16:08:34.710000+0000 | 987ac02a-…   | asa_norte-ceub_asa_norte | aguardando | {'22500302'}
     22500118 | 2026-12-05 10:00:00.000000+0000 | 13994c65-…   |   asa_sul-ceub_asa_norte |  concluida | {'22500315'}
     22500118 | 2026-12-03 15:10:00.000000+0000 | df3c282c-…   |   ceub_asa_norte-asa_sul |  concluida | {'22500302'}
```

### `corridas_por_campus_dia` — "volume por campus e horário"
```sql
PRIMARY KEY ((campus, dia), hora, corrida_id)
-- colunas: motorista_id, rota, status, vagas_total, solicitacoes (nº de passageiros — valor absoluto)
SELECT hora, COUNT(*) AS corridas, SUM(solicitacoes) AS solicitacoes
  FROM corridas_por_campus_dia WHERE campus = 'ceub_asa_norte' AND dia = '2026-12-07' GROUP BY hora;
```
```
 hora | corridas | solicitacoes
    7 |        1 |            3
   11 |        2 |            4
   12 |        1 |            2
   18 |        1 |            3
```
`dia`/`hora` são calculados no fuso `America/Sao_Paulo` a partir do horário de saída.

### `eventos_por_corrida` — "linha do tempo de uma corrida" (+ snapshot)
```sql
PRIMARY KEY ((corrida_id), ocorrido_em, evento_id)
-- colunas: tipo, status_anterior, status_novo, ator_id, detalhes map<text,text>
-- STATIC: motorista_id, origem, destino, rota, campus, horario_saida, vagas_total, status_atual
```
As colunas `static` guardam um snapshot por partição: quando o Hash do Redis expira,
`GET /caronas/{id}` responde a partir daqui (`"fonte": "cassandra"`).

Escritas: `UPDATE … USING TIMESTAMP <ts do evento>` (ordem por tempo de ocorrência), batch de
partição única para evento + snapshot e batch `LOGGED` para as tabelas de consulta.
Expiração: `UPDATE … SET status_atual='expirada' IF status_atual IN ('aguardando','em_andamento')` (LWT).

---

## 3. MongoDB — documentos (perfis)

### Coleção `estudantes` (`_id` = RA) — documento real do seed (`GET /estudantes/22500118`):
```json
{
  "_id": "22500118",
  "nome": "Carlos Henrique Lima",
  "email": "carlos.lima.118@sempreceub.example",
  "curso": "Arquitetura",
  "campus": "ceub_asa_norte",
  "preferencias": {
    "bairro_origem": "asa_norte",
    "horarios": ["07:40", "18:30"],
    "dias_semana": ["seg", "ter", "qua", "qui", "sex"],
    "estilo": ["conversa", "musica"]
  },
  "motorista": {
    "cnh_validada": true,
    "veiculo": {"placa": "JKA-1B18", "modelo": "Fiat Argo", "cor": "prata", "ano": 2021, "lugares": 3}
  },
  "avaliacao": {
    "media": 4.77, "total": 31, "soma": 148,
    "ultimas": [
      {"corrida_id": "62a2d10f-…", "autor_id": "22500302", "nota": 5, "comentario": "Carro limpo, recomendo.", "em": "…"}
    ]
  },
  "historico_preferencias": [],
  "criado_em": "…", "atualizado_em": "…"
}
```
- **Subdocumentos opcionais**: passageiros não têm `motorista`; o campo aparece só quando o
  estudante cadastra veículo (`PATCH … {"motorista": null}` remove).
- **Resumo embutido** (`avaliacao`): leitura do perfil já traz média e últimas 5 notas, sem join.
  Atualizado com *update em pipeline de agregação* (`$add`, `$concatArrays`, `$slice: -5`, `$round`),
  atômico no documento.
- **Histórico resumido de preferências**: ao mudar `preferencias`, a versão anterior é empurrada
  para `historico_preferencias` (`$push` com `$slice: -10`).
- **Validador `$jsonSchema`** (`validationLevel: moderate`): exige `nome`, `email` com formato,
  `campus` ∈ campi, `veiculo.lugares` inteiro 1–6. **Sem** `additionalProperties: false`: novos campos
  (ex.: `acessibilidade`) são aceitos — schema evolutivo (testado em `test_schema_flexivel_aceita_campos_novos`).

### Coleção `avaliacoes` (`_id` = `"{corrida}:{autor}"`)
```json
{"_id": "…:22500301", "corrida_id": "…", "autor_id": "22500301", "motorista_id": "22500118",
 "rota": "asa_norte-ceub_asa_norte", "nota": 5, "comentario": "Pontual!", "criada_em": "…"}
```
Referenciada (não embutida) porque cresce sem limite; é a fonte para reconstruir o ranking
(`$group` por rota e motorista). O índice único garante uma avaliação por passageiro por corrida.

---

## 4. Neo4j — grafo (relacionamentos e recomendação)

```
(:Estudante {id, nome, motorista})-[:ESTUDA_EM]->(:Local:Campus {id, nome, lat, lon})
(:Estudante)-[:PREFERE]->(:Preferencia {id: 'musica'|'conversa'|…})
(:Estudante)-[:FAZ_TRAJETO {declarado, corridas[], vezes}]->(:Trajeto {id, origem, destino})
(:Estudante)-[:OFERECE]->(:Corrida {id, status, horario_saida_ms, vagas_disponiveis, rota, ts_us})
(:Estudante)-[:PARTICIPA_DE]->(:Corrida)
(:Estudante)-[:CARONA_COM {corridas[], vezes}]-(:Estudante)
(:Corrida)-[:PERCORRE]->(:Trajeto)-[:PARTE_DE]->(:Local)  ;  (:Trajeto)-[:CHEGA_EM]->(:Local)
(:Local)-[:VIZINHO_DE]-(:Local)
```
- `FAZ_TRAJETO` vem de duas fontes: **declarado** no perfil (bairro ↔ campus) e **aprendido** ao
  concluir corridas.
- `CARONA_COM` é a afinidade entre estudantes que concluíram corridas juntos.
- "Trajeto semelhante" = mesma origem/destino **ou** origem/destino vizinhos (`VIZINHO_DE`).

Contagem após o seed (`GET /admin/neo4j/estatisticas`):
```
nós:            Estudante 39 · Corrida 244 · Trajeto 29 · Local 15 (Campus 2) · Preferencia 6
relacionamentos: PARTICIPA_DE 485 · FAZ_TRAJETO 314 · CARONA_COM 293 · OFERECE 244 · PERCORRE 244 ·
                 PREFERE 56 · ESTUDA_EM 39 · PARTE_DE 29 · CHEGA_EM 29 · VIZINHO_DE 18
```

### Recomendação de caronas (`CYPHER_RECOMENDAR_CARONAS` em `app/repositories/graph_repo.py`)
Corridas `aguardando` com vaga, cujo trajeto parte de (origem **ou vizinho**) e chega em (destino
**ou vizinho**), pontuadas por:

| Sinal no grafo | Peso |
|---|---|
| trajeto exato (senão, semelhante) | 3,0 (1,5) |
| é um trajeto habitual do estudante (`FAZ_TRAJETO`) | +1,0 |
| motorista do mesmo campus (`ESTUDA_EM`) | +1,0 |
| já pegaram carona juntos (`CARONA_COM.vezes`, até 3) | +2,0 cada |
| preferências em comum (`PREFERE`) | +0,5 cada |
| amigos em comum (caminho de 2 saltos via `CARONA_COM`) | +0,5 cada (até 3) |
| experiência do motorista na rota (corridas concluídas, até 5) | +0,2 cada |

Exemplo real (`scripts/demo.py`, Beatriz `22500301`, noroeste → CEUB Asa Norte):
```
score 13.0  Carlos Henrique Lima  asa_norte-ceub_asa_norte  exato=False caronas_juntos=5 prefs_comuns=['musica','conversa']
score 12.0  Fernanda Rocha        noroeste-ceub_asa_norte   exato=True  caronas_juntos=2 prefs_comuns=['musica']
```
Carlos vence com trajeto apenas *semelhante* (Asa Norte é vizinha do Noroeste) porque a Beatriz já
fez 5 corridas com ele e as preferências coincidem: a afinidade no grafo pesa mais que a rota exata.
A API depois confere cada candidata no Redis (vagas/status atuais) antes de responder.

### Afinidades (`CYPHER_AFINIDADES`)
Estudantes que fazem o mesmo trajeto ou um semelhante, ordenados por trajeto idêntico, nº de
caronas juntos e preferências em comum (`GET /recomendacoes/estudantes/{ra}/afinidades`).
