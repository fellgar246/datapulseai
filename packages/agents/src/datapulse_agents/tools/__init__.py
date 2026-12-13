"""The default read-only tools available to DataPulse agents."""

from collections.abc import Callable, Mapping, Set
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, JsonValue, TypeAdapter, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from datapulse_agents.guardrails.sql import AgentSqlReader
from datapulse_agents.tools.changes import (
    GetRecentChangesInput,
    GetRecentChangesOutput,
    get_recent_changes,
)
from datapulse_agents.tools.knowledge import (
    SearchKnowledgeInput,
    SearchKnowledgeOutput,
    citation_exists,
    search_knowledge,
)
from datapulse_agents.tools.models import (
    AnomalyOutput,
    CheckResultOutput,
    GetAnomaliesInput,
    GetAnomaliesOutput,
    GetCheckResultsInput,
    GetCheckResultsOutput,
    GetLineageInput,
    GetLineageOutput,
    GetProfileHistoryInput,
    GetProfileHistoryOutput,
    LineageEdgeOutput,
    LineageNodeOutput,
    RunSqlInput,
    RunSqlOutput,
)
from datapulse_agents.tools.pii import masked_columns
from datapulse_core.db.tables import (
    Anomaly,
    CheckResult,
    Dataset,
    Incident,
    PipelineRun,
    QualityRule,
)
from datapulse_core.errors import InvalidInputError, NotFoundError
from datapulse_core.interfaces import EmbeddingProvider, LLMMessage, ToolCall, ToolSpec
from datapulse_core.models import Citation
from datapulse_lineage.queries import LineageQueries
from datapulse_lineage.repository import LineageGraphCache
from datapulse_profiling.repository import ProfileRepository
from datapulse_rag.embeddings import LocalEmbeddingProvider
from datapulse_rag.search import HybridSearch

__all__ = ["AgentTools", "untrusted_json", "untrusted_tool_result"]

_WAREHOUSE_ROWS = TypeAdapter(
    tuple[tuple[Any, ...], ...], config=ConfigDict(ser_json_bytes="base64")
)
_JSON_ROWS = TypeAdapter(tuple[tuple[JsonValue, ...], ...])
_DELIMITER_ESCAPES = str.maketrans({"<": r"\u003c", ">": r"\u003e", "&": r"\u0026"})


def untrusted_json(data: BaseModel) -> str:
    """Escape characters that could imitate the delimiters around prompt data."""
    return data.model_dump_json().translate(_DELIMITER_ESCAPES)


def untrusted_tool_result(tool_use_id: str, result: BaseModel) -> LLMMessage:
    """Render JSON data inside delimiters that payload strings cannot imitate."""
    payload = untrusted_json(result)
    return LLMMessage(
        role="user",
        content=[
            {
                "type": "tool_result",
                "tool_use_id": tool_use_id,
                "content": f"<untrusted_tool_output>\n{payload}\n</untrusted_tool_output>",
            }
        ],
    )


@dataclass(frozen=True, slots=True)
class _Tool:
    spec: ToolSpec
    invoke: Callable[[dict[str, Any]], BaseModel]


def _tool[Input: BaseModel](
    name: str, description: str, model: type[Input], handler: Callable[[Input], BaseModel]
) -> _Tool:
    def invoke(arguments: dict[str, Any]) -> BaseModel:
        try:
            request = model.model_validate(arguments)
        except ValidationError:
            raise InvalidInputError(
                "invalid agent tool arguments", context={"tool": name}
            ) from None
        return handler(request)

    return _Tool(
        ToolSpec(name=name, description=description, input_schema=model.model_json_schema()), invoke
    )


