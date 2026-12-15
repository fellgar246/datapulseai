"""Unit tests for sandboxed dry-run execution against DuckDB."""

from pathlib import Path

import pytest

from datapulse_core.errors import InvalidInputError
from datapulse_core.interfaces import PartitionSpec
from datapulse_core.models import RemediationPlanProposal
from datapulse_core.warehouse.duckdb import DuckDBWarehouse
from datapulse_executor.dry_run import run_sandbox_dry_run
from datapulse_quality.schema import RangeRule


def _seed_warehouse(path: Path) -> DuckDBWarehouse:
    wh = DuckDBWarehouse(path)
    wh.execute("CREATE SCHEMA IF NOT EXISTS raw")
    wh.execute("CREATE SCHEMA IF NOT EXISTS staging")
    wh.execute("CREATE SCHEMA IF NOT EXISTS marts")
    wh.execute("CREATE SCHEMA IF NOT EXISTS sandbox")
    wh.execute(
        """
        CREATE TABLE marts.daily_revenue (
            day DATE,
            country VARCHAR,
            revenue DOUBLE
        )
        """
    )
    wh.execute(
        """
        INSERT INTO marts.daily_revenue VALUES
            ('2026-12-01', 'US', 12000.0),
            ('2026-12-02', 'US', 15000.0),
            ('2026-12-03', 'MX', 18000.0)
        """
    )
    wh.execute("CREATE TABLE raw.orders (order_id INTEGER, country VARCHAR, amount DOUBLE)")
    wh.execute(
        """
        INSERT INTO raw.orders VALUES
            (1, 'US', 100.0),
            (2, 'MX', 1735.0),
            (3, 'MX', 3470.0)
        """
    )
    return wh


def test_dry_run_clones_to_sandbox_fixes_checks_and_never_touches_production(
    tmp_path: Path,
) -> None:
    wh = _seed_warehouse(tmp_path / "wh.duckdb")
    try:
        before_prod = wh.query("SELECT * FROM marts.daily_revenue ORDER BY day").rows
        plan = RemediationPlanProposal(
            action="sql_patch",
            target_nodes=["marts.daily_revenue"],
            statements=["UPDATE marts.daily_revenue SET revenue = revenue / 100"],
            rollback=["UPDATE marts.daily_revenue SET revenue = revenue * 100"],
            risk="high",
            requires_approvers=2,
            rationale="Fix 100x revenue scaling shift.",
        )
        rule = RangeRule(
            id="marts.daily_revenue.revenue_range",
            type="range",
            column="revenue",
            min=0,
            max=500,
            severity="high",
        )

        summary = run_sandbox_dry_run(
            wh,
            plan,
            rules_by_table={"marts.daily_revenue": [rule]},
        )

        assert summary.passed is True
        assert summary.error is None
        assert summary.rows_affected == 3
        assert summary.failing_checks_before == 1
        assert summary.failing_checks_after == 0
        assert len(summary.sample_diff) == 1
        diff = summary.sample_diff[0]
        assert diff["table"] == "marts.daily_revenue"
        assert diff["sandbox_table"] == "sandbox.daily_revenue"
        assert diff["metrics_before"]["revenue"]["sum"] == 45000.0
        assert diff["metrics_after"]["revenue"]["sum"] == 450.0

        # Production table must be byte-for-byte identical.
        after_prod = wh.query("SELECT * FROM marts.daily_revenue ORDER BY day").rows
        assert after_prod == before_prod
        # Sandbox table holds the patched data.
        sandbox_rows = wh.query("SELECT revenue FROM sandbox.daily_revenue ORDER BY day").rows
        assert sandbox_rows == ((120.0,), (150.0,), (180.0,))
    finally:
        wh.close()


def test_dry_run_counts_removed_duplicate_rows(tmp_path: Path) -> None:
    wh = _seed_warehouse(tmp_path / "wh.duckdb")
    try:
        wh.execute("INSERT INTO raw.orders VALUES (2, 'MX', 1735.0), (2, 'MX', 1735.0)")
        plan = RemediationPlanProposal(
            action="sql_patch",
            target_nodes=["raw.orders"],
            statements=[
                "DELETE FROM raw.orders WHERE rowid NOT IN "
                "(SELECT MIN(rowid) FROM raw.orders GROUP BY order_id)"
            ],
            rollback=["INSERT INTO raw.orders VALUES (2, 'MX', 1735.0), (2, 'MX', 1735.0)"],
            risk="high",
            requires_approvers=2,
            rationale="Remove the duplicated order batch.",
        )

        summary = run_sandbox_dry_run(wh, plan)

        assert summary.passed is True
        assert summary.rows_affected == 2
        assert summary.sample_diff[0]["rows_before"] == 5
        assert summary.sample_diff[0]["rows_after"] == 3
    finally:
        wh.close()


