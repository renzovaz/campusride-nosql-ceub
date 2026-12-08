#!/usr/bin/env bash
# Deploy completo numa VM Ubuntu 22.04/24.04 (x86_64 ou ARM64) com IP público.
# Recomendado: >= 4 GB RAM (a pilha usa ~2,5 GB). Ex.: Oracle Cloud Always Free (Ampere A1, 4 OCPU / 24 GB),
# Azure for Students (B2s), AWS/GCP com créditos.
#
#   curl -fsSL https://raw.githubusercontent.com/<owner>/campusride-nosql-ceub/main/deploy/vm-setup.sh | sudo bash
#   (ou: git clone ... && sudo bash campusride-nosql-ceub/deploy/vm-setup.sh)
#
# Variáveis opcionais: DOMAIN (padrão: <ip>.sslip.io), REPO_URL, APP_DIR.
# Antes: libere TCP 80 e 443 no firewall do provedor (ex.: Security List da Oracle / NSG da Azure).
set -euo pipefail

REPO_URL="${REPO_URL:-https://github.com/renzovaz/campusride-nosql-ceub.git}"
APP_DIR="${APP_DIR:-/opt/campusride}"

[ "$(id -u)" -eq 0 ] || { echo "rode com sudo"; exit 1; }

echo "== 1/6 pacotes e Docker"
apt-get update -y && apt-get install -y ca-certificates curl git openssl
command -v docker >/dev/null || curl -fsSL https://get.docker.com | sh
systemctl enable --now docker

echo "== 2/6 swap (folga de memória para Cassandra/Neo4j em VMs pequenas)"
if [ "$(free -m | awk '/Mem:/{print $2}')" -lt 6000 ] && ! swapon --show | grep -q .; then
  fallocate -l 4G /swapfile && chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile
  grep -q /swapfile /etc/fstab || echo "/swapfile none swap sw 0 0" >> /etc/fstab
fi

echo "== 3/6 firewall local (imagens Ubuntu da Oracle bloqueiam 80/443 via iptables)"
if command -v iptables >/dev/null && iptables -L INPUT -n | grep -q "REJECT"; then
  iptables -I INPUT 5 -p tcp --dport 80 -j ACCEPT || true
  iptables -I INPUT 5 -p tcp --dport 443 -j ACCEPT || true
  command -v netfilter-persistent >/dev/null && netfilter-persistent save || true
fi

echo "== 4/6 código"
if [ -d "$APP_DIR/.git" ]; then git -C "$APP_DIR" pull --ff-only; else git clone "$REPO_URL" "$APP_DIR"; fi
cd "$APP_DIR"

echo "== 5/6 .env com senhas aleatórias"
IP="$(curl -fsS https://api.ipify.org || hostname -I | awk '{print $1}')"
DOMAIN="${DOMAIN:-$(echo "$IP" | tr . -).sslip.io}"
bash deploy/gerar-env.sh "$DOMAIN"
grep -q '^DOMAIN=' .env || echo "DOMAIN=$DOMAIN" >> .env

echo "== 6/6 subir a pilha (4 bancos + API + demo-refresher + Caddy/HTTPS)"
docker compose -f docker-compose.yml -f deploy/compose.prod.yml -f deploy/compose.https.yml \
  --profile publico up -d --build --wait --wait-timeout 900

DOMAIN_FINAL="$(grep '^DOMAIN=' .env | cut -d= -f2)"
echo
echo "CampusRide no ar:"
echo "  Swagger:     https://$DOMAIN_FINAL/docs"
echo "  Tempo real:  https://$DOMAIN_FINAL/demo"
echo "  Health:      https://$DOMAIN_FINAL/health"
echo "Volumes Docker persistem entre reinicializações; 'restart: unless-stopped' religa tudo após reboot."
