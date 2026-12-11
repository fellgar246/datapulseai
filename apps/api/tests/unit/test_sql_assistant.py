"""Unit tests for POST /api/v1/sql-assistant/ask OpenAPI and role contracts."""

from collections.abc import Callable

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from datapulse_agents.sql import SqlAssistantAnswer
from datapulse_agents.tools.models import RunSqlOutput
from datapulse_api.routers import sql_assistant
from datapulse_core.ids import new_id

pytestmark = pytest.mark.unit


class StubSqlAgent:
    def __init__(self, answer: SqlAssistantAnswer) -> None:
        self.answer = answer
        self.questions: list[str] = []

    def ask(self, question: str) -> SqlAssistantAnswer:
        self.questions.append(question)
        return self.answer


def test_sql_assistant_endpoint_is_documented_in_openapi(
    client_for: Callable[..., TestClient],
) -> None:
    response = client_for().get("/openapi.json")
    assert response.status_code == 200
    document = response.json()
    path = "/api/v1/sql-assistant/ask"
    assert path in document["paths"]
    assert "post" in document["paths"][path]


def test_sql_assistant_router_declares_engineer_role() -> None:
    deps = [
        dep.dependency.__name__
        for dep in sql_assistant.router.dependencies
        if dep.dependency is not None
    ]
    assert "require_engineer" in deps
    routes = [r for r in sql_assistant.router.routes if isinstance(r, APIRoute)]
    assert any(r.path == "/sql-assistant/ask" and "POST" in (r.methods or set()) for r in routes)


def test_sql_assistant_endpoint_returns_answer_and_validates_input(
    client_for: Callable[..., TestClient],
) -> None:
    answer = SqlAssistantAnswer(
        status="succeeded",
        question="Total orders?",
        sql="SELECT count(*) AS total FROM staging.stg_orders",
        result=RunSqlOutput(columns=("total",), rows=((42,),), truncated=False, elapsed_ms=1.5),
        explanation="Counts orders in staging.stg_orders.",
        selected_tables=("staging.stg_orders",),
        attempts=1,
        run_id=new_id(),
    )
    stub = StubSqlAgent(answer)
    client = client_for(sql_agent=stub)

    ok = client.post("/api/v1/sql-assistant/ask", json={"question": "Total orders?"})
    assert ok.status_code == 200
    body = ok.json()
    assert body["status"] == "succeeded"
    assert body["result"]["rows"] == [[42]]
    assert stub.questions == ["Total orders?"]

    bad = client.post("/api/v1/sql-assistant/ask", json={"question": ""})
    assert bad.status_code == 422
