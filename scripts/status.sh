#!/usr/bin/env bash
# One-command status for the self-hosted testset-generator stack
# (compose: api / web / postgres + Cloudflare Tunnel).
#
# Usage:
#   bash scripts/status.sh                                    # local stack + tunnel
#   bash scripts/status.sh testsets-generator.adithyakpb.com  # + public URL probe
#   bash scripts/status.sh host https://svc-xyz.run.app       # + Cloud Run (GCP) probe
#
# The GCP URL is taken from argv[2] or CLOUD_RUN_SERVICE_URL in .env.
#
# Exit 0 when everything critical is up, 1 otherwise. Safe to run before
# go-live: prints "not installed" instead of erroring for missing pieces.
# Runbook: README "Hosting from this machine".
set -u

REPO_DIR="$(cd "$(dirname "$0")/.." && pwd)"
TUNNEL_LOG="$HOME/.cloudflared/tunnel.log"
CF_BIN="${CLOUDFLARED:-cloudflared}"
HOST="${1:-}"

# Ports follow .env (same defaults as docker-compose.yml). Read with sed,
# never source: .env holds secrets.
env_val() {
  local v=""
  if [ -f "$REPO_DIR/.env" ]; then
    v="$(sed -n "s/^$1=//p" "$REPO_DIR/.env" | tail -1 | tr -d '\r"')"
  fi
  echo "${v:-$2}"
}
API_PORT="$(env_val API_PORT 8095)"
WEB_PORT="$(env_val WEB_PORT 8096)"

# --- output helpers ---
if [ -t 1 ]; then
  G=$'\033[32m'; R=$'\033[31m'; Y=$'\033[33m'; B=$'\033[1m'; N=$'\033[0m'
else
  G=""; R=""; Y=""; B=""; N=""
fi
fail=0
ok()     { printf '  %s✓%s %s\n' "$G" "$N" "$1"; }
bad()    { printf '  %s✗%s %s\n' "$R" "$N" "$1"; fail=1; }
warn()   { printf '  %s·%s %s\n' "$Y" "$N" "$1"; }
banner() { printf '\n%s%s%s\n' "$B" "$1" "$N"; }
oneline() { printf '%s' "$1" | tr '\n' ' ' | tr -s ' ' | cut -c1-120; }

echo "testset-generator status — $(date '+%Y-%m-%d %H:%M %Z')"

# --- containers ---
banner "containers (docker compose ps)"
running=""
if command -v docker >/dev/null 2>&1; then
  docker compose --project-directory "$REPO_DIR" ps 2>&1 | sed 's/^/  /'
  running="$(docker compose --project-directory "$REPO_DIR" ps --services --filter status=running 2>/dev/null || true)"
  for svc in api web postgres; do
    if printf '%s\n' "$running" | grep -qx "$svc"; then
      ok "$svc: up"
    else
      bad "$svc: down — see: docker compose logs $svc"
    fi
  done
else
  bad "docker: not installed"
fi

# --- api health ---
banner "api  (http://localhost:$API_PORT/health)"
resp="$(curl -s -m 5 -w $'\n%{http_code}' "http://localhost:$API_PORT/health" 2>/dev/null || true)"
code="${resp##*$'\n'}"
body="${resp%$'\n'*}"
if [ "$code" = "200" ] && \
   printf '%s' "$body" | grep -q '"ok"[[:space:]]*:[[:space:]]*true' && \
   printf '%s' "$body" | grep -q '"db"[[:space:]]*:[[:space:]]*"up"'; then
  ok "api: 200 {\"ok\":true,\"db\":\"up\"}"
elif [ "$code" = "503" ]; then
  bad "api: 503 — api up but Postgres down (docker compose logs postgres)"
elif [ -z "$code" ] || [ "$code" = "000" ]; then
  bad "api: no response on :$API_PORT (docker compose up -d)"
else
  bad "api: HTTP $code${body:+ — $(oneline "$body")}"
fi

# --- web ---
banner "web  (http://localhost:$WEB_PORT/)"
wcode="$(curl -s -o /dev/null -m 5 -w '%{http_code}' "http://localhost:$WEB_PORT/" 2>/dev/null || true)"
if [ "$wcode" = "200" ]; then
  ok "web: 200"
else
  bad "web: HTTP ${wcode:-000} (docker compose up -d web)"
fi

