#!/usr/bin/env bash
# Go-live for testset-generator via Cloudflare Tunnel (zero-server path).
#
# Prerequisite (one time, browser):
#   ~/.local/bin/cloudflared tunnel login
#
# Usage:
#   bash scripts/go-live-cloudflared.sh [hostname]
#     default hostname: testsets-generator.adithyakpb.com
#
# What it does (idempotent):
#   1. creates/reuses the named tunnel
#   2. writes ~/.cloudflared/config.yml  (hostname -> http://localhost:8096)
#   3. routes DNS (route dns -f replaces an existing CNAME — e.g. the one
#      currently pointing the domain at the Cloudflare Pages demo build)
#   4. hardens .env on first run (real SECRET_KEY / POSTGRES_PASSWORD) and
#      makes sure docker itself is enabled at boot (best-effort)
#   5. `docker compose up -d`, installs the tunnel as a systemd service
#      (survives reboot; nohup fallback when sudo/systemd is unavailable),
#      verifies /health over HTTPS
#
# Exposure posture: the compose stack binds published ports to 127.0.0.1
# only (BIND_IP in .env) — this tunnel is the ONLY public path in.
set -euo pipefail

HOST_TARGET="${1:-testsets-generator.adithyakpb.com}"
TUNNEL_NAME="testset-generator"
CD="${CLOUDFLARED:-$HOME/.local/bin/cloudflared}"
REPO_DIR="$(cd "$(dirname "$0")/.." && pwd)"

[ -x "$CD" ] || { echo "cloudflared not found at $CD"; exit 1; }
[ -f "$HOME/.cloudflared/cert.pem" ] || {
  echo "Not logged in. Run once, then re-run this script:"
  echo "  $CD tunnel login"
  exit 1
}

cd "$REPO_DIR"

# Is systemd actually managing this boot? (0 on WSL-without-systemd,
# containers, etc. — everything systemd below degrades gracefully).
SYSTEMD_OK=0
if command -v systemctl >/dev/null 2>&1; then
  case "$(systemctl is-system-running 2>/dev/null || true)" in
    running|degraded|starting) SYSTEMD_OK=1 ;;
  esac
fi

# tunnel_running: matches BOTH a nohup'd process ("cloudflared tunnel run
# <name>") and the systemd-managed one ("cloudflared [--config ...] tunnel
# run" — no name on its cmdline; it reads /etc/cloudflared/config.yml), or
# any bare long-running cloudflared. One-shot subcommands (tunnel list/
# route/create) never match.
tunnel_running() {
  pgrep -f "cloudflared.*tunnel run" >/dev/null 2>&1 \
    || pgrep -x cloudflared >/dev/null 2>&1
}

# 0. docker must come back after a reboot (best-effort; skipped entirely on
#    hosts without a working systemd)
if [ "$SYSTEMD_OK" = 1 ]; then
  if ! systemctl is-enabled docker >/dev/null 2>&1; then
    if command -v sudo >/dev/null 2>&1; then
      if sudo systemctl enable --now docker 2>/dev/null; then
        echo "[0/5] docker service enabled at boot"
      else
        echo "[0/5] could not enable docker via systemd (continuing anyway)"
      fi
    else
      echo "[0/5] docker is not enabled at boot and sudo is unavailable —"
      echo "      run 'sudo systemctl enable --now docker' yourself."
    fi
  fi
fi

# 1. tunnel (create or reuse)
TUNNEL_ID="$("$CD" tunnel list --name "$TUNNEL_NAME" --output json 2>/dev/null \
  | python3 -c "import sys,json;d=json.load(sys.stdin);print(d[0]['id'] if d else '')")"
if [ -z "${TUNNEL_ID:-}" ]; then
  TUNNEL_ID="$("$CD" tunnel create --output json "$TUNNEL_NAME" \
    | python3 -c "import sys,json;print(json.load(sys.stdin)['id'])")"
fi
echo "[1/5] tunnel $TUNNEL_NAME = $TUNNEL_ID"

