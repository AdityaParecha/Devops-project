#!/usr/bin/env bash
# Deploy a new version of the shop on the Backend server, with automatic rollback.
# Run on the backend as the 'ubuntu' user (the CD pipeline does this over SSH):
#   bash deploy_shop.sh [shop_source_dir]      default: ~/devops-demo-shop
#
# 1. build a new image from the source folder
# 2. keep the current image as :previous
# 3. replace the running container (same settings setup.sh uses)
# 4. wait for /api/health to report a healthy database
# 5. if it never does, put the previous image back and exit with an error
# The database URL (with its password) is read from the running container, so no secret is needed here.
set -euo pipefail

SRC="${1:-$HOME/devops-demo-shop}"
NAME=devops-demo-app
IMG=localhost/devops-demo-shop

DB_URL="$(podman inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$NAME" 2>/dev/null | sed -n 's/^DATABASE_URL=//p')"
[[ -n "$DB_URL" ]] || { echo "ERROR: no existing '$NAME' container to copy DATABASE_URL from - run setup.sh first."; exit 1; }

echo "==> Building $IMG:new from $SRC"
podman build -q -t "$IMG:new" "$SRC" >/dev/null

podman image exists "$IMG:latest" && podman tag "$IMG:latest" "$IMG:previous"

run_image() {  # same options as infra/aws/setup.sh
  podman rm -f "$NAME" >/dev/null 2>&1 || true
  podman run -d --name "$NAME" --restart=always --network host --log-driver journald \
    -e DATABASE_URL="$DB_URL" -e ENABLE_FAULTS=true -e LOG_LEVEL=INFO "$1" >/dev/null
}

healthy() {
  for _ in $(seq 1 30); do
    curl -fs -m 3 http://127.0.0.1:8000/api/health | grep -q '"database":"healthy"' && return 0
    sleep 2
  done
  return 1
}

echo "==> Starting the new version"
run_image "$IMG:new"
if healthy; then
  podman tag "$IMG:new" "$IMG:latest"
  echo "==> Deploy OK: shop is healthy on the new version"
  exit 0
fi

echo "==> Health check FAILED - rolling back to the previous version"
if podman image exists "$IMG:previous"; then
  run_image "$IMG:previous"
  healthy && echo "==> Rollback OK: previous version is serving again" || echo "==> Rollback started but shop is still unhealthy"
fi
exit 1
