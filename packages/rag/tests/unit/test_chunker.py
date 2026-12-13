"""Unit tests for section-aware Markdown chunking."""

from datetime import UTC, datetime

import pytest

from datapulse_rag.chunker import chunk_markdown

pytestmark = pytest.mark.unit


def test_chunk_markdown_splits_by_heading_hierarchy_and_ignores_code_fences() -> None:
    published = datetime(2026, 1, 15, 12, 0, tzinfo=UTC)
    markdown = """# Schema Drift Runbook

Intro overview for schema drift incidents.

## Symptoms

Sudden NULL spike on numeric columns.

## Diagnosis

### SQL Checks

```sql
# This comment inside a fenced block is NOT a heading
SELECT count(*) FROM raw.orders WHERE amount IS NULL;
```

## Remediation

Update the staging model mapping and backfill.
"""
    chunks = chunk_markdown(markdown, doc_type="runbook", published_at=published)

    assert len(chunks) == 5
    assert [c.position for c in chunks] == [0, 1, 2, 3, 4]
    assert [c.heading_path for c in chunks] == [
        ("Schema Drift Runbook",),
        ("Schema Drift Runbook", "Symptoms"),
        ("Schema Drift Runbook", "Diagnosis"),
        ("Schema Drift Runbook", "Diagnosis", "SQL Checks"),
        ("Schema Drift Runbook", "Remediation"),
    ]
    for chunk in chunks:
        assert chunk.title == "Schema Drift Runbook"
        assert chunk.doc_type == "runbook"
        assert chunk.published_at == published
        assert len(chunk.content_hash) == 64

    assert "# This comment inside a fenced block" in chunks[3].content


def test_chunk_markdown_splits_long_sections_preserving_heading_path() -> None:
    p1 = "Order reconciliation compares staging orders against captured payments. " * 6
    p2 = "Currency normalization verifies USD and MXN exchange rates across partitions. " * 6
    p3 = "Schema checks ensure amount columns remain non-null after every dbt build. " * 6
    markdown = f"# Reconciliation\n\n## Details\n\n{p1}\n\n{p2}\n\n{p3}\n"
    chunks = chunk_markdown(markdown, max_chars=500, overlap_chars=50)

    detail_chunks = [c for c in chunks if c.heading_path == ("Reconciliation", "Details")]
    assert len(detail_chunks) >= 2
    assert all(len(c.content) <= 500 for c in detail_chunks)
    assert len({c.content_hash for c in detail_chunks}) == len(detail_chunks)


def test_chunk_markdown_handles_empty_input_and_invalid_bounds() -> None:
    assert chunk_markdown("   \n\n  ") == []

    with pytest.raises(ValueError, match="max_chars"):
        chunk_markdown("# Title", max_chars=0)
    with pytest.raises(ValueError, match="overlap_chars"):
        chunk_markdown("# Title", max_chars=100, overlap_chars=100)