# 2. config
mkdir -p "$HOME/.cloudflared"
cat > "$HOME/.cloudflared/config.yml" <<EOF
tunnel: $TUNNEL_ID
credentials-file: $HOME/.cloudflared/$TUNNEL_ID.json
ingress:
  - hostname: $HOST_TARGET
    service: http://localhost:8096
  - service: http_status:404
EOF
echo "[2/5] config written ($HOST_TARGET -> localhost:8096)"

# 3. DNS route (-f replaces the existing CNAME, e.g. the Pages demo binding)
"$CD" tunnel route dns -f "$TUNNEL_NAME" "$HOST_TARGET"
echo "[3/5] DNS routed. (Optional cleanup: remove the now-unused custom domain"
echo "      in Cloudflare dashboard -> Workers & Pages -> testsets-generator.)"

# 4. harden env on first run (rotation invalidates only the throwaway smoke data)
if [ ! -f .env ]; then cp .env.example .env; fi
if grep -qE "^SECRET_KEY=(change-me.*)?$" .env; then
  sed -i "s/^SECRET_KEY=.*/SECRET_KEY=$(openssl rand -hex 32)/" .env
  echo "      generated real SECRET_KEY"
fi
if grep -qE "^POSTGRES_PASSWORD=postgres$" .env; then
  sed -i "s/^POSTGRES_PASSWORD=.*/POSTGRES_PASSWORD=$(openssl rand -hex 16)/" .env
  echo "      generated real POSTGRES_PASSWORD"
fi
docker compose up -d 2>&1 | tail -2
echo "[4/5] compose stack up (hardened env)"

# 5. run the tunnel as a real service (survives reboot) + verify over HTTPS
# `sudo -n` probe: a password-prompting sudo must NOT enter this path (set -e
# would abort the whole script mid-go-live) — it falls through to the nohup
# fallback below, which prints the manual conversion commands.
if [ "$SYSTEMD_OK" = 1 ] && command -v sudo >/dev/null 2>&1 && sudo -n true 2>/dev/null; then
  # The system service reads /etc/cloudflared/config.yml, not the user one
  # above — copy it on every run so hostname/tunnel changes propagate.
  sudo mkdir -p /etc/cloudflared
  sudo cp "$HOME/.cloudflared/config.yml" /etc/cloudflared/config.yml
  # Stop a manual (nohup'd) instance from an earlier run of this script so
  # it doesn't duplicate the service. Anchored on the tunnel name, which
  # the systemd unit's cmdline does not contain — the service is untouched.
  pkill -f "cloudflared.*tunnel run $TUNNEL_NAME" 2>/dev/null || true
  # Install the systemd unit once (idempotent: skip if it already exists;
  # the unit reads /etc/cloudflared/config.yml).
  if ! systemctl cat cloudflared >/dev/null 2>&1; then
    sudo "$CD" service install
  fi
  sudo systemctl enable --now cloudflared
  if systemctl is-active --quiet cloudflared; then
    echo "      tunnel installed as systemd service 'cloudflared' (survives reboot)"
  fi
else
  if tunnel_running; then
    echo "      tunnel already running (nohup) — not started twice."
  else
    nohup "$CD" tunnel run "$TUNNEL_NAME" > "$HOME/.cloudflared/tunnel.log" 2>&1 &
    sleep 6
  fi
  echo "WARNING: sudo/systemd unavailable — the tunnel runs via nohup and will"
  echo "         NOT survive a reboot. To install it as a service later, run:"
  echo "           sudo mkdir -p /etc/cloudflared"
  echo "           sudo cp ~/.cloudflared/config.yml /etc/cloudflared/config.yml"
  echo "           sudo $CD service install"
  echo "           sudo systemctl enable --now cloudflared"
fi
for i in $(seq 1 15); do
  if curl -fsS "https://$HOST_TARGET/health" 2>/dev/null; then break; fi
  sleep 2
done
echo
echo "[5/5] LIVE: https://$HOST_TARGET  (real app; first visit creates your project)"
echo "      Optional hardening: put Cloudflare Access in front of the hostname"
echo "      (Zero Trust dashboard) — app-level auth is a documented v1.x deferral."
