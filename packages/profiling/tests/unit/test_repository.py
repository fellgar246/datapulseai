import pytest
from sqlalchemy.orm import Session

from datapulse_core.db.tables import PipelineRun
from datapulse_profiling.profiler import TableProfile
from datapulse_profiling.repository import ProfileRepository


@pytest.mark.unit
def test_repository_requires_a_finished_run() -> None:
    with Session() as session:
        repository = ProfileRepository(session)
        with pytest.raises(ValueError, match="requires a finished run"):
            repository.add(PipelineRun(status="started"), TableProfile(0, None))
        assert not session.new
