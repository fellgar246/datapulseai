from dataclasses import replace

import pytest
from sqlalchemy.orm import Session

from datapulse_core.db.tables import Dataset, QualityRule
from datapulse_core.errors import ConfigurationError
from datapulse_core.interfaces import TableRef
from datapulse_core.testing.postgres import Database
from datapulse_quality.dbt_import import DbtRule, import_dbt_rules
from datapulse_quality.schema import NotNullRule

pytestmark = pytest.mark.integration


def test_import_versions_keep_registered_origins_and_enablement(migrated: Database) -> None:
    table = TableRef("staging", "dbt_registry_test")
    rule = NotNullRule(id="dbt:test.shopflow.registry", type="not_null", column="order_id")
    item = DbtRule(table, rule)
    engine = migrated.admin_engine()
    try:
        with Session(engine) as session:
            assert import_dbt_rules(session, [item]) == []

            dataset = Dataset(node_id=table.qualified, layer=table.schema, name=table.name)
            session.add(dataset)
            session.flush()
            contract = QualityRule(
                dataset_id=dataset.id,
                rule_key=f"{table.qualified}.contract",
                origin="contract",
                rule_type="contract",
                severity="high",
                definition={},
            )
            session.add(contract)
            session.flush()

            [initial] = import_dbt_rules(session, [item])
            initial.is_enabled = False
            changed = replace(item, rule=rule.model_copy(update={"severity": "high"}))
            [current] = import_dbt_rules(session, [changed])
            assert import_dbt_rules(session, [changed]) == [current]
            assert (initial.version, initial.severity) == (1, "medium")
            assert (current.version, current.severity, current.is_enabled) == (2, "high", False)
            assert current.origin == "dbt"

            conflicting = replace(item, rule=rule.model_copy(update={"id": contract.rule_key}))
            with pytest.raises(ConfigurationError, match="already registered elsewhere"):
                import_dbt_rules(session, [conflicting])
            assert contract.origin == "contract"
    finally:
        engine.dispose()