# --- tunnel ---
banner "tunnel"
if command -v systemctl >/dev/null 2>&1 && systemctl is-active --quiet cloudflared 2>/dev/null; then
  ok "cloudflared: systemd service active"
elif pgrep -f "cloudflared tunnel run" >/dev/null 2>&1; then
  ok "cloudflared: running (manual process — consider: sudo cloudflared service install)"
elif command -v "$CF_BIN" >/dev/null 2>&1 || [ -x "$HOME/.local/bin/cloudflared" ]; then
  bad "cloudflared: installed but not running (sudo systemctl start cloudflared, or re-run scripts/go-live-cloudflared.sh)"
else
  warn "cloudflared: not installed — site is not public yet (scripts/go-live-cloudflared.sh)"
fi
if [ -f "$TUNNEL_LOG" ]; then
  warn "last lines of $TUNNEL_LOG:"
  tail -n 3 "$TUNNEL_LOG" | sed 's/^/      /'
elif command -v journalctl >/dev/null 2>&1 && systemctl is-active --quiet cloudflared 2>/dev/null; then
  journalctl -u cloudflared -n 3 --no-pager -q 2>/dev/null | sed 's/^/      /'
fi

# --- public URL (optional arg) ---
if [ -n "$HOST" ]; then
  banner "public  (https://$HOST/health)"
  pub="$(curl -s -m 10 -w $'\n%{http_code}' "https://$HOST/health" 2>/dev/null || true)"
  pcode="${pub##*$'\n'}"
  pbody="${pub%$'\n'*}"
  if [ "$pcode" = "200" ] && printf '%s' "$pbody" | grep -q '"ok"[[:space:]]*:[[:space:]]*true'; then
    ok "public: 200 — live end to end"
  elif [ "$pcode" = "200" ]; then
    warn "public: 200, unexpected body: $(oneline "$pbody")"
  elif [ "$pcode" = "503" ]; then
    bad "public: 503 — tunnel fine, api/Postgres down"
  elif [ "$pcode" = "530" ]; then
    bad "public: 530 — Cloudflare cannot reach the tunnel (tunnel down or DNS misrouted)"
  elif [ "$pcode" = "301" ] || [ "$pcode" = "302" ] || [ "$pcode" = "307" ] || [ "$pcode" = "308" ]; then
    warn "public: HTTP $pcode redirect — Cloudflare Access is likely gating the site (expected when enabled)"
  elif [ "$pcode" = "401" ] || [ "$pcode" = "403" ]; then
    warn "public: HTTP $pcode — Cloudflare Access is gating the site (sign in via browser)"
  elif [ -z "$pcode" ] || [ "$pcode" = "000" ]; then
    bad "public: unreachable — tunnel down or DNS not routed"
  else
    bad "public: HTTP $pcode"
  fi
fi

# --- cloud run (optional 2nd arg / CLOUD_RUN_SERVICE_URL in .env) ---
GCP_URL="${2:-$(env_val CLOUD_RUN_SERVICE_URL '')}"
if [ -n "$GCP_URL" ]; then
  banner "cloud run  ($GCP_URL/health)"
  gresp="$(curl -s -m 10 -w $'\n%{http_code}' "$GCP_URL/health" 2>/dev/null || true)"
  gcode="${gresp##*$'\n'}"
  gbody="${gresp%$'\n'*}"
  if [ "$gcode" = "200" ] && printf '%s' "$gbody" | grep -q '"ok"[[:space:]]*:[[:space:]]*true'; then
    ok "cloud run: 200 {\"ok\":true,\"db\":\"up\"}"
  elif [ "$gcode" = "403" ]; then
    warn "cloud run: 403 — Cloudflare Access / IAP is gating it (expected when enabled; /health is public by default on this deploy)"
  elif [ -z "$gcode" ] || [ "$gcode" = "000" ]; then
    bad "cloud run: unreachable — service not deployed or URL wrong (deploy/google/README.md)"
  else
    bad "cloud run: HTTP $gcode${gbody:+ — $(oneline "$gbody")}"
  fi
fi

# --- verdict ---
if [ "$fail" -eq 0 ]; then
  printf '\n%s✓ ALL GOOD%s — stack is up.\n' "$G$B" "$N"
else
  printf '\n%s✗ PROBLEMS%s — fix the ✗ lines above.\n' "$R$B" "$N"
fi
exit "$fail"
