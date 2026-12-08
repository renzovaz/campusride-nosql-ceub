# CampusRide — Marco 2 (implementação prática)

[![CI](https://github.com/renzovaz/campusride-nosql-ceub/actions/workflows/ci.yml/badge.svg)](https://github.com/renzovaz/campusride-nosql-ceub/actions/workflows/ci.yml)

| | |
|---|---|
| **Demonstração online (tempo real)** | <https://campusride-demo-wrxx694gx44v2p44-8000.app.github.dev/demo> |
| **Swagger / OpenAPI** | <https://campusride-demo-wrxx694gx44v2p44-8000.app.github.dev/docs> |
| **Saúde dos 4 bancos** | <https://campusride-demo-wrxx694gx44v2p44-8000.app.github.dev/health> |
| **Repositório** | <https://github.com/renzovaz/campusride-nosql-ceub> |
| **Documento de entrega** | [docs/entrega-marco2.md](docs/entrega-marco2.md) |

> Versão demonstrativa com **dados fictícios**, hospedada num GitHub Codespace (HTTPS). Na primeira
> visita o GitHub exibe um aviso de "development port": clique em **Continue**. O ambiente desliga
> após 4 h sem uso; veja [Deploy](#deploy-e-demonstração-pública) para religar ou hospedar numa VM.

Aplicativo de **carona solidária universitária** que conecta estudantes que precisam de
transporte a estudantes que oferecem caronas, reduzindo custo de deslocamento e o fluxo de
veículos no entorno dos campi do CEUB.

Esta é a implementação funcional da arquitetura apresentada no **Marco 1** (Redis + Cassandra)
evoluída no **Marco 2** com as duas famílias NoSQL restantes (MongoDB + Neo4j). Os quatro bancos
têm papel real e integrado no fluxo de negócio:

| Operação | Banco | Estrutura principal |
|---|---|---|
| Perfil de estudante, preferências, veículo, avaliações | **MongoDB** (documentos) | coleção `estudantes` com subdocumentos + `avaliacoes` |
| Estado atual da corrida (com TTL) | **Redis** (chave-valor) | Hash `corrida:id:{id}` + scripts Lua atômicos |
| Busca por proximidade | **Redis** | GEO `caronas:geo`, `motoristas:geo` → `GEOSEARCH` |
| Ranking de motoristas por rota | **Redis** | Sorted Set `ranking:rota:{rota}` |
| Tempo real | **Redis** | Pub/Sub → WebSocket (`/ws/corridas/{id}`, página `/demo`) |
| Histórico de corridas e analytics | **Cassandra** (wide-column) | `corridas_por_motorista`, `corridas_por_campus_dia`, `eventos_por_corrida` |
| Relacionamentos e recomendação | **Neo4j** (grafo) | `(:Estudante)-[:CARONA_COM]-(:Estudante)`, `(:Trajeto)`, `(:Local)-[:VIZINHO_DE]-(:Local)` |

Documentação técnica:
- [docs/architecture.md](docs/architecture.md) — arquitetura, fluxo de dados, consistência, particionamento
- [docs/data-model.md](docs/data-model.md) — modelagem de cada banco com exemplos reais
- [docs/demo-guide.md](docs/demo-guide.md) — roteiro da apresentação (passo a passo com comandos)
- [IMPLEMENTATION_STATUS.md](IMPLEMENTATION_STATUS.md) — o que foi feito, validação e pendências

## Tecnologias

Python 3.12 · FastAPI (Swagger/OpenAPI) · Redis 7.4 · Apache Cassandra 4.1 · MongoDB 7.0 ·
Neo4j 5.26 Community · Docker Compose · Pytest. Drivers: `redis-py`, `cassandra-driver` (DataStax),
`pymongo`, `neo4j` (oficial). Versões fixadas em `requirements.txt`.

## Pré-requisitos

- Docker com Docker Compose v2 (testado com Docker 29 / Compose 5).
- ~3 GB de RAM livres para os quatro bancos (Cassandra configurado com heap de 768 MB).
- Opcional, para rodar testes/scripts fora do container: Python 3.12.

## Instalação e inicialização

```bash
cp .env.example .env          # credenciais APENAS de desenvolvimento; ajuste se quiser
docker compose up -d --build --wait
```

O que acontece (ver `docker-compose.yml`):
1. `redis`, `cassandra`, `mongo` e `neo4j` sobem com **volumes persistentes** e **healthchecks**.
   O Mongo cria o usuário de aplicação (`infra/mongo/init-mongo.js`).
2. O serviço `init` roda `python -m app.bootstrap` (idempotente): keyspace e tabelas do Cassandra
   (`infra/cassandra/schema.cql`), validador `$jsonSchema` e índices do MongoDB, constraints/índices
   do Neo4j (`infra/neo4j/constraints.cypher`) + catálogo de locais, e o consumer group do Redis Stream.
3. A `api` só sobe depois que o `init` termina com sucesso.

A primeira subida leva ~2 minutos (o Cassandra é o mais lento). Verifique:

```bash
docker compose ps -a                       # init deve estar "Exited (0)", demais "healthy"
curl -s localhost:8000/health              # {"status":"ok", "bancos": {redis, cassandra, mongodb, neo4j}}
```

## Configuração

Todas as configurações vêm de variáveis de ambiente (`.env`, lido pelo Compose e pela aplicação).
Principais: senhas de Redis/Mongo/Neo4j, portas expostas no host, `CASSANDRA_KEYSPACE`, `TIMEZONE`
(fuso usado no bucket diário/horário do analytics). TTLs e parâmetros do projetor têm padrão em
`app/config.py` e podem ser sobrescritos por variáveis com o mesmo nome (ex.: `TTL_CORRIDA_AGUARDANDO=7200`) —
no `.env` quando a aplicação roda no host, ou no bloco `x-app-env` do `docker-compose.yml` para o container
(o `.env` não é copiado para a imagem).
Nenhuma senha está no código; o `.env` está no `.gitignore`.

## Dados de demonstração (seed)

```bash
docker compose exec api python -m scripts.seed            # idempotente
docker compose exec api python -m scripts.seed --reset    # limpa os dados do CampusRide antes
docker compose exec api python -m scripts.seed --posicoes # renova posições GEO (expiram em 5 min)
```

Gera (dados fictícios): 39 estudantes (13 motoristas com veículo, 26 passageiros) nos 2 campi,
~235 corridas históricas dos últimos 30 dias (concluídas, canceladas e expiradas), ~360 avaliações,
rankings por rota, 9 caronas "ao vivo" no Redis (aguardando, lotada, em andamento, concluída),
10 motoristas com posição GEO e o grafo de relacionamentos (~240 corridas, ~290 afinidades `CARONA_COM`).
Rodar duas vezes **não duplica** nada (verificado comparando contagens nos 4 bancos).

## Testes

```bash
# dentro do container (não precisa de Python no host)
docker compose exec api pytest -v

# ou no host
python3.12 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/pytest -v
```

- `tests/unit` — regras de negócio puras e política de retry/DLQ do projetor (dublês só aqui).
- `tests/integration` — contra os **bancos reais**, em espaço isolado dos dados da demo
  (Redis db 15, keyspace `campusride_test`, banco Mongo `campusride_test`, IDs próprios no Neo4j,
  removidos ao final). Se algum banco estiver fora do ar, esses testes são **pulados**, nunca simulados.

Resultado atual: **54 passed** (22 unitários + 32 de integração), no host, no container e no CI. Detalhes em
[IMPLEMENTATION_STATUS.md](IMPLEMENTATION_STATUS.md#validação-executada).

## Swagger e demonstração

- Swagger/OpenAPI: <http://localhost:8000/docs> (endpoints agrupados por banco: 0–8)
- Tempo real no navegador: <http://localhost:8000/demo> (WebSocket ligado ao Redis Pub/Sub)
- Neo4j Browser: <http://localhost:7474> (usuário `neo4j`, senha do `.env`)
- Roteiro automático: `docker compose exec api python -m scripts.demo` (`--pausar` para apresentar)

## Deploy e demonstração pública

A versão online usa o **mesmo `docker-compose.yml`** com um override de produção
(`deploy/compose.prod.yml`):

- bancos **sem portas publicadas**: acessíveis apenas pela rede privada do Compose;
- API publicada só em `127.0.0.1`, exposta por um proxy HTTPS (Codespaces ou Caddy);
- `restart: unless-stopped`, volumes persistentes e `uvicorn --proxy-headers`;
- senhas e `ADMIN_TOKEN` aleatórios gerados na própria máquina (`deploy/gerar-env.sh`); nada fica no Git;
- proteções da demo pública: **limite de 180 requisições/min por IP** (Redis), **rotas administrativas
  com `X-Admin-Token`**, **perfis da massa de demonstração (RA `2250…`) protegidos** contra edição e exclusão;
- serviço `demo-refresher`: simula o *heartbeat* dos motoristas fictícios a cada 4 min (o TTL real
  de 5 min é mantido), recria o lote de caronas "ao vivo" a cada 4 h e roda o seed idempotente a cada 6 h.

| Alvo | Como |
|---|---|
| **GitHub Codespaces** (em uso) | `.devcontainer/` sobe a pilha e torna a porta 8000 pública a cada início (`deploy/codespaces-start.sh`). Para religar: <https://github.com/codespaces> → *Start* no codespace `campusride-demo`. |
| **VM Linux com IP público** (hospedagem contínua) | `sudo bash deploy/vm-setup.sh`: instala Docker, gera `.env`, sobe tudo com Caddy e certificado Let's Encrypt (domínio `<ip>.sslip.io` se não houver domínio próprio). Requer ≥ 4 GB de RAM. |

Comando equivalente, em qualquer máquina com Docker:
```bash
bash deploy/gerar-env.sh
docker compose -f docker-compose.yml -f deploy/compose.prod.yml --profile publico up -d --build --wait
```

## Integração contínua

`.github/workflows/ci.yml` roda a cada push/PR na `main`: sobe os quatro bancos com Docker Compose,
inicializa os schemas, executa os testes unitários e de integração com `CAMPUSRIDE_REQUIRE_DBS=1`
(banco indisponível **falha**, nunca é pulado), confere que **nenhum teste foi pulado** e, por fim,
sobe a API em container, roda o seed e o roteiro de demonstração completo.

## Estrutura

```
app/
  main.py              FastAPI (lifespan inicia o projetor de eventos)
  config.py            configuração via ambiente
  domain.py            regras de negócio puras (status, rotas, vagas, locais)
  db.py                conexões com os 4 bancos + health
  bootstrap.py         criação idempotente de schemas
  repositories/        redis_repo (Lua, GEO, ZSET, Stream) · cassandra_repo · mongo_repo · graph_repo
  services/            students · rides (orquestração) · projector (Stream -> Cassandra/Neo4j)
  api/                 rotas HTTP/WebSocket
  static/realtime.html página de tempo real
infra/                 schema.cql · constraints.cypher · init-mongo.js
scripts/               seed.py · demo.py
tests/                 unit/ · integration/
docs/                  architecture.md · data-model.md · demo-guide.md · entrega-marco2.md
deploy/                compose.prod.yml · compose.https.yml · Caddyfile · gerar-env.sh · codespaces-start.sh · vm-setup.sh
.devcontainer/         ambiente do GitHub Codespaces (demonstração online)
.github/workflows/     ci.yml
```

## Limitações conhecidas

Ambiente de **nó único** por banco: demonstra a modelagem e a integração, **não** alta
disponibilidade/replicação real (ver docs/architecture.md §7). Demais pendências em
[IMPLEMENTATION_STATUS.md](IMPLEMENTATION_STATUS.md).
