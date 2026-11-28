"""Architecture tests: the import contracts in pyproject.toml hold and actually bite."""

import textwrap
from pathlib import Path

import pytest
from importlinter.cli import lint_imports

REPO_ROOT = Path(__file__).resolve().parents[2]

pytestmark = pytest.mark.unit


def test_project_import_contracts_are_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(REPO_ROOT)

    assert lint_imports(config_filename="pyproject.toml", no_cache=True, no_logo=True) == 0


@pytest.mark.parametrize(
    "forbidden_import",
    [
        "from datapulse_core.warehouse.duckdb import DuckDBWarehouse",
        "import datapulse_core.testing",
    ],
)
def test_a_domain_module_importing_an_adapter_breaks_the_contract(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, forbidden_import: str
) -> None:
    package = tmp_path / "fake_domain"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "rules.py").write_text(f"{forbidden_import}\n")
    config = tmp_path / "contracts.ini"
    config.write_text(
        textwrap.dedent(
            """
            [importlinter]
            root_packages =
                fake_domain
                datapulse_core

            [importlinter:contract:adapters]
            name = Domain code depends on interfaces, not on concrete adapters
            type = forbidden
            source_modules = fake_domain
            forbidden_modules =
                datapulse_core.warehouse
                datapulse_core.testing
            """
        )
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.chdir(tmp_path)

    assert lint_imports(config_filename=str(config), no_cache=True, no_logo=True) == 1
