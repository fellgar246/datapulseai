import { act, fireEvent, render, renderHook, screen } from "@testing-library/react";
import axe from "axe-core";
import { describe, expect, it, vi } from "vitest";

import {
  IncidentDetailView,
  IncidentListView,
  type IncidentRowItem,
} from "@/components/datapulse/incidents";
import {
  changesIncident,
  parseSseFrames,
  useRefetchOnIncidentChange,
  type IncidentStreamMessage,
} from "@/lib/api/use-incident-stream";

const ROWS: IncidentRowItem[] = [
  {
    id: "inc-1",
    number: 12,
    title: "Revenue spike in marts.daily_revenue",
    severity: "critical",
    status: "proposed",
    candidateRoot: "source.orders",
    duration: "14 m",
    openedAgo: "10:14",
  },
  {
    id: "inc-2",
    number: 11,
    title: "Late payments feed",
    severity: "high",
    status: "investigating",
    candidateRoot: "staging.stg_payments",
    duration: "28 m",
    openedAgo: "09:50",
  },
];

describe("SSE parser (useIncidentStream)", () => {
  it("parses complete SSE frames with id/event/data and keeps trailing partial frame", () => {
    const chunk = [
      "id: 42",
      "event: agent.step",
      'data: {"incident_id":"inc-1","ts":"2026-12-13T00:00:00Z","payload":{"step_type":"tool","name":"run_sql_readonly","latency_ms":180,"is_verified":true}}',
      "",
      "id: 43",
      "event: agent.step",
      'data: {"incident_id":"inc-1"',
    ].join("\n");

    const parsed = parseSseFrames(chunk);
    expect(parsed.events).toHaveLength(1);
    expect(parsed.events[0].id).toBe("42");
    expect(parsed.events[0].event).toBe("agent.step");
    expect(parsed.events[0].payload.name).toBe("run_sql_readonly");
    expect(parsed.remainder).toContain("id: 43");
  });
});

describe("IncidentListView (UI-INC-01 to UI-INC-05)", () => {
  it("supports saved view tabs, j/k/Enter navigation, multi-select reinvestigate, and axe-core", async () => {
    const onOpen = vi.fn();
    const onReinvestigate = vi.fn();
    const { container } = render(
      <IncidentListView
        incidents={ROWS}
        activeView="all"
        onViewChange={vi.fn()}
        query=""
        onQueryChange={vi.fn()}
        chips={[]}
        onRemoveChip={vi.fn()}
        onClearChips={vi.fn()}
        onOpenIncident={onOpen}
        onReinvestigateSelected={onReinvestigate}
      />
    );

    expect(screen.getByRole("tab", { name: /All/ })).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: /Needs review/ })).toBeInTheDocument();
    expect(screen.getByText("INC-12")).toBeInTheDocument();

    // Keyboard j then Enter opens second row (inc-2)
    fireEvent.keyDown(window, { key: "j" });
    fireEvent.keyDown(window, { key: "Enter" });
    expect(onOpen).toHaveBeenCalledWith("inc-2");

    // Multi-select checkbox shows floating action bar
    fireEvent.click(screen.getByLabelText("Select INC-12"));
    fireEvent.click(screen.getByRole("button", { name: "Re-investigate" }));
    expect(onReinvestigate).toHaveBeenCalledWith(["inc-1"]);

    const results = await axe.run(container, {
      rules: { "color-contrast": { enabled: false } },
    });
    expect(
      results.violations.filter((v) => v.impact === "serious" || v.impact === "critical")
    ).toEqual([]);
  });
});

