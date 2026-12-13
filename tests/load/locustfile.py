"""Locust load test for DataPulse AI read endpoints (target: p95 < 300 ms at 20 users).

Run against a local stack:
    locust -f tests/load/locustfile.py --host=http://127.0.0.1:8000 -u 20 -r 5 -t 60s --headless
"""

from __future__ import annotations

import os
from typing import Any

try:
    from locust import HttpUser, between, task  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover - locust is an optional load-testing tool
    HttpUser = object  # type: ignore[assignment,misc]

    def between(_a: float, _b: float) -> Any:
        return None

    def task(weight: int = 1) -> Any:
        def _decorator(fn: Any) -> Any:
            return fn

        return _decorator


class ConsoleReadUser(HttpUser):  # type: ignore[misc]
    """Simulates 20 concurrent console viewers polling read endpoints."""

    wait_time = between(0.2, 0.8)

    def on_start(self) -> None:
        self._headers: dict[str, str] = {}
        email = os.environ.get("LOAD_TEST_EMAIL", "viewer@datapulse.local")
        password = os.environ.get("LOAD_TEST_PASSWORD", "viewer-demo-pass")
        resp = self.client.post(
            "/api/v1/auth/token",
            json={"email": email, "password": password},
            name="/api/v1/auth/token",
        )
        if resp.status_code == 200:
            token = resp.json()["access_token"]
            self._headers = {"Authorization": f"Bearer {token}"}

    @task(4)
    def list_datasets(self) -> None:
        self.client.get("/api/v1/datasets", headers=self._headers, name="/api/v1/datasets")

    @task(4)
    def list_incidents(self) -> None:
        self.client.get("/api/v1/incidents", headers=self._headers, name="/api/v1/incidents")

    @task(2)
    def list_checks(self) -> None:
        self.client.get("/api/v1/checks", headers=self._headers, name="/api/v1/checks")

    @task(2)
    def list_anomalies(self) -> None:
        self.client.get("/api/v1/anomalies", headers=self._headers, name="/api/v1/anomalies")

    @task(2)
    def get_lineage_graph(self) -> None:
        self.client.get(
            "/api/v1/lineage/graph?depth=2",
            headers=self._headers,
            name="/api/v1/lineage/graph",
        )
