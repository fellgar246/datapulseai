"""Typed inputs, catalog context, and answers for the SQL assistant agent."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from datapulse_agents.tools.models import RunSqlOutput

__all__ = [
    "CatalogColumn",
    "CatalogTable",
    "SqlAnswerProposal",
    "SqlAssistantAnswer",
    "SqlAssistantQuestion",
    "SqlOutcome",
]

type SqlOutcome = Literal["succeeded", "rejected"]


class CatalogColumn(BaseModel):
    """One column exposed to the SQL agent in its catalog prompt."""

    model_config = ConfigDict(from_attributes=True, frozen=True)

    name: str
    data_type: str
    is_nullable: bool = True
    is_pii: bool = False
    description: str | None = None


class CatalogTable(BaseModel):
    """One warehouse table and its columns selected for text-to-SQL context."""

    model_config = ConfigDict(frozen=True)

    node_id: str
    layer: Literal["raw", "staging", "marts"]
    name: str
    description: str | None = None
    tags: tuple[str, ...] = ()
    columns: tuple[CatalogColumn, ...] = ()


class SqlAssistantQuestion(BaseModel):
    """User natural-language question submitted to the SQL assistant."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    question: Annotated[str, Field(min_length=1, max_length=2000)]


class SqlAnswerProposal(BaseModel):
    """Structured tool output produced by the model on each text-to-SQL turn."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    sql: Annotated[str, Field(min_length=1)]
    explanation: Annotated[str, Field(min_length=1)]


class SqlAssistantAnswer(BaseModel):
    """Final response returned by the SQL assistant agent and API endpoint."""

    model_config = ConfigDict(frozen=True)

    status: SqlOutcome
    question: str
    sql: str | None = None
    result: RunSqlOutput | None = None
    explanation: str
    rejection_reason: str | None = None
    selected_tables: tuple[str, ...] = ()
    attempts: int = Field(ge=1, le=2)
    run_id: UUID