describe("IncidentDetailView (UI-DET-* and UI-AGT-*)", () => {
  it("renders hypothesis, verified evidence, citations, blast radius, and live agent steps", async () => {
    const onTabChange = vi.fn();
    const { container, rerender } = render(
      <IncidentDetailView
        id="inc-1"
        number={12}
        title="Revenue spike in marts.daily_revenue"
        severity="critical"
        status="proposed"
        candidateRoot="source.orders"
        openedAt="2026-12-13 10:14"
        detectedAt="2026-12-13 10:14"
        planId="plan-7"
        planNumber={7}
        blastRadiusNodes={["raw.orders", "staging.stg_orders", "marts.daily_revenue"]}
        hypothesis={{
          rootNode: "source.orders.amount",
          category: "schema_change",
          explanation: "Amounts arrived in cents instead of dollars.",
          confidence: 0.91,
          evidence: [
            {
              kind: "query",
              summary: "AVG(revenue) jumped 100x.",
              valid: true,
              query: "SELECT AVG(revenue) FROM marts.daily_revenue",
            },
            {
              kind: "knowledge",
              summary: "Matches cents-to-dollars runbook.",
              valid: true,
              citationTitle: "Runbook: schema_drift_amount.md",
            },
          ],
        }}
        liveSteps={[
          {
            id: "step-1",
            type: "tool",
            title: "run_sql_readonly",
            duration: "180 ms",
            verified: true,
            output: { rows: [[15000]] },
          },
        ]}
        timeline={[
          {
            id: "ev-1",
            day: "Today",
            time: "10:14",
            actorType: "agent",
            actor: "rca",
            summary: "submitted hypothesis",
          },
        ]}
        streamConnected
        activeTab="summary"
        onTabChange={onTabChange}
      />
    );

    expect(screen.getByText("INC-12")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Review plan/ })).toHaveAttribute(
      "href",
      "/approvals?plan=plan-7"
    );
    expect(screen.getByText("Runbook: schema_drift_amount.md")).toBeInTheDocument();
    expect(screen.getByText("3 nodes")).toBeInTheDocument();

    // Switch to Investigation tab and verify live SSE step is rendered
    rerender(
      <IncidentDetailView
        id="inc-1"
        number={12}
        title="Revenue spike in marts.daily_revenue"
        severity="critical"
        status="investigating"
        candidateRoot="source.orders"
        openedAt="2026-12-13 10:14"
        detectedAt="2026-12-13 10:14"
        blastRadiusNodes={["raw.orders", "marts.daily_revenue"]}
        hypothesis={null}
        liveSteps={[
          {
            id: "step-1",
            type: "tool",
            title: "run_sql_readonly",
            duration: "180 ms",
            verified: true,
            output: { rows: [[15000]] },
          },
        ]}
        timeline={[]}
        streamConnected
        activeTab="investigation"
        onTabChange={onTabChange}
      />
    );

    expect(screen.getByText("run_sql_readonly")).toBeInTheDocument();
    expect(screen.getByText("180 ms")).toBeInTheDocument();
    expect(screen.getByText("Verified")).toBeInTheDocument();

    const results = await axe.run(container, {
      rules: { "color-contrast": { enabled: false } },
    });
    expect(
      results.violations.filter((v) => v.impact === "serious" || v.impact === "critical")
    ).toEqual([]);
  });
});

function streamEvent(
  id: string,
  event: string,
  payload: Record<string, unknown> = {}
): IncidentStreamMessage {
  return { id, event, incident_id: "inc-1", ts: "2026-12-14T00:00:00Z", payload };
}

describe("incident refetch on stream events", () => {
  it("treats status, hypothesis and plan events, and the final agent step, as incident changes", () => {
    expect(changesIncident(streamEvent("1", "incident.status_changed"))).toBe(true);
    expect(changesIncident(streamEvent("2", "agent.hypothesis"))).toBe(true);
    expect(changesIncident(streamEvent("3", "plan.proposed"))).toBe(true);
    expect(changesIncident(streamEvent("4", "plan.executed"))).toBe(true);
    expect(changesIncident(streamEvent("5", "agent.step", { step_type: "hypothesis" }))).toBe(true);
    expect(changesIncident(streamEvent("6", "agent.step", { step_type: "tool" }))).toBe(false);
  });

  it("refetches once per burst of new incident-changing events", () => {
    vi.useFakeTimers();
    try {
      const refetch = vi.fn();
      const { rerender } = renderHook(
        ({ events }) => useRefetchOnIncidentChange(events, refetch, 100),
        { initialProps: { events: [] as IncidentStreamMessage[] } }
      );

      const steps = [streamEvent("1", "agent.step", { step_type: "tool" })];
      rerender({ events: steps });
      act(() => vi.advanceTimersByTime(200));
      expect(refetch).not.toHaveBeenCalled();

      const burst = [
        ...steps,
        streamEvent("2", "agent.hypothesis"),
        streamEvent("3", "incident.status_changed"),
      ];
      rerender({ events: burst });
      // A later plain step must not cancel the pending refetch.
      rerender({ events: [...burst, streamEvent("4", "agent.step", { step_type: "reason" })] });
      act(() => vi.advanceTimersByTime(200));
      expect(refetch).toHaveBeenCalledTimes(1);

      rerender({
        events: [...burst, streamEvent("4", "agent.step"), streamEvent("5", "plan.proposed")],
      });
      act(() => vi.advanceTimersByTime(200));
      expect(refetch).toHaveBeenCalledTimes(2);
    } finally {
      vi.useRealTimers();
    }
  });
});