def test_dry_run_rewrites_schema_qualified_columns_to_the_sandbox(tmp_path: Path) -> None:
    wh = _seed_warehouse(tmp_path / "wh.duckdb")
    try:
        wh.execute("INSERT INTO raw.orders VALUES (2, 'MX', 1735.0)")
        before_raw = wh.query("SELECT * FROM raw.orders ORDER BY order_id").rows
        # The statement gpt-5.4-mini proposed for duplicate ingestion in the live demo.
        plan = RemediationPlanProposal(
            action="sql_patch",
            target_nodes=["raw.orders"],
            statements=[
                "DELETE FROM raw.orders USING (SELECT MIN(rowid) AS keep_rowid, order_id "
                "FROM raw.orders GROUP BY order_id HAVING COUNT(*) > 1) AS dups "
                "WHERE raw.orders.order_id = dups.order_id AND raw.orders.rowid <> dups.keep_rowid;"
            ],
            rollback=["INSERT INTO raw.orders VALUES (2, 'MX', 1735.0)"],
            risk="high",
            requires_approvers=2,
            rationale="Remove the duplicated order.",
        )

        summary = run_sandbox_dry_run(wh, plan)

        assert summary.error is None
        assert summary.passed is True
        assert summary.rows_affected == 1
        assert wh.query("SELECT * FROM raw.orders ORDER BY order_id").rows == before_raw
    finally:
        wh.close()


def test_dry_run_supports_partition_clone_and_leaves_raw_untouched(tmp_path: Path) -> None:
    wh = _seed_warehouse(tmp_path / "wh.duckdb")
    try:
        before_raw = wh.query("SELECT * FROM raw.orders ORDER BY order_id").rows
        plan = RemediationPlanProposal(
            action="backfill",
            target_nodes=["raw.orders"],
            statements=["UPDATE raw.orders SET amount = amount / 17.35 WHERE country = 'MX'"],
            rollback=["UPDATE raw.orders SET amount = amount * 17.35 WHERE country = 'MX'"],
            risk="high",
            requires_approvers=2,
            rationale="Convert MXN amounts back to USD.",
        )

        summary = run_sandbox_dry_run(wh, plan, partition=PartitionSpec({"country": "MX"}))

        assert summary.passed is True
        assert summary.rows_affected == 2
        assert wh.query("SELECT * FROM raw.orders ORDER BY order_id").rows == before_raw
        assert wh.query("SELECT COUNT(*) FROM sandbox.orders").rows == ((2,),)
    finally:
        wh.close()


def test_dry_run_blocks_mutations_outside_sandbox_and_rejects_protected_schema(
    tmp_path: Path,
) -> None:
    wh = _seed_warehouse(tmp_path / "wh.duckdb")
    try:
        before_raw = wh.query("SELECT * FROM raw.orders ORDER BY order_id").rows
        escape_plan = RemediationPlanProposal(
            action="sql_patch",
            target_nodes=["marts.daily_revenue"],
            statements=["DELETE FROM raw.orders"],
            rollback=["INSERT INTO raw.orders SELECT * FROM sandbox.orders"],
            risk="high",
            requires_approvers=2,
            rationale="Attempt to mutate an uncloned production table.",
        )

        summary = run_sandbox_dry_run(wh, escape_plan)
        assert summary.passed is False
        assert summary.error is not None
        assert "raw" in summary.error
        assert wh.query("SELECT * FROM raw.orders ORDER BY order_id").rows == before_raw

        with pytest.raises(InvalidInputError, match="sandbox"):
            run_sandbox_dry_run(wh, escape_plan, sandbox_schema="marts")
    finally:
        wh.close()


def test_dry_run_reports_failed_when_checks_still_fail_after_patch(tmp_path: Path) -> None:
    wh = _seed_warehouse(tmp_path / "wh.duckdb")
    try:
        plan = RemediationPlanProposal(
            action="sql_patch",
            target_nodes=["marts.daily_revenue"],
            statements=["UPDATE marts.daily_revenue SET revenue = revenue / 2"],
            rollback=["UPDATE marts.daily_revenue SET revenue = revenue * 2"],
            risk="high",
            requires_approvers=2,
            rationale="Insufficient scaling fix.",
        )
        rule = RangeRule(
            id="marts.daily_revenue.revenue_range",
            type="range",
            column="revenue",
            min=0,
            max=500,
            severity="high",
        )

        summary = run_sandbox_dry_run(wh, plan, rules_by_table={"marts.daily_revenue": [rule]})
        assert summary.passed is False
        assert summary.failing_checks_before == 1
        assert summary.failing_checks_after == 1
    finally:
        wh.close()


def test_dry_run_handles_operational_non_sql_plan(tmp_path: Path) -> None:
    wh = _seed_warehouse(tmp_path / "wh.duckdb")
    try:
        plan = RemediationPlanProposal(
            action="notify_owner",
            target_nodes=["marts.daily_revenue"],
            statements=["NOTIFY payments-team: upstream feed delayed"],
            rollback=["CLOSE notification ticket"],
            risk="low",
            requires_approvers=1,
            rationale="Alert upstream owner.",
        )

        summary = run_sandbox_dry_run(wh, plan)
        assert summary.passed is True
        assert summary.rows_affected == 0
        assert any("operational_statement" in entry for entry in summary.sample_diff)
    finally:
        wh.close()
