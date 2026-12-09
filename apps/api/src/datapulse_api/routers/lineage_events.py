"""Receive OpenLineage events authenticated with the pipeline service token."""

from hmac import compare_digest
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response, Security
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from datapulse_api.deps import SettingsDep, get_session
from datapulse_core.errors import DependencyUnavailableError
from datapulse_lineage.ingest.openlineage import RunEvent, import_run_event

router = APIRouter(prefix="/lineage", tags=["lineage"])
_bearer = HTTPBearer(scheme_name="OpenLineagePipeline", auto_error=False)


def require_pipeline_token(
    settings: SettingsDep,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Security(_bearer)],
) -> None:
    token = settings.openlineage_token
    if token is None or not token.get_secret_value():
        raise DependencyUnavailableError(
            "OpenLineage ingestion requires a configured pipeline token"
        )
    if credentials is None or not compare_digest(
        credentials.credentials.encode(), token.get_secret_value().encode()
    ):
        raise HTTPException(
            status_code=401,
            detail="Invalid pipeline credentials",
            headers={"WWW-Authenticate": "Bearer"},
        )


@router.post(
    "/events",
    status_code=204,
    response_class=Response,
    dependencies=[Depends(require_pipeline_token)],
)
def receive_run_event(
    event: RunEvent, session: Annotated[Session, Depends(get_session, scope="function")]
) -> None:
    """Apply the source-to-raw dependencies declared by a pipeline run."""
    import_run_event(session, event)
