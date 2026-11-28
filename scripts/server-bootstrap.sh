#!/usr/bin/env bash
# Server bootstrap for testset-generator — run ON THE SERVER (or via ssh).
#
#   bash server-bootstrap.sh testsets-generator.adithyakpb.com
#
# Assumes: fresh Ubuntu/Debian VM with this script + deploy/ present.
# Does: docker install → hardened .env (generated secrets) → GHCR pull →
#       compose up (api/web/postgres/caddy with automatic TLS) → /health verify.
set -euo pipefail

SITE_HOST="${1:?usage: server-bootstrap.sh <hostname>}"
DIR=/opt/testset-generator
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"

# 0. docker (official convenience script; skip if present)
if ! command -v docker >/dev/null; then
  curl -fsSL https://get.docker.com | sh
fi
[ -e /var/run/docker.sock ] && usermod -aG docker "$SUDO_USER" 2>/dev/null || true

# 1. files
mkdir -p "$DIR/deploy"
cp "$SCRIPT_DIR/../deploy/compose.server.yml" "$DIR/deploy/"
cp "$SCRIPT_DIR/../deploy/Caddyfile" "$DIR/deploy/"
cd "$DIR/deploy"

# 2. hardened .env (generate once; never overwrite on re-runs)
if [ ! -f .env ]; then
  cat > .env <<EOF
SITE_HOST=$SITE_HOST
SECRET_KEY=$(openssl rand -hex 32)
POSTGRES_PASSWORD=$(openssl rand -hex 16)
# LLM (optional — pipeline is fully real even with the mock provider):
LLM_PROVIDER=mock
LLM_MODEL=
LLM_API_KEY=
EOF
  chmod 600 .env
  echo "[env] generated .env with fresh secrets"
else
  echo "[env] keeping existing .env"
fi
grep -q "^SITE_HOST=" .env || echo "SITE_HOST=$SITE_HOST" >> .env

# 3. GHCR auth (packages are private by default — either make them public in the
#    GitHub UI, or paste a token with read:packages below)
if ! docker pull ghcr.io/adithyakpb/testset-generator/api:latest 2>/dev/null; then
  echo "GHCR login needed (packages private):"
  read -rsp "paste a GitHub token with read:packages (empty = skip): " TOK; echo
  [ -n "$TOK" ] && echo "$TOK" | docker login ghcr.io -u adithyakpb --password-stdin
fi

# 4. up
docker compose -f compose.server.yml --env-file .env pull --quiet
docker compose -f compose.server.yml --env-file .env up -d
echo "[up] stack running — waiting for health (first boot runs the DB migration)"
for i in $(seq 1 60); do
  if curl -fsS http://localhost:8000/health 2>/dev/null | grep -q '"db": "up"'; then break; fi
  # api has no host port in this compose; probe via caddy origin over http
  if curl -fsS "http://localhost/health" 2>/dev/null | grep -q '"db": "up"'; then break; fi
  sleep 2
done
curl -fsS "http://localhost/health" || { echo "health failed — check: docker compose logs api"; exit 1; }

echo
echo "DONE. Now point DNS at this server:"
echo "  Cloudflare: $SITE_HOST  A record -> $(curl -fsS ifconfig.me 2>/dev/null || echo SERVER_IP)  (proxy on = TLS at edge + Caddy origin cert)"
echo "  Then verify: https://$SITE_HOST/health"
