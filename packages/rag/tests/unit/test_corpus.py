"""Unit tests for the 7 initial runbooks and dbt_docs Markdown loader."""

from pathlib import Path

import pytest

from datapulse_core.models import RootCauseCategory, literal_values
from datapulse_rag.chunker import chunk_markdown
from datapulse_rag.sources.dbt_docs import load_dbt_doc_inputs

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[4]


def test_all_seven_root_cause_runbooks_exist_with_required_sections() -> None:
    runbooks_dir = ROOT / "knowledge" / "runbooks"
    expected_categories = set(literal_values(RootCauseCategory))
    assert len(expected_categories) == 7

    found = {p.stem for p in runbooks_dir.glob("*.md")}
    assert found == expected_categories

    required_headings = {"Symptoms", "Diagnosis", "Remediation", "Prevention"}
    for category in sorted(expected_categories):
        text = (runbooks_dir / f"{category}.md").read_text(encoding="utf-8")
        chunks = chunk_markdown(text, doc_type="runbook")
        headings = {c.heading_path[-1] for c in chunks if len(c.heading_path) >= 2}
        assert required_headings.issubset(headings), f"{category}.md missing required sections"


def test_load_dbt_doc_inputs_extracts_all_shopflow_models_sources_and_columns() -> None:
    dbt_dir = ROOT / "pipelines" / "dbt_shopflow"
    docs = load_dbt_doc_inputs(dbt_dir)

    by_node = {doc.dataset_node_id: doc for doc in docs}
    expected_nodes = {
        "marts.daily_revenue",
        "marts.customer_ltv",
        "marts.product_performance",
        "staging.stg_orders",
        "staging.stg_customers",
        "staging.stg_payments",
        "staging.stg_products",
        "raw.orders",
        "raw.customers",
        "raw.payments",
        "raw.products",
    }
    assert set(by_node) == expected_nodes
    assert all(doc.doc_type == "dbt_doc" for doc in docs)

    daily_rev = by_node["marts.daily_revenue"]
    assert "Revenue from placed orders with a captured payment" in daily_rev.content
    assert "`order_count`" in daily_rev.content
    assert "`revenue`" in daily_rev.content
    assert "daily_revenue_grain_is_unique" in daily_rev.content

    stg_orders = by_node["staging.stg_orders"]
    assert "`customer_id`" in stg_orders.content
    assert "Upstream nulls are preserved" in stg_orders.content

    assert load_dbt_doc_inputs(ROOT / "nonexistent_dbt_dir") == []
