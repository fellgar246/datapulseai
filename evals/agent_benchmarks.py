"""Measure the SQL assistant and the RCA agent on isolated ShopFlow replays."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter
from uuid import UUID

from evals.metrics.rca import RcaGroundTruth, RcaTrial
from evals.metrics.sql import (
    SqlCandidate,
    SqlEvalMetrics,
    evaluate_sql_golden,
    load_golden_questions,
)
from evals.replay import ReplayWorkspace, replay_workspace
from pydantic import SecretStr
from sqlalchemy.orm import Session, sessionmaker

from datapulse_agents.llm import build_llm_provider
from datapulse_agents.rca import RCAAgent
from datapulse_agents.runtime.budget import BudgetExceededError, BudgetLimits
from datapulse_agents.sql import SqlAgent
from datapulse_agents.tools import AgentTools
from datapulse_agents.tools.models import RunSqlInput, RunSqlOutput
from datapulse_core.db.session import create_session_factory, session_scope
from datapulse_core.db.tables import AgentRun
from datapulse_core.errors import DataPulseError
from datapulse_core.incidents.service import IncidentService
from datapulse_core.interfaces import LLMProvider, QueryResult
from datapulse_core.models import RootCauseHypothesis
from datapulse_core.settings import Settings
from datapulse_simulator.faults.schema import Scenario
from datapulse_worker.tools import agent_tools

_SQL_START = datetime(2026, 1, 1, tzinfo=UTC)


def _workspace_settings(settings: Settings, workspace: ReplayWorkspace) -> Settings:
    return settings.model_copy(
        update={
            "db_url": SecretStr(workspace.database.url_for("datapulse_api")),
            "db_agent_url": SecretStr(workspace.database.url_for("datapulse_agent")),
            "warehouse_path": workspace.warehouse_path,
            "warehouse_kind": "duckdb",
        }
    )


def benchmark_sql(seed: int, ticks: int, settings: Settings, threshold: float) -> SqlEvalMetrics:
    """Run all questions against a fault-free ShopFlow warehouse."""
    provider = build_llm_provider(settings)
    with replay_workspace(seed, (), ticks, start=_SQL_START) as workspace:
        return score_sql_workspace(workspace, settings, provider, threshold)


def score_sql_workspace(
    workspace: ReplayWorkspace, settings: Settings, provider: LLMProvider, threshold: float
) -> SqlEvalMetrics:
    settings = _workspace_settings(settings, workspace)
    engine = workspace.database.engine_for("datapulse_api")
    try:
        with agent_tools(settings) as tools:
            agent = SqlAgent(
                create_session_factory(engine),
                provider,
                tools,
                settings.llm_model_reasoning,
                BudgetLimits.from_settings(settings),
            )
            return score_sql_agent(agent, tools, threshold)
    finally:
        engine.dispose()


def score_sql_agent(agent: SqlAgent, tools: AgentTools, threshold: float) -> SqlEvalMetrics:
    """Pass only natural-language questions to the agent and score its guarded results."""

    def reference(sql: str) -> QueryResult:
        return _query_result(tools.run_sql_readonly(RunSqlInput(query=sql)))

    def answer(question: str) -> SqlCandidate:
        try:
            response = agent.ask(question)
        except BudgetExceededError as exc:
            return SqlCandidate(error=exc.code)
        if response.result is None:
            return SqlCandidate(sql=response.sql, error=response.rejection_reason)
        return SqlCandidate(sql=response.sql, result=_query_result(response.result))

    return evaluate_sql_golden(load_golden_questions(), reference, answer, threshold=threshold)


def _query_result(result: RunSqlOutput) -> QueryResult:
    return QueryResult(result.columns, result.rows, result.truncated, result.elapsed_ms)


def scenario_ticks(scenario: Scenario, max_ticks: int) -> int:
    """Return the minimum ticks needed to inject and detect one isolated scenario."""
    needed = 1 + max(
        scenario.end_tick or scenario.start_tick,
        scenario.start_tick + scenario.expected.max_ticks_to_detect,
    )
    return min(max_ticks, needed)


def benchmark_rca_case(
    seed: int,
    scenario: Scenario,
    ticks: int,
    settings: Settings,
    *,
    cache_dir: Path | None = None,
) -> RcaTrial:
    """Run one isolated simulator replay with a single fault and investigate its incident."""
    provider = build_llm_provider(settings)
    case_ticks = scenario_ticks(scenario, ticks)
    with replay_workspace(seed, (scenario,), case_ticks, cache_dir=cache_dir) as workspace:
        return score_rca_case(workspace, scenario, settings, provider)


@dataclass(frozen=True, slots=True)
class _Investigation:
    hypothesis: RootCauseHypothesis | None
    cost_usd: float | None
    latency_s: float | None
    error: str | None
    incident_id: str | None = None
    agent_run_id: str | None = None


def score_rca_case(
    workspace: ReplayWorkspace,
    scenario: Scenario,
    settings: Settings,
    provider: LLMProvider,
) -> RcaTrial:
    """Score one isolated single-fault replay with no simulator ground truth in agent context."""
    [measurement] = score_rca_workspace(workspace, (scenario,), settings, provider)
    return measurement


def score_rca_workspace(
    workspace: ReplayWorkspace,
    scenarios: Sequence[Scenario],
    settings: Settings,
    provider: LLMProvider,
) -> list[RcaTrial]:
    """Measure real graph runs with no simulator ground truth in the agent context."""
    settings = _workspace_settings(settings, workspace)
    engine = workspace.database.engine_for("datapulse_api")
    sessions = create_session_factory(engine)
    catalog = {scenario.id: scenario for scenario in scenarios}
    trials: list[RcaTrial] = []
    investigated_incidents: set[UUID] = set()
    try:
        with agent_tools(settings) as tools:
            agent = RCAAgent(
                sessions,
                provider,
                tools,
                settings.llm_model_reasoning,
                BudgetLimits.from_settings(settings),
                min_confidence=settings.agent_min_confidence,
            )
            for trial in workspace.result.detections.trials:
                if trial.scenario not in catalog:
                    continue
                if trial.first_fault_tick is None:
                    measurement = _Investigation(None, None, None, "no_fault_injected")
                else:
                    incident = trial.detection.incident_id if trial.detection is not None else None
                    if incident is None and trial.incidents:
                        incident = trial.incidents[0].incident_id
                    if incident is None:
                        measurement = _Investigation(None, None, None, "no_detected_incident")
                    else:
                        incident_id = UUID(incident)
                        if incident_id in investigated_incidents:
                            raise ValueError(
                                f"incident {incident_id} cannot be reused across RCA cases"
                            )
                        investigated_incidents.add(incident_id)
                        measurement = _investigate(sessions, agent, incident_id)
                truth = catalog[trial.scenario].ground_truth
                trials.append(
                    RcaTrial(
                        scenario_id=trial.scenario,
                        seed=trial.seed,
                        ground_truth=RcaGroundTruth(
                            scenario_id=trial.scenario,
                            root_node=truth.root_node,
                            category=truth.category,
                        ),
                        hypothesis=measurement.hypothesis,
                        cost_usd=measurement.cost_usd,
                        latency_s=measurement.latency_s,
                        error=measurement.error,
                        incident_id=measurement.incident_id,
                        agent_run_id=measurement.agent_run_id,
                    )
                )
    finally:
        engine.dispose()
    return trials


def _investigate(
    sessions: sessionmaker[Session], agent: RCAAgent, incident: UUID
) -> _Investigation:
    service = IncidentService()
    with session_scope(sessions) as session:
        service.transition(session, incident, "triaging", actor_type="system", actor="benchmark")
        session.flush()
        service.transition(
            session, incident, "investigating", actor_type="agent", actor="benchmark"
        )

    started = perf_counter()
    run_id: UUID | None = None
    try:
        result = agent.run(incident)
    except BudgetExceededError as exc:
        run_id = UUID(str(exc.context["agent_run_id"]))
        hypothesis, error = None, exc.code
    except DataPulseError as exc:
        raw_run = exc.context.get("agent_run_id")
        run_id = UUID(str(raw_run)) if raw_run is not None else None
        hypothesis, error = None, exc.code
    else:
        run_id = result.run_id
        hypothesis = result.hypothesis if result.outcome == "accepted" else None
        error = result.escalation_reason
    duration = perf_counter() - started
    cost: float | None = None
    if run_id is not None:
        with sessions() as session:
            cost = float(session.get_one(AgentRun, run_id).cost_usd)
    return _Investigation(
        hypothesis,
        cost,
        duration,
        error,
        str(incident),
        str(run_id) if run_id is not None else None,
    )
