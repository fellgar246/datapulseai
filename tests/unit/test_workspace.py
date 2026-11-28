"""Smoke tests for the uv workspace layout."""

import importlib

import pytest

WORKSPACE_MODULES = [
    "datapulse_core",
    "datapulse_simulator",
    "datapulse_ingestion",
    "datapulse_profiling",
    "datapulse_quality",
    "datapulse_anomaly",
    "datapulse_lineage",
    "datapulse_agents",
    "datapulse_rag",
    "datapulse_executor",
    "datapulse_api",
    "datapulse_worker",
]


@pytest.mark.unit
@pytest.mark.parametrize("module_name", WORKSPACE_MODULES)
def test_workspace_module_is_importable(module_name: str) -> None:
    module = importlib.import_module(module_name)

    assert module.__doc__, f"{module_name} should describe its purpose in a module docstring"
