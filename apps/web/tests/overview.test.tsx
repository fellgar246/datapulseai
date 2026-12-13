import { fireEvent, render, screen } from "@testing-library/react";
import axe from "axe-core";
import { describe, expect, it, vi } from "vitest";

import {
  OverviewView,
  type DatasetHealthItem,
  type OverviewMetrics,
} from "@/components/datapulse/overview";

const SAMPLE_METRICS: OverviewMetrics = {
  healthyDatasets: 9,
  totalDatasets: 11,
  openIncidents: 2,
  proposedPlansCount: 1,
  escalatedIncidentsCount: 1,
  mttd: "1 m 24 s",
  mttr: "14 m",
  healthyDelta: "81.8% within SLA",
  openDelta: "1 awaiting review",
  mttdDelta: "Median detection lag",
  mttrDelta: "Across 4 resolved",
};

const SAMPLE_DATASETS: DatasetHealthItem[] = [
  {
    id: "ds-1",
    nodeId: "raw.products",
    layer: "raw",
    owner: "catalog-team",
    health: "healthy",
    slaSummary: "Freshness lag 4 m · SLA 15 m",
    signalSummary: "fresh 4 m",
    sparkline: [{ value: 1 }, { value: 1 }, { value: 1 }],
  },
  {
    id: "ds-2",
    nodeId: "marts.daily_revenue",
    layer: "marts",
    owner: "finance-data",
    health: "critical",
    slaSummary: "Freshness lag 42 m · SLA 15 m",
    signalSummary: "schema_change",
    sparkline: [{ value: 1 }, { value: 1 }, { value: 10, anomaly: true }],
    incidentId: "inc-uuid-12",
    incidentNumber: 12,
  },
  {
    id: "ds-3",
    nodeId: "staging.stg_orders",
    layer: "staging",
    owner: "commerce",
    health: "warning",
    slaSummary: "Freshness lag 18 m · SLA 15 m",
    signalSummary: "late_data",
    sparkline: [{ value: 1 }, { value: 1 }, { value: 4, anomaly: true }],
  },
];

describe("OverviewView (UI-OVR-01 to UI-OVR-04)", () => {
  it("shows Needs your attention strip, 4 KPIs, datasets sorted by severity, and triggers refresh", async () => {
    const onRefresh = vi.fn();
    const { container } = render(
      <OverviewView
        metrics={SAMPLE_METRICS}
        datasets={SAMPLE_DATASETS}
        loading={false}
        error={null}
        updatedAgo="1 min ago"
        timeRangeLabel="Last 24h"
        onRefresh={onRefresh}
      />
    );

    // UI-OVR-01: Needs your attention strip shown
    expect(screen.getByText(/Needs your attention/i)).toBeInTheDocument();
    expect(screen.getByText(/1 plan awaiting approval/i)).toBeInTheDocument();
    expect(screen.getByText(/1 escalated incident/i)).toBeInTheDocument();

    // UI-OVR-02: 4 KPI cards
    expect(screen.getByText("9 / 11")).toBeInTheDocument();
    expect(screen.getByText("1 m 24 s")).toBeInTheDocument();
    expect(screen.getByText("14 m")).toBeInTheDocument();

    // UI-OVR-03: Sorted critical -> warning -> healthy with INC-12 link
    const codes = Array.from(container.querySelectorAll("section code")).map(
      (el) => el.textContent
    );
    expect(codes.indexOf("marts.daily_revenue")).toBeLessThan(codes.indexOf("staging.stg_orders"));
    expect(codes.indexOf("staging.stg_orders")).toBeLessThan(codes.indexOf("raw.products"));
    expect(screen.getByRole("link", { name: /INC-12/ })).toHaveAttribute(
      "href",
      "/incidents/inc-uuid-12"
    );

    // UI-OVR-04: Refresh button updates KPIs without page reload
    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
    expect(onRefresh).toHaveBeenCalledTimes(1);

    // Accessibility check
    const results = await axe.run(container, {
      rules: { "color-contrast": { enabled: false } },
    });
    const blocking = results.violations.filter(
      (v) => v.impact === "serious" || v.impact === "critical"
    );
    expect(blocking).toEqual([]);
  });

  it("hides Needs your attention strip when there are no proposed plans or escalated incidents", () => {
    render(
      <OverviewView
        metrics={{
          ...SAMPLE_METRICS,
          proposedPlansCount: 0,
          escalatedIncidentsCount: 0,
        }}
        datasets={SAMPLE_DATASETS}
        loading={false}
        error={null}
        updatedAgo="just now"
        timeRangeLabel="Last 24h"
        onRefresh={vi.fn()}
      />
    );

    expect(screen.queryByText(/Needs your attention/i)).not.toBeInTheDocument();
  });
});
