#!/usr/bin/env bash
# Cria o .env de produção a partir do .env.example com SENHAS ALEATÓRIAS geradas na própria máquina.
# Nunca sobrescreve um .env existente (as senhas dos volumes já criados precisam ser mantidas).
#   uso: bash deploy/gerar-env.sh [DOMINIO]
set -euo pipefail
cd "$(dirname "$0")/.."

if [ -f .env ]; then
  echo "[gerar-env] .env já existe — mantido."
  exit 0
fi

rand() { openssl rand -hex 24; }
cp .env.example .env
for var in REDIS_PASSWORD MONGO_ROOT_PASSWORD MONGO_APP_PASSWORD NEO4J_PASSWORD; do
  sed -i "s|^${var}=.*|${var}=$(rand)|" .env
done
{
  echo ""
  echo "# ---------- Demonstração pública ----------"
  echo "ADMIN_TOKEN=$(rand)"
  echo "RATE_LIMIT_POR_MINUTO=180"
  if [ -n "${1:-}" ]; then echo "DOMAIN=$1"; fi
} >> .env
chmod 600 .env
echo "[gerar-env] .env criado com senhas aleatórias (permissão 600)."
