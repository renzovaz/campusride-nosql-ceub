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

# O Codespaces volta as portas para "private" a cada reinício. Reabre a 8000 como pública usando o
# token interno do próprio codespace (nenhuma credencial do repositório é usada ou gravada).
if [ -n "${CODESPACE_NAME:-}" ] && command -v gh >/dev/null; then
  set -a; . /workspaces/.codespaces/shared/.env 2>/dev/null || true; set +a
  GH_TOKEN="${GITHUB_TOKEN:-}" gh codespace ports visibility 8000:public -c "$CODESPACE_NAME" >/dev/null \
    && echo "[codespaces] porta 8000 pública: https://${CODESPACE_NAME}-8000.${GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN:-app.github.dev}" \
    || echo "[codespaces] AVISO: não foi possível tornar a porta 8000 pública (faça pela aba Ports)."
fi
echo "[codespaces] CampusRide no ar na porta 8000."
