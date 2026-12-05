"""Convert dbt generic tests into versioned quality rules."""

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from pydantic import BaseModel, Field, TypeAdapter, ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from sqlglot import exp, parse_one
from sqlglot.errors import SqlglotError

from datapulse_core.db.tables import Dataset, QualityRule
from datapulse_core.errors import InvalidInputError
from datapulse_core.interfaces import TableRef, validate_identifier
from datapulse_quality.registry import stage_rule_version
from datapulse_quality.schema import Rule

_GENERIC_TESTS = {
    "not_null": "not_null",
    "unique": "unique",
    "accepted_values": "accepted_values",
    "relationships": "referential",
}
_RULE = TypeAdapter(Rule)


class _TestMetadata(BaseModel):
    name: str
    namespace: str | None = None
    kwargs: dict[str, object]


class _Dependencies(BaseModel):
    nodes: list[str] = Field(default_factory=list[str])


class _Node(BaseModel):
    resource_type: str
    name: str
    schema_name: str | None = Field(default=None, alias="schema")
    alias: str | None = None
    identifier: str | None = None
    attached_node: str | None = None
    column_name: str | None = None
    test_metadata: _TestMetadata | None = None
    depends_on: _Dependencies = Field(default_factory=_Dependencies)
    config: dict[str, object] = Field(default_factory=dict[str, object])


class _Manifest(BaseModel):
    nodes: dict[str, _Node]
    sources: dict[str, _Node] = Field(default_factory=dict[str, _Node])


@dataclass(frozen=True, slots=True)
class DbtRule:
    dataset: TableRef
    rule: Rule


def load_dbt_rules(path: str | Path) -> list[DbtRule]:
    """Convert representable built-in tests from the manifest in stable ID order."""
    try:
        manifest = _Manifest.model_validate_json(Path(path).read_bytes())
    except (OSError, ValidationError) as exc:
        raise InvalidInputError(f"cannot load dbt manifest {path}") from exc
    relations = {
        uid: table
        for uid, node in (manifest.nodes | manifest.sources).items()
        if (table := _physical_table(node)) is not None
    }
    return [
        rule
        for uid, node in sorted(manifest.nodes.items())
        if (rule := _convert(uid, node, relations)) is not None
    ]


def import_dbt_rules(session: Session, rules: Sequence[DbtRule]) -> list[QualityRule]:
    """Register imported rules for known datasets within the caller's transaction."""
    if not rules:
        return []
    dataset_ids = dict(
        session.execute(
            select(Dataset.node_id, Dataset.id).where(
                Dataset.node_id.in_({item.dataset.qualified for item in rules})
            )
        ).all()
    )
    selected = [item for item in rules if item.dataset.qualified in dataset_ids]
    if not selected:
        return []

    # Dagster resources can import the same manifest in overlapping transactions.
    session.execute(
        select(func.pg_advisory_xact_lock(func.hashtextextended("datapulse.dbt_rules", 0)))
    )
    latest: dict[str, QualityRule] = {}
    for stored in session.scalars(
        select(QualityRule)
        .where(QualityRule.rule_key.in_({item.rule.id for item in selected}))
        .order_by(QualityRule.rule_key, QualityRule.version.desc())
    ):
        latest.setdefault(stored.rule_key, stored)
    registered = [
        stage_rule_version(
            session,
            dataset_ids[item.dataset.qualified],
            item.rule,
            latest.get(item.rule.id),
            origin="dbt",
        )
        for item in selected
    ]
    session.flush()
    return registered


def _physical_table(node: _Node) -> TableRef | None:
    if node.schema_name is None or node.config.get("materialized") == "ephemeral":
        return None
    try:
        if node.resource_type == "source":
            return TableRef(node.schema_name, node.identifier or node.name)
        if node.resource_type in {"model", "seed", "snapshot"}:
            return TableRef(node.schema_name, node.alias or node.name)
    except ValueError:
        return None
    return None


def _convert(uid: str, node: _Node, relations: dict[str, TableRef]) -> DbtRule | None:
    metadata = node.test_metadata
    if (
        node.resource_type != "test"
        or metadata is None
        or metadata.name not in _GENERIC_TESTS
        or metadata.namespace not in (None, "dbt")
        or not _standard_config(node.config)
    ):
        return None
    dependencies = [key for key in node.depends_on.nodes if key in relations]
    attached = node.attached_node or (dependencies[0] if len(dependencies) == 1 else None)
    if attached is None or attached not in relations:
        return None

    arguments = metadata.kwargs
    key = _key(arguments.get("column_name", node.column_name), composite=metadata.name == "unique")
    if key is None:
        return None
    definition: dict[str, object] = {
        "id": f"dbt:{uid}",
        "type": _GENERIC_TESTS[metadata.name],
        "column": key,
        "severity": "medium" if str(node.config.get("severity", "")).upper() == "WARN" else "high",
    }
    if metadata.name == "accepted_values":
        configured_values: object = arguments.get("values")
        if not isinstance(configured_values, list) or not configured_values:
            return None
        values = cast(list[object], configured_values)
        if not all(isinstance(value, (str, bool, int, float)) for value in values):
            return None
        if arguments.get("quote", True):
            definition["values"] = [str(value) for value in values]
        elif all(isinstance(value, (bool, int, float)) for value in values):
            definition["values"] = values
        else:
            return None
    elif metadata.name == "relationships":
        reference = _reference(arguments, attached, node.depends_on.nodes, relations)
        if reference is None:
            return None
        definition["ref"] = reference

    try:
        return DbtRule(relations[attached], _RULE.validate_python(definition))
    except ValidationError:
        return None


def _standard_config(config: dict[str, object]) -> bool:
    return (
        config.get("enabled", True) is True
        and not config.get("where")
        and config.get("limit") is None
        and config.get("fail_calc", "count(*)") == "count(*)"
        and config.get("error_if", "!= 0") == "!= 0"
        and config.get("warn_if", "!= 0") == "!= 0"
    )


def _key(value: object, *, composite: bool = False) -> str | list[str] | None:
    if not isinstance(value, str):
        return None
    try:
        expression = parse_one(value, read="duckdb")
        if composite and isinstance(expression, exp.Anonymous) and expression.name.lower() == "row":
            return [_plain_column(column) for column in expression.expressions] or None
        return _plain_column(expression)
    except (SqlglotError, ValueError):
        return None


def _plain_column(expression: exp.Expr) -> str:
    if (
        not isinstance(expression, exp.Column)
        or expression.table
        or not isinstance(expression.this, exp.Identifier)
    ):
        raise ValueError("expected a plain column")
    return validate_identifier(expression.name, "column")


def _reference(
    arguments: dict[str, object],
    attached: str,
    dependencies: list[str],
    relations: dict[str, TableRef],
) -> str | None:
    field = _key(arguments.get("field"))
    to = arguments.get("to")
    if not isinstance(field, str) or not isinstance(to, str):
        return None
    if to.lstrip().startswith(("ref(", "source(")):
        targets = [dep for dep in dependencies if dep != attached]
        if len(targets) > 1:
            return None
        table = relations.get(targets[0] if targets else attached)
        if table is None:
            return None
    else:
        try:
            table = TableRef.parse(to.strip())
        except ValueError:
            return None
    return f"{table.qualified}.{field}"
