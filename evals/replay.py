"""Run the production ShopFlow job against an isolated simulator replay."""

import os
import subprocess
from collections.abc import Generator, Sequence
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from secrets import token_urlsafe
from shutil import copytree, ignore_patterns
from tempfile import TemporaryDirectory
from time import monotonic, sleep

from alembic import command
from dagster_dbt import DbtCliResource
from evals.metrics.detection import Check, SeedResult, Signal, score_seed
from fastapi.testclient import TestClient
from sqlalchemy import URL, Engine, func, select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from datapulse_core.db.tables import (
    Anomaly,
    CheckResult,
    Dataset,
    Incident,
    IncidentEvent,
    PipelineRun,
    QualityRule,
)
from datapulse_core.testing import InlineTaskQueue
from datapulse_core.testing.postgres import Database
from datapulse_simulator.clock import TICK
from datapulse_simulator.faults.log import DuckDBFaultLog
from datapulse_simulator.faults.schema import Scenario
from datapulse_simulator.runner import Simulator, SimulatorSettings, SourcePublisher
from datapulse_simulator.sinks import PostgresPaymentStore, PostgresSink, create_app

ROOT = Path(__file__).resolve().parents[1]
SCENARIOS_DIR = ROOT / "evals" / "scenarios"
DBT_DIR = ROOT / "pipelines" / "dbt_shopflow"


@dataclass(frozen=True, slots=True)
class Replay:
    seed: int
    ticks: int
    detections: SeedResult
    pipeline_runs: int
    incidents: int
    incident_events: int


@dataclass(frozen=True, slots=True)
class ReplayWorkspace:
    database: Database
    warehouse_path: Path
    result: Replay


@contextmanager
def _database() -> Generator[Database]:
    passwords = {
        f"datapulse_{role}": token_urlsafe(18)
        for role in ("api", "agent", "executor", "pipeline", "simulator")
    }
    credentials = {
        "POSTGRES_USER": "datapulse_admin",
        "POSTGRES_PASSWORD": token_urlsafe(18),
        "POSTGRES_DB": "datapulse",
        **{
            f"DATAPULSE_DB_{role.removeprefix('datapulse_').upper()}_PASSWORD": password
            for role, password in passwords.items()
        },
    }
    init = ROOT / "infra" / "docker" / "postgres" / "init.sql"
    env_flags = [argument for name in credentials for argument in ("--env", name)]
    container = subprocess.check_output(
        [
            "docker",
            "run",
            "--rm",
            "--detach",
            "--publish",
            "127.0.0.1::5432",
            "--volume",
            f"{init}:/docker-entrypoint-initdb.d/10-init.sql:ro",
            *env_flags,
            "pgvector/pgvector:pg16",
        ],
        env=os.environ | credentials,
        text=True,
    ).strip()
    try:
        binding = subprocess.check_output(["docker", "port", container, "5432/tcp"], text=True)
        host, port = binding.strip().rsplit(":", 1)
        url = URL.create(
            "postgresql+psycopg",
            credentials["POSTGRES_USER"],
            credentials["POSTGRES_PASSWORD"],
            host=host,
            port=int(port),
            database=credentials["POSTGRES_DB"],
        )
        database = Database(
            url.render_as_string(hide_password=False), passwords, ROOT / "alembic.ini"
        )
        engine = database.engine_for("datapulse_pipeline")
        deadline = monotonic() + 30
        try:
            while True:
                try:
                    with engine.connect() as connection:
                        connection.execute(text("select 1"))
                    break
                except OperationalError:
                    if monotonic() >= deadline:
                        raise
                    sleep(0.25)
        finally:
            engine.dispose()
        command.upgrade(database.alembic_config(), "head")
        yield database
    finally:
        subprocess.run(["docker", "stop", container], stdout=subprocess.DEVNULL, check=True)


def replay(seed: int, scenarios: Sequence[Scenario], ticks: int) -> Replay:
    """Evaluate one seed in its own process, database and artifact directories."""
    with replay_workspace(seed, scenarios, ticks) as workspace:
        return workspace.result


@contextmanager
def replay_workspace(
    seed: int, scenarios: Sequence[Scenario], ticks: int, *, start: datetime | None = None
) -> Generator[ReplayWorkspace]:
    """Expose the isolated pipeline's metadata and warehouse until scoring finishes."""
    with TemporaryDirectory(prefix=f"datapulse-eval-{seed}-") as temp, _database() as database:
        workspace = Path(temp)
        project = workspace / "dbt"
        warehouse_path = workspace / "warehouse.duckdb"
        copytree(DBT_DIR, project, ignore=ignore_patterns("target", "logs"))
        settings = SimulatorSettings(
            _env_file=None,  # pyright: ignore[reportCallIssue]
            seed=seed,
            state_path=workspace / "sim.duckdb",
            landing_dir=workspace / "landing",
            scenarios_dir=SCENARIOS_DIR,
            dbt_project_dir=project,
        )
        if start is not None:
            settings = settings.model_copy(update={"start": start})
        # These settings are shared by the dbt and raw assets during the replay.
        replay_env = {
            "DATAPULSE_DB_PIPELINE_URL": database.url_for("datapulse_pipeline"),
            "DATAPULSE_WAREHOUSE_KIND": "duckdb",
            "DATAPULSE_WAREHOUSE_PATH": str(warehouse_path),
            "DATAPULSE_SIM_STATE_PATH": str(settings.state_path),
            "DATAPULSE_LANDING_DIR": str(settings.landing_dir),
            "DATAPULSE_INCIDENT_MIN_SEVERITY": "medium",
            "DATAPULSE_INCIDENT_GROUP_WINDOW_TICKS": "3",
        }
        pipeline = database.engine_for("datapulse_pipeline")
        sources = database.engine_for("datapulse_simulator")
        previous = {key: os.environ.get(key) for key in replay_env}
        os.environ.update(replay_env)
        try:
            _run_ticks(settings, pipeline, sources, scenarios, ticks, workspace / "dagster.log")
            result = _read_results(pipeline, seed, scenarios, ticks, settings.state_path)
            yield ReplayWorkspace(database, warehouse_path, result)
        finally:
            for key, value in previous.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
            pipeline.dispose()
            sources.dispose()


