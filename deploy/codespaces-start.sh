#!/usr/bin/env bash
# Executado pelo GitHub Codespaces a cada início do ambiente (postStartCommand).
# Sobe a pilha de produção (4 bancos + API + demo-refresher). O Codespaces publica a porta 8000
# por HTTPS em https://<codespace>-8000.app.github.dev quando ela é marcada como "public".
set -euo pipefail
cd "$(dirname "$0")/.."

echo "[codespaces] aguardando o Docker (docker-in-docker)..."
for _ in $(seq 1 60); do docker info >/dev/null 2>&1 && break; sleep 2; done

bash deploy/gerar-env.sh

docker compose -f docker-compose.yml -f deploy/compose.prod.yml --profile publico \
  up -d --build --wait --wait-timeout 600
docker compose -f docker-compose.yml -f deploy/compose.prod.yml --profile publico ps -a
echo "[codespaces] CampusRide no ar na porta 8000."
