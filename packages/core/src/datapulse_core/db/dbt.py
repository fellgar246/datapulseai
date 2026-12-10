"""Git provenance stored with completed dbt model runs."""

from pydantic import AwareDatetime, BaseModel

DBT_MODEL_REVISION = "dbt_model_revision"


class DbtCommit(BaseModel):
    sha: str
    committed_at: AwareDatetime
    subject: str
    model_path: str
    diff: str


class DbtModelRevision(BaseModel):
    model_path: str
    digest: str
    commit: DbtCommit | None = None