def _run_ticks(
    settings: SimulatorSettings,
    pipeline: Engine,
    sources: Engine,
    scenarios: Sequence[Scenario],
    ticks: int,
    log_path: Path,
) -> None:
    from datapulse_dagster_shopflow.definitions import defs
    from datapulse_dagster_shopflow.hooks import PROFILE_AS_OF_TAG

    job = defs.resolve_job_def("shopflow")
    sink = PostgresSink(sources)
    payments = PostgresPaymentStore(sources)
    sink.create_tables()
    payments.create_tables()
    simulator = Simulator(settings, publisher=SourcePublisher(sink, payments, settings.landing_dir))
    simulator.run(seed=settings.seed, ticks=0, scenario_ids=[scenario.id for scenario in scenarios])
    with TestClient(create_app(payments)) as client, log_path.open("w", encoding="utf-8") as log:
        resources = {
            "dbt": DbtCliResource(project_dir=settings.dbt_project_dir),
            "pipeline_db": pipeline,
            "payments_api_url": client,
            "landing_dir": settings.landing_dir,
            "task_queue": InlineTaskQueue(require_handlers=False),
        }
        for tick in range(ticks):
            [published] = simulator.tick()
            with redirect_stdout(log), redirect_stderr(log):
                result = job.execute_in_process(
                    resources=resources,
                    tags={
                        "tick": str(tick),
                        PROFILE_AS_OF_TAG: (published.tick_start + TICK).isoformat(),
                    },
                    raise_on_error=False,
                    run_config={"loggers": {"console": {"config": {"log_level": "ERROR"}}}},
                )
            if not result.success:
                errors = [
                    event.step_failure_data.error.message
                    for event in result.get_step_failure_events()
                    if event.step_failure_data.error is not None
                ]
                raise RuntimeError(f"Seed {settings.seed}, tick {tick}: {'; '.join(errors)}")
            if tick % 8 == 7 or tick == ticks - 1:
                print(f"Seed {settings.seed}: replayed {tick + 1}/{ticks} ticks", flush=True)


def _read_results(
    engine: Engine, seed: int, scenarios: Sequence[Scenario], ticks: int, state_path: Path
) -> Replay:
    with Session(engine) as session:
        checks = [
            Check(tick, dataset, rule, kind, status, str(incident) if incident else None, root)
            for tick, dataset, rule, kind, status, incident, root in session.execute(
                select(
                    PipelineRun.tick,
                    Dataset.node_id,
                    QualityRule.rule_key,
                    QualityRule.rule_type,
                    CheckResult.status,
                    CheckResult.incident_id,
                    Incident.candidate_root_node,
                )
                .select_from(CheckResult)
                .join(PipelineRun, PipelineRun.id == CheckResult.pipeline_run_id)
                .join(Dataset, Dataset.id == CheckResult.dataset_id)
                .join(QualityRule, QualityRule.id == CheckResult.rule_id)
                .outerjoin(Incident, Incident.id == CheckResult.incident_id)
            )
            if tick is not None
        ]
        anomalies = [
            Signal(tick, dataset, kind, "anomaly", str(incident) if incident else None, root)
            for tick, dataset, kind, incident, root in session.execute(
                select(
                    PipelineRun.tick,
                    Dataset.node_id,
                    Anomaly.kind,
                    Anomaly.incident_id,
                    Incident.candidate_root_node,
                )
                .select_from(Anomaly)
                .join(PipelineRun, PipelineRun.id == Anomaly.first_run_id)
                .join(Dataset, Dataset.id == Anomaly.dataset_id)
                .outerjoin(Incident, Incident.id == Anomaly.incident_id)
            )
            if tick is not None
        ]
        runs = session.scalar(select(func.count()).select_from(PipelineRun)) or 0
        incidents = session.scalar(select(func.count()).select_from(Incident)) or 0
        events = session.scalar(select(func.count()).select_from(IncidentEvent)) or 0
    result = score_seed(seed, scenarios, DuckDBFaultLog(state_path).records(), checks, anomalies)
    return Replay(seed, ticks, result, runs, incidents, events)
