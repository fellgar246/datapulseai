#!/usr/bin/env bash
set -euo pipefail

# One-command DataPulse AI demo bootstrap (supports PROFILE=full or PROFILE=core).
PROFILE="${PROFILE:-full}"
API_URL="${DATAPULSE_API_URL:-http://127.0.0.1:${DATAPULSE_API_PORT:-8000}}"
SCENARIO="${DEMO_SCENARIO:-schema_drift_amount}"

echo "==> Starting DataPulse AI stack (profile=${PROFILE})..."
docker compose --profile "${PROFILE}" up -d --build

echo "==> Running database migrations..."
docker compose --profile tools run --rm migrate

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
uv run --frozen python scripts/seed_users.py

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
  echo "  Console:  http://127.0.0.1:${DATAPULSE_WEB_PORT:-3001}"
  echo "  Grafana:  http://127.0.0.1:${DATAPULSE_GRAFANA_PORT:-3002}"
fi
