"""FastAPI dependencies shared by the routers.

Resources are created once in the application lifespan and stored on `app.state`;
these helpers expose them to endpoints with precise types.
"""

from collections.abc import Generator
from typing import Annotated, cast

from fastapi import Depends, Request
from sqlalchemy.orm import Session, sessionmaker

from datapulse_api.health import HealthCheck
from datapulse_core.db.session import session_scope
from datapulse_core.interfaces import TaskQueue
from datapulse_core.settings import Settings

__all__ = [
    "DbSession",
    "HealthChecks",
    "SettingsDep",
    "TaskQueueDep",
    "get_health_checks",
    "get_session",
    "get_settings",
    "get_task_queue",
]


def get_settings(request: Request) -> Settings:
    """The configuration the application was created with."""
    return cast(Settings, request.app.state.settings)


def get_health_checks(request: Request) -> list[HealthCheck]:
    """The checks that decide readiness."""
    return cast(list[HealthCheck], request.app.state.health_checks)


def get_session(request: Request) -> Generator[Session]:
    """A metadata store session for one request: committed on success, rolled back on error."""
    factory = cast(sessionmaker[Session], request.app.state.session_factory)
    with session_scope(factory) as session:
        yield session


def get_task_queue(request: Request) -> TaskQueue:
    """The background task queue used for long-running work."""
    return cast(TaskQueue, request.app.state.task_queue)


SettingsDep = Annotated[Settings, Depends(get_settings)]
HealthChecks = Annotated[list[HealthCheck], Depends(get_health_checks)]
DbSession = Annotated[Session, Depends(get_session)]
TaskQueueDep = Annotated[TaskQueue, Depends(get_task_queue)]
