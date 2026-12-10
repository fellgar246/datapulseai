"""Read deployed dbt revisions and observed schema changes for a dataset."""

from uuid import UUID

from pydantic import AwareDatetime, BaseModel
from sqlalchemy import and_, case, func, select
from sqlalchemy.orm import Session

from datapulse_agents.tools.models import DatasetId, Tick, ToolInput
from datapulse_core.db.dbt import DBT_MODEL_REVISION, DbtCommit, DbtModelRevision
from datapulse_core.db.tables import PipelineRun
from datapulse_profiling.schema_diff import SchemaChange


class GetRecentChangesInput(ToolInput):
    dataset: DatasetId
    since: AwareDatetime


class _RunChange(BaseModel):
    pipeline_run_id: UUID
    finished_at: AwareDatetime
    tick: Tick | None


class SchemaDiffOutput(_RunChange):
    baseline_run_id: UUID
    changes: tuple[SchemaChange, ...]


class DeploymentOutput(_RunChange):
    model_path: str
    digest: str
    commit_sha: str | None


class GetRecentChangesOutput(BaseModel):
    dataset: DatasetId
    commits: tuple[DbtCommit, ...]
    schema_diffs: tuple[SchemaDiffOutput, ...]
    deploys: tuple[DeploymentOutput, ...]


def get_recent_changes(
    session: Session, dataset_id: UUID, request: GetRecentChangesInput
) -> GetRecentChangesOutput:
    revision = PipelineRun.details[DBT_MODEL_REVISION]
    model_version = func.jsonb_build_array(revision["model_path"], revision["digest"])
    # Compare against the previous deployment even if it finished before the requested window.
    runs = (
        select(
            PipelineRun.id,
            PipelineRun.finished_at,
            PipelineRun.tick,
            revision.label("revision"),
            model_version.label("model_version"),
            func.lag(model_version)
            .over(order_by=(PipelineRun.finished_at, PipelineRun.id))
            .label("previous_version"),
            PipelineRun.details["schema_baseline_run_id"].as_string().label("baseline_run_id"),
            PipelineRun.details["schema_diff"].label("schema_diff"),
        )
        .where(
            PipelineRun.dataset_id == dataset_id,
            PipelineRun.status == "succeeded",
            PipelineRun.finished_at.is_not(None),
        )
        .subquery()
    )
    deployed = and_(
        runs.c.revision.is_not(None),
        runs.c.model_version.is_distinct_from(runs.c.previous_version),
    )
    rows = session.execute(
        select(
            runs.c.id,
            runs.c.finished_at,
            runs.c.tick,
            case((deployed, runs.c.revision)),
            runs.c.baseline_run_id,
            runs.c.schema_diff,
        )
        .where(runs.c.finished_at >= request.since, deployed | (runs.c.schema_diff != []))
        .order_by(runs.c.finished_at.desc(), runs.c.id.desc())
    )

    commits: dict[str, DbtCommit] = {}
    schema_diffs: list[SchemaDiffOutput] = []
    deploys: list[DeploymentOutput] = []
    for run_id, finished_at, tick, model_revision, baseline_run_id, schema_diff in rows:
        if model_revision is not None:
            model = DbtModelRevision.model_validate(model_revision)
            commit = model.commit
            if commit is not None:
                commits.setdefault(commit.sha, commit)
            deploys.append(
                DeploymentOutput(
                    pipeline_run_id=run_id,
                    finished_at=finished_at,
                    tick=tick,
                    model_path=model.model_path,
                    digest=model.digest,
                    commit_sha=commit.sha if commit is not None else None,
                )
            )
        if schema_diff and baseline_run_id is not None:
            schema_diffs.append(
                SchemaDiffOutput(
                    pipeline_run_id=run_id,
                    finished_at=finished_at,
                    tick=tick,
                    baseline_run_id=UUID(baseline_run_id),
                    changes=schema_diff,
                )
            )
    return GetRecentChangesOutput(
        dataset=request.dataset,
        commits=tuple(commits.values()),
        schema_diffs=tuple(schema_diffs),
        deploys=tuple(deploys),
    )
