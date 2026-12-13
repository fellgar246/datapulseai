"""Version definitions shared by the YAML runner and the dbt importer."""

from typing import Literal
from uuid import UUID

from sqlalchemy.orm import Session

from datapulse_core.db.tables import QualityRule
from datapulse_core.errors import ConfigurationError
from datapulse_quality.schema import Rule

type RuleOrigin = Literal["yaml", "dbt", "suggested"]


def stage_rule_version(
    session: Session,
    dataset_id: UUID,
    rule: Rule,
    latest: QualityRule | None,
    *,
    origin: RuleOrigin,
) -> QualityRule:
    """Reuse an identical version or stage a new one while preserving enablement."""
    definition = rule.model_dump(mode="json")
    if latest is not None:
        if latest.origin != origin or latest.dataset_id != dataset_id:
            label = "YAML" if origin == "yaml" else origin
            raise ConfigurationError(f"{label} rule ID {rule.id!r} is already registered elsewhere")
        if latest.definition == definition:
            return latest
    registered = QualityRule(
        dataset_id=dataset_id,
        rule_key=rule.id,
        version=latest.version + 1 if latest is not None else 1,
        origin=origin,
        rule_type=rule.type,
        severity=rule.severity,
        definition=definition,
        is_enabled=latest.is_enabled if latest is not None else True,
    )
    session.add(registered)
    return registered
