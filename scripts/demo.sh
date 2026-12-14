#!/usr/bin/env bash
set -euo pipefail

# One-command DataPulse AI demo bootstrap (supports PROFILE=full or PROFILE=core).
# Set COMPOSE_PROJECT_NAME to run it in a Compose project other than `datapulse`.
cd "$(dirname "$0")/.."

PROFILE="${PROFILE:-full}"
SCENARIO="${DEMO_SCENARIO:-schema_drift_amount}"

if [ ! -f .env ]; then
  echo "==> Creating .env from .env.example..."
  cp .env.example .env
fi

echo "==> Starting DataPulse AI stack (profile=${PROFILE})..."
docker compose --profile "${PROFILE}" up -d --build

# Host address of a published service port, read from Compose so port overrides
# in `.env` or the shell are honored.
published() {
  docker compose --profile "${PROFILE}" port "$1" "$2"
}
API_URL="${DATAPULSE_API_URL:-http://$(published api 8000)}"

echo "==> Running database migrations..."
# Postgres belongs to the core/full profiles, so enable it alongside `tools`.
docker compose --profile "${PROFILE}" --profile tools run --rm migrate

echo "==> Waiting for API readiness at ${API_URL}/readyz..."
for i in $(seq 1 60); do
  if curl -fsS "${API_URL}/readyz" >/dev/null 2>&1; then
    echo "API is ready."
    break
  fi
  if [ "$i" -eq 60 ]; then
    echo "Timed out waiting for API readiness." >&2
    exit 1
  fi
  sleep 2
done

echo "==> Seeding demo users..."
# Run inside the API container so it uses the stack's own database URL, whatever
# host port Postgres is published on.
docker compose --profile "${PROFILE}" exec -T api python - < scripts/seed_users.py

echo "==> Signing in as engineer to trigger first simulated incident (${SCENARIO})..."
TOKEN="$(
  curl -fsS -X POST "${API_URL}/api/v1/auth/token" \
    -H "Content-Type: application/json" \
    -d '{"email":"engineer@datapulse.local","password":"engineer-demo-pass"}' \
  | uv run --frozen python -c 'import json,sys; print(json.load(sys.stdin)["access_token"])'
)"

curl -fsS -X POST "${API_URL}/api/v1/simulator/scenarios/${SCENARIO}/activate" \
  -H "Authorization: Bearer ${TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{}' >/dev/null

curl -fsS -X POST "${API_URL}/api/v1/simulator/tick" \
  -H "Authorization: Bearer ${TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{"ticks": 6}' >/dev/null

echo ""
echo "DataPulse AI demo is ready (profile=${PROFILE}):"
echo "  API:      ${API_URL}/docs"
if [ "${PROFILE}" = "full" ]; then
  echo "  Grafana:  http://$(published grafana 3000)"
  echo "  Langfuse: http://$(published langfuse 3000)"
fi
echo "  Dagster:  http://$(published dagster 3000)"
echo "  Console:  run \`pnpm dev\` in apps/web, then open http://127.0.0.1:3001"
