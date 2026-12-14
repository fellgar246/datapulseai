"""Smoke tests for the uv workspace layout."""

import ast
import importlib
import re
import tomllib
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]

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


def _workspace_members() -> list[Path]:
    root = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    members: list[Path] = []
    for pattern in root["tool"]["uv"]["workspace"]["members"]:
        members.extend(path for path in sorted(REPO_ROOT.glob(pattern)) if path.is_dir())
    return members


def _imported_workspace_modules(src: Path) -> set[str]:
    modules: set[str] = set()
    for path in src.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                names = [node.module]
            else:
                continue
            modules.update(n.split(".")[0] for n in names if n.startswith("datapulse_"))
    return modules


@pytest.mark.unit
@pytest.mark.parametrize("member", _workspace_members(), ids=lambda path: path.name)
def test_member_declares_every_workspace_package_it_imports(member: Path) -> None:
    # Images install one member with `uv sync --package`, so an import that is not
    # declared works in the full dev workspace but fails in the container.
    project = tomllib.loads((member / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    own_module = project["name"].replace("-", "_")
    declared = {
        re.split(r"[\s<>=!~;\[]", requirement, maxsplit=1)[0].replace("-", "_")
        for requirement in project.get("dependencies", [])
    }

    imported = _imported_workspace_modules(member / "src") - {own_module}

    assert imported <= declared, f"{project['name']} must declare {sorted(imported - declared)}"
