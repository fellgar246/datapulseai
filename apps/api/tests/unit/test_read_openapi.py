"""OpenAPI contracts for the console's metadata reads."""

from collections.abc import Callable

import pytest
from fastapi.testclient import TestClient

pytestmark = pytest.mark.unit


def test_read_openapi(client_for: Callable[..., TestClient]) -> None:
    response = client_for().get("/openapi.json")
    assert response.status_code == 200
    document = response.json()
    routes = {
        "/datasets": ({"layer"}, "DatasetRead"),
        "/datasets/{id}": (None, "DatasetDetail"),
        "/datasets/{id}/profiles": ({"column", "metric", "segment", "from", "to"}, "ProfileRead"),
        "/checks": ({"dataset", "status", "since"}, "CheckRead"),
        "/anomalies": ({"dataset", "kind", "since"}, "AnomalyRead"),
        "/incidents": ({"status", "severity"}, "IncidentRead"),
        "/incidents/{id}": (None, "IncidentDetail"),
        "/incidents/{id}/events": (set(), "IncidentEventRead"),
    }
    schemas = document["components"]["schemas"]
    for path, (filters, item_schema) in routes.items():
        operation = document["paths"]["/api/v1" + path]["get"]
        schema = operation["responses"]["200"]["content"]["application/json"]["schema"]["$ref"]
        query = {
            param["name"]: param
            for param in operation.get("parameters", [])
            if param["in"] == "query"
        }
        if filters is None:
            assert not query
            assert schema == f"#/components/schemas/{item_schema}"
            continue

        assert query.keys() == filters | {"cursor", "limit"}
        assert all(not param["required"] for param in query.values())
        limit = query["limit"]["schema"]
        assert (limit["minimum"], limit["maximum"], limit["default"]) == (1, 200, 50)
        page = schemas[schema.rsplit("/", 1)[-1]]["properties"]
        assert page.keys() == {"items", "next_cursor", "limit"}
        assert page["items"]["items"]["$ref"] == f"#/components/schemas/{item_schema}"

    assert schemas["DatasetDetail"]["properties"].keys() >= {"columns", "latest_profile", "health"}
    assert schemas["IncidentDetail"]["properties"].keys() >= {
        "checks",
        "anomalies",
        "hypothesis",
        "plans",
    }
