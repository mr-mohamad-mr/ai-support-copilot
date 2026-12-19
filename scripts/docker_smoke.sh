#!/usr/bin/env bash
# Container smoke test (CI runs it after `docker build`): starts the image
# the way docker-compose.yml does (read-only root, tmpfs /tmp, no
# capabilities, a volume for /data), waits for its HEALTHCHECK to report
# healthy, then exercises /health, sign-up, login, a document and /chat
# over HTTP. Usage: scripts/docker_smoke.sh [image]
set -euo pipefail

IMAGE="${1:-ai-support-copilot:ci}"
NAME="copilot-smoke-$$"
VOLUME="copilot-smoke-data-$$"
PORT="${SMOKE_PORT:-18000}"
BASE="http://127.0.0.1:${PORT}"

cleanup() {
  status=$?
  if [ "$status" -ne 0 ]; then
    echo "--- container logs ---"
    docker logs "$NAME" 2>&1 | tail -n 50 || true
  fi
  docker rm -f "$NAME" >/dev/null 2>&1 || true
  docker volume rm "$VOLUME" >/dev/null 2>&1 || true
  exit "$status"
}
trap cleanup EXIT

uid="$(docker run --rm --entrypoint id "$IMAGE" -u)"
if [ "$uid" = "0" ]; then echo "image runs as root" >&2; exit 1; fi
echo "runs as uid $uid"

docker run -d --name "$NAME" \
  --read-only --tmpfs /tmp:size=16m \
  --cap-drop ALL --security-opt no-new-privileges:true \
  -v "$VOLUME:/data" \
  -e COPILOT_SECRET="ci-smoke-secret-$(date +%s)-not-for-production" \
  -p "127.0.0.1:${PORT}:8000" \
  --health-interval 2s --health-start-period 5s \
  "$IMAGE" >/dev/null

for _ in $(seq 1 45); do
  health="$(docker inspect -f '{{.State.Health.Status}}' "$NAME")"
  [ "$health" = "healthy" ] && break
  [ "$(docker inspect -f '{{.State.Running}}' "$NAME")" = "true" ] || { echo "container exited" >&2; exit 1; }
  sleep 1
done
echo "health: $health"
[ "$health" = "healthy" ]

curl -fsS "$BASE/health"; echo

curl -fsS -X POST "$BASE/auth/register" -H 'Content-Type: application/json' \
  -d '{"tenant_name":"Smoke","username":"smoke","password":"smoke-password"}' >/dev/null
token="$(curl -fsS -X POST "$BASE/auth/login" -H 'Content-Type: application/json' \
  -d '{"username":"smoke","password":"smoke-password"}' \
  | python3 -c 'import json,sys; print(json.load(sys.stdin)["access_token"])')"
curl -fsS -X POST "$BASE/documents" -H "Authorization: Bearer $token" -H 'Content-Type: application/json' \
  -d '{"title":"Returns Policy","content":"You can return any unused item within 30 days of delivery for a full refund."}' >/dev/null
answer="$(curl -fsS -X POST "$BASE/chat" -H "Authorization: Bearer $token" -H 'Content-Type: application/json' \
  -d '{"question":"How many days do I have to return an item?"}')"
echo "$answer" | python3 -c '
import json, sys
body = json.load(sys.stdin)
assert body["needs_human"] is False, body
assert body["citations"][0]["document_title"] == "Returns Policy", body
print("chat: cited", body["citations"][0]["document_title"])
'
echo "smoke test passed"
