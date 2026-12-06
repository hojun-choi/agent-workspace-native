#!/bin/bash
# Start the portal after Docker and the host Tailscale address are ready.
set -euo pipefail
base=$(cd -- "$(dirname -- "$0")/.." && pwd -P)
cd "$base/upgrade-portal"

if [ -f .env ]; then
  set -a
  # shellcheck disable=SC1091
  source .env
  set +a
fi

tailnet_ip="${TAILSCALE_IP:-$(/usr/bin/tailscale ip -4 2>/dev/null | head -n 1 || true)}"
if [ -z "$tailnet_ip" ]; then
  printf 'TAILSCALE_IP is not configured and tailscale ip -4 returned empty.\n' >&2
  exit 1
fi

for _attempt in $(seq 1 60); do
  if /usr/bin/tailscale ip -4 2>/dev/null | grep -Fxq "$tailnet_ip" \
     && /usr/bin/docker info --format '{{.ServerVersion}}' >/dev/null 2>&1; then
    exec /usr/bin/docker compose up -d --no-build
  fi
  sleep 2
done

printf 'Docker or the configured Tailscale address was unavailable at startup.\n' >&2
exit 1
