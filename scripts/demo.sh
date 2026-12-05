#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."
if [[ ! -e .env ]]; then
    cp .env.example .env
fi

# Give each demo a fresh warehouse, CSV landing directory and Dagster history.
export DATAPULSE_SHOPFLOW_DATA_DIR="/data/demo-$(date -u +%Y%m%dT%H%M%S)-$$"
export DATAPULSE_SIM_TICK_SENSOR_ENABLED=0
compose=(docker compose --project-name "${DATAPULSE_DEMO_PROJECT:-datapulse-demo}" --profile core)

"${compose[@]}" up --build -d --wait --wait-timeout 180
"${compose[@]}" run --rm migrate

scenarios=(
    schema_drift_amount duplicate_batch_retry late_payments null_customer_fk
    currency_mxn_shift missing_country_partition revenue_join_fanout
)
simulation=(datapulse sim run --seed 42 --ticks 48)
for scenario in "${scenarios[@]}"; do
    simulation+=(--scenario "$scenario")
done
"${compose[@]}" exec -T dagster "${simulation[@]}"

"${compose[@]}" exec -T dagster python - "${scenarios[@]}" <<'PY'
import json
import subprocess
import sys

from datapulse_core.settings import load_shopflow_settings
from datapulse_core.warehouse.duckdb import DuckDBWarehouse
from datapulse_dagster_shopflow.hooks import PROFILE_AS_OF_TAG
from datapulse_simulator.clock import TICK, DuckDBClockStore
from datapulse_simulator.faults import DuckDBFaultLog
from datapulse_simulator.runner import SimulatorSettings

state_path = SimulatorSettings().state_path
clock = DuckDBClockStore(state_path).load()
if clock is None or clock.current_tick != 48:
    raise SystemExit("Expected exactly 48 completed simulator ticks")
print("Verified 48 simulator ticks")

tags = {
    "tick": str(clock.current_tick - 1),
    PROFILE_AS_OF_TAG: (clock.start + clock.current_tick * TICK).isoformat(),
}
subprocess.run(
    ["dagster", "job", "execute", "-m", "datapulse_dagster_shopflow.definitions",
     "-j", "shopflow", "--tags", json.dumps(tags)],
    check=True,
)

faults = [record for record in DuckDBFaultLog(state_path).records() if record.seed == clock.seed]
applied = {record.scenario_id for record in faults if record.rows_affected or record.details.get("commit")}
missing = set(sys.argv[1:]) - applied
if missing:
    raise SystemExit("Scenarios without a logged mutation: " + ", ".join(sorted(missing)))
print(f"Verified all {len(sys.argv) - 1} scenarios in sim.fault_log")

with DuckDBWarehouse(load_shopflow_settings().warehouse_path, read_only=True) as warehouse:
    rows, joined_orders = warehouse.query(
        "select count(*), sum(order_count) from marts.daily_revenue"
    ).rows[0]
    if rows == 0:
        raise SystemExit("marts.daily_revenue is empty")
    placed = warehouse.query("select count(*) from staging.stg_orders where status = 'placed'").rows[0][0]
    if joined_orders <= placed:
        raise SystemExit("The revenue model did not exhibit the expected fan-out")
print(f"Verified dbt build and marts.daily_revenue ({rows} rows with the fan-out)")
PY

printf '\nDagster  http://%s\nAPI      http://%s/docs\n' \
    "$("${compose[@]}" port dagster 3000)" "$("${compose[@]}" port api 8000)"