class AgentTools:
    """Read metadata with agent sessions and data through the guarded SQL reader."""

    def __init__(
        self,
        sessions: sessionmaker[Session],
        sql_reader: AgentSqlReader,
        *,
        pii_defaults: Mapping[str, Set[str]] | None = None,
        embedder: EmbeddingProvider | None = None,
    ) -> None:
        self._sessions = sessions
        self._lineage = LineageGraphCache(sessions)
        self._sql = sql_reader
        self._pii_defaults: Mapping[str, Set[str]] = pii_defaults or {}
        self._knowledge = HybridSearch(embedder or LocalEmbeddingProvider())
        definitions = (
            _tool(
                "run_sql_readonly", "Run a guarded SQL query.", RunSqlInput, self.run_sql_readonly
            ),
            _tool("get_lineage", "Read a lineage neighborhood.", GetLineageInput, self.get_lineage),
            _tool(
                "get_profile_history",
                "Read profile values by tick.",
                GetProfileHistoryInput,
                self.get_profile_history,
            ),
            _tool(
                "get_check_results",
                "Read quality check outcomes by tick.",
                GetCheckResultsInput,
                self.get_check_results,
            ),
            _tool(
                "get_anomalies",
                "Read anomaly episodes linked to an incident.",
                GetAnomaliesInput,
                self.get_anomalies,
            ),
            _tool(
                "get_recent_changes",
                "Read deployed dbt commits and patches and observed schema changes since "
                "an inclusive timestamp with a time zone.",
                GetRecentChangesInput,
                self.get_recent_changes,
            ),
            _tool(
                "search_knowledge",
                "Search runbooks, data contracts, dbt documentation, and postmortems "
                "using hybrid full-text and vector search.",
                SearchKnowledgeInput,
                self.search_knowledge,
            ),
        )
        self._tools = {tool.spec.name: tool for tool in definitions}

    @property
    def specs(self) -> tuple[ToolSpec, ...]:
        return tuple(tool.spec for tool in self._tools.values())

    def invoke(self, call: ToolCall) -> BaseModel:
        """Validate a requested tool call and return its typed output."""
        tool = self._tools.get(call.name)
        if tool is None:
            raise NotFoundError("agent tool not found")
        return tool.invoke(call.arguments)

    def result_message(self, call: ToolCall) -> LLMMessage:
        """Execute a tool call and prepare the result for the model conversation."""
        return untrusted_tool_result(call.id, self.invoke(call))

    def run_sql_readonly(self, request: RunSqlInput) -> RunSqlOutput:
        with self._sessions() as session:
            labels = masked_columns(session, self._lineage, self._pii_defaults)
        result = self._sql.query(request.query, masked_columns=labels)
        rows = _JSON_ROWS.validate_json(_WAREHOUSE_ROWS.dump_json(result.rows, fallback=str))
        return RunSqlOutput(
            columns=result.columns,
            rows=rows,
            truncated=result.truncated,
            elapsed_ms=result.elapsed_ms,
        )

    def get_lineage(self, request: GetLineageInput) -> GetLineageOutput:
        queries = LineageQueries(self._lineage.get())
        traverse = queries.upstream if request.direction == "up" else queries.downstream
        graph = traverse(request.node_id, request.depth)
        return GetLineageOutput(
            version=graph.version,
            nodes=tuple(LineageNodeOutput.model_validate(node) for node in graph.nodes),
            edges=tuple(LineageEdgeOutput.model_validate(edge) for edge in graph.edges),
        )

    def get_profile_history(self, request: GetProfileHistoryInput) -> GetProfileHistoryOutput:
        column = request.column
        with self._sessions() as session:
            dataset_id = _dataset_id(session, request.dataset)
            points = ProfileRepository(session).series_by_ticks(
                dataset_id, column, request.metric, request.window_ticks
            )
            labels = masked_columns(session, self._lineage, self._pii_defaults) if column else {}
            if column is not None and column.lower() in labels.get(request.dataset, set()):
                return GetProfileHistoryOutput(tuple((tick, None) for tick, _ in points))
        return GetProfileHistoryOutput(tuple(points))

    def get_check_results(self, request: GetCheckResultsInput) -> GetCheckResultsOutput:
        with self._sessions() as session:
            dataset_id = _dataset_id(session, request.dataset)
            rows = session.execute(
                select(
                    CheckResult.id,
                    CheckResult.rule_id,
                    QualityRule.rule_key,
                    QualityRule.rule_type,
                    Dataset.node_id.label("dataset"),
                    CheckResult.pipeline_run_id,
                    CheckResult.incident_id,
                    PipelineRun.tick,
                    CheckResult.status,
                    CheckResult.severity,
                    CheckResult.observed_value,
                )
                .select_from(CheckResult)
                .join(Dataset, CheckResult.dataset_id == Dataset.id)
                .join(PipelineRun, CheckResult.pipeline_run_id == PipelineRun.id)
                .join(QualityRule, CheckResult.rule_id == QualityRule.id)
                .where(CheckResult.dataset_id == dataset_id, PipelineRun.tick >= request.since_tick)
                .order_by(PipelineRun.tick, CheckResult.id)
            )
            return GetCheckResultsOutput(
                tuple(CheckResultOutput.model_validate(row) for row in rows)
            )

    def get_recent_changes(self, request: GetRecentChangesInput) -> GetRecentChangesOutput:
        with self._sessions() as session:
            dataset_id = _dataset_id(session, request.dataset)
            return get_recent_changes(session, dataset_id, request)

    def get_anomalies(self, request: GetAnomaliesInput) -> GetAnomaliesOutput:
        with self._sessions() as session:
            if (
                session.scalar(select(Incident.id).where(Incident.id == request.incident_id))
                is None
            ):
                raise NotFoundError("incident not found")
            rows = session.execute(
                select(
                    Anomaly.id,
                    Anomaly.incident_id,
                    Dataset.node_id.label("dataset"),
                    Anomaly.column_name,
                    Anomaly.kind,
                    Anomaly.detector,
                    Anomaly.severity,
                    Anomaly.status,
                    Anomaly.score,
                    Anomaly.threshold,
                    Anomaly.first_run_id,
                    Anomaly.last_run_id,
                    Anomaly.last_seen_tick,
                    Anomaly.occurrences,
                )
                .select_from(Anomaly)
                .join(Dataset, Anomaly.dataset_id == Dataset.id)
                .where(Anomaly.incident_id == request.incident_id)
                .order_by(Anomaly.created_at, Anomaly.id)
            )
            return GetAnomaliesOutput(tuple(AnomalyOutput.model_validate(row) for row in rows))

    def search_knowledge(self, request: SearchKnowledgeInput) -> SearchKnowledgeOutput:
        with self._sessions() as session:
            return search_knowledge(session, self._knowledge, request)

    def verify_citation(self, citation: Citation) -> bool:
        with self._sessions() as session:
            return citation_exists(session, citation)


def _dataset_id(session: Session, dataset: str) -> UUID:
    key = session.scalar(select(Dataset.id).where(Dataset.node_id == dataset))
    if key is None:
        raise NotFoundError("dataset not found", context={"dataset": dataset})
    return key
