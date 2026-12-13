"""Load and index dbt model/source documentation and the initial knowledge corpus."""

from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import yaml
from sqlalchemy.orm import Session

from datapulse_rag.indexer import DocumentIndexer, DocumentInput, IndexResult

__all__ = [
    "index_dbt_docs",
    "index_initial_corpus",
    "load_dbt_doc_inputs",
]


def load_dbt_doc_inputs(dbt_project_dir: Path) -> list[DocumentInput]:
    """Parse dbt `models/` YAML files into Markdown `DocumentInput` items."""
    models_dir = dbt_project_dir / "models"
    if not models_dir.is_dir():
        return []

    yaml_files = sorted(
        path
        for path in models_dir.rglob("*")
        if path.is_file() and path.suffix.lower() in {".yml", ".yaml"}
    )

    inputs: list[DocumentInput] = []
    seen_paths: set[str] = set()
    for yaml_path in yaml_files:
        raw = yaml.safe_load(yaml_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            continue
        parsed = cast(dict[str, Any], raw)
        mtime = datetime.fromtimestamp(yaml_path.stat().st_mtime, tz=UTC)
        default_schema = yaml_path.parent.name

        for model in _dict_list(parsed.get("models")):
            doc = _model_to_document(model, default_schema=default_schema, published_at=mtime)
            if doc is not None and doc.source_path not in seen_paths:
                seen_paths.add(doc.source_path)
                inputs.append(doc)

        for source in _dict_list(parsed.get("sources")):
            source_schema = str(source.get("schema") or source.get("name") or default_schema)
            source_desc = str(source.get("description") or "").strip()
            for table in _dict_list(source.get("tables")):
                doc = _source_table_to_document(
                    table,
                    schema=source_schema,
                    source_description=source_desc,
                    published_at=mtime,
                )
                if doc is not None and doc.source_path not in seen_paths:
                    seen_paths.add(doc.source_path)
                    inputs.append(doc)

    inputs.sort(key=lambda item: item.source_path)
    return inputs


def index_dbt_docs(
    session: Session,
    indexer: DocumentIndexer,
    dbt_project_dir: Path,
) -> list[IndexResult]:
    """Index all dbt model and source documentation under `dbt_project_dir`."""
    return [indexer.index_document(session, doc) for doc in load_dbt_doc_inputs(dbt_project_dir)]


def index_initial_corpus(
    session: Session,
    indexer: DocumentIndexer,
    *,
    knowledge_dir: Path,
    dbt_project_dir: Path,
) -> list[IndexResult]:
    """Index runbooks, data contracts, and dbt docs into the knowledge base."""
    results: list[IndexResult] = []
    runbooks_dir = knowledge_dir / "runbooks"
    if runbooks_dir.is_dir():
        results.extend(
            indexer.index_directory(
                session, runbooks_dir, doc_type="runbook", base_dir=knowledge_dir.parent
            )
        )

    contracts_dir = knowledge_dir / "contracts"
    if contracts_dir.is_dir():
        for md_file in sorted(contracts_dir.rglob("*.md")):
            if not md_file.is_file():
                continue
            rel_path = md_file.relative_to(knowledge_dir.parent).as_posix()
            mtime = datetime.fromtimestamp(md_file.stat().st_mtime, tz=UTC)
            results.append(
                indexer.index_document(
                    session,
                    DocumentInput(
                        source_path=rel_path,
                        content=md_file.read_text(encoding="utf-8"),
                        doc_type="contract",
                        dataset_node_id=f"raw.{md_file.stem}",
                        published_at=mtime,
                    ),
                )
            )

    results.extend(index_dbt_docs(session, indexer, dbt_project_dir))
    return results


def _dict_list(value: object) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    items = cast(list[object], value)
    return [cast(dict[str, Any], item) for item in items if isinstance(item, dict)]


def _format_tests(raw_tests: object) -> list[str]:
    if not isinstance(raw_tests, list):
        return []
    entries = cast(list[object], raw_tests)
    labels: list[str] = []
    for entry in entries:
        if isinstance(entry, str):
            labels.append(entry)
        elif isinstance(entry, dict):
            mapping = cast(Mapping[str, Any], entry)
            for test_name, cfg in mapping.items():
                if isinstance(cfg, dict) and "name" in cfg:
                    labels.append(f"{test_name} ({cfg['name']})")
                else:
                    labels.append(str(test_name))
    return labels


def _model_to_document(
    model: Mapping[str, Any],
    *,
    default_schema: str,
    published_at: datetime,
) -> DocumentInput | None:
    name = str(model.get("name") or "").strip()
    if not name:
        return None
    config = model.get("config")
    meta: Mapping[str, Any] = {}
    schema = default_schema
    if isinstance(config, dict):
        cfg = cast(Mapping[str, Any], config)
        if cfg.get("schema"):
            schema = str(cfg["schema"])
        if isinstance(cfg.get("meta"), dict):
            meta = cast(Mapping[str, Any], cfg["meta"])

    node_id = f"{schema}.{name}"
    description = str(model.get("description") or "").strip()
    model_tests = _format_tests(model.get("data_tests") or model.get("tests"))
    columns = _dict_list(model.get("columns"))

    lines = [f"# {node_id}", "", "## Overview", ""]
    lines.append(description or f"dbt model `{node_id}`.")
    if meta:
        meta_bits = [f"`{k}`: {v}" for k, v in sorted(meta.items())]
        lines.extend(["", "Metadata: " + ", ".join(meta_bits) + "."])
    if model_tests:
        lines.extend(["", "Model tests: " + ", ".join(f"`{t}`" for t in model_tests) + "."])

    if columns:
        lines.extend(["", "## Columns", ""])
        for col in columns:
            col_name = str(col.get("name") or "").strip()
            if not col_name:
                continue
            col_desc = str(col.get("description") or "").strip()
            col_tests = _format_tests(col.get("data_tests") or col.get("tests"))
            detail = col_desc or "No description."
            if col_tests:
                detail += " Tests: " + ", ".join(f"`{t}`" for t in col_tests) + "."
            lines.append(f"- `{col_name}`: {detail}")

    return DocumentInput(
        source_path=f"dbt/{node_id}.md",
        title=f"dbt model {node_id}",
        content="\n".join(lines) + "\n",
        doc_type="dbt_doc",
        dataset_node_id=node_id,
        published_at=published_at,
        details={"kind": "model", "schema": schema, "name": name},
    )


def _source_table_to_document(
    table: Mapping[str, Any],
    *,
    schema: str,
    source_description: str,
    published_at: datetime,
) -> DocumentInput | None:
    name = str(table.get("name") or "").strip()
    if not name:
        return None
    node_id = f"{schema}.{name}"
    description = str(table.get("description") or "").strip()
    columns = _dict_list(table.get("columns"))

    lines = [f"# {node_id}", "", "## Overview", ""]
    lines.append(description or f"dbt source `{node_id}`.")
    if source_description:
        lines.extend(["", f"Source group: {source_description}"])

    if columns:
        lines.extend(["", "## Columns", ""])
        for col in columns:
            col_name = str(col.get("name") or "").strip()
            if not col_name:
                continue
            col_desc = str(col.get("description") or "").strip() or "No description."
            lines.append(f"- `{col_name}`: {col_desc}")

    return DocumentInput(
        source_path=f"dbt/{node_id}.md",
        title=f"dbt source {node_id}",
        content="\n".join(lines) + "\n",
        doc_type="dbt_doc",
        dataset_node_id=node_id,
        published_at=published_at,
        details={"kind": "source", "schema": schema, "name": name},
    )
