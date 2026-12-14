import { fireEvent, render, screen } from "@testing-library/react";
import axe from "axe-core";
import { describe, expect, it, vi } from "vitest";

import {
  LineageExplorerView,
  type LineageGraphEdge,
  type LineageGraphNode,
} from "@/components/datapulse/lineage";
import { buildLineageGraphParams } from "@/lib/lineage";

const NODES: LineageGraphNode[] = [
  {
    nodeId: "source.orders",
    layer: "source",
    health: "critical",
    incidentId: "INC-12",
    columns: [{ name: "amount", dataType: "DOUBLE" }],
  },
  {
    nodeId: "raw.orders",
    layer: "raw",
    health: "warning",
    columns: [{ name: "amount", dataType: "DOUBLE" }],
  },
  {
    nodeId: "staging.stg_orders",
    layer: "staging",
    health: "warning",
    columns: [{ name: "amount", dataType: "DOUBLE" }],
  },
  {
    nodeId: "marts.daily_revenue",
    layer: "marts",
    health: "critical",
    columns: [{ name: "revenue", dataType: "DOUBLE" }],
  },
];

const EDGES: LineageGraphEdge[] = [
  { upstream: "source.orders", downstream: "raw.orders", origin: "openlineage" },
  { upstream: "raw.orders", downstream: "staging.stg_orders", origin: "dbt" },
  { upstream: "staging.stg_orders", downstream: "marts.daily_revenue", origin: "dbt" },
];

describe("LineageExplorerView (UI-LIN-01 to UI-LIN-07)", () => {
  it("renders layered DAG, toggles column level, blast radius, list view, and passes axe-core", async () => {
    const onLevelChange = vi.fn();
    const onViewModeChange = vi.fn();
    const { container, rerender } = render(
      <LineageExplorerView
        nodes={NODES}
        edges={EDGES}
        selectedNodeId="source.orders"
        level="column"
        viewMode="graph"
        blastRadiusMode
        depth={2}
        onSelectNode={vi.fn()}
        onLevelChange={onLevelChange}
        onViewModeChange={onViewModeChange}
        onToggleBlastRadius={vi.fn()}
        onExpandDepth={vi.fn()}
      />
    );

    expect(screen.getByText("Blast radius: 3 downstream")).toBeInTheDocument();
    expect(screen.getAllByText("amount").length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText("INC-12")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Table level" }));
    expect(onLevelChange).toHaveBeenCalledWith("table");

    fireEvent.click(screen.getByRole("button", { name: "List" }));
    expect(onViewModeChange).toHaveBeenCalledWith("list");

    // Alternative accessible list view (UI-LIN-07)
    rerender(
      <LineageExplorerView
        nodes={NODES}
        edges={EDGES}
        selectedNodeId="source.orders"
        level="table"
        viewMode="list"
        blastRadiusMode={false}
        depth={2}
        onSelectNode={vi.fn()}
        onLevelChange={onLevelChange}
        onViewModeChange={onViewModeChange}
        onToggleBlastRadius={vi.fn()}
        onExpandDepth={vi.fn()}
      />
    );
    expect(screen.getByRole("table")).toBeInTheDocument();

    const results = await axe.run(container, {
      rules: { "color-contrast": { enabled: false } },
    });
    expect(
      results.violations.filter((v) => v.impact === "serious" || v.impact === "critical")
    ).toEqual([]);
  });
});

describe("buildLineageGraphParams", () => {
  it("requests the whole graph without a depth when there is no root", () => {
    expect(buildLineageGraphParams(null, 2).toString()).toBe("");
  });

  it("sends the root and its depth together", () => {
    const params = buildLineageGraphParams("raw.orders", 3);
    expect(params.get("root")).toBe("raw.orders");
    expect(params.get("depth")).toBe("3");
  });
});
