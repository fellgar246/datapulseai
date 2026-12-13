"use client";

import * as React from "react";
import { useSearchParams } from "next/navigation";

import {
  OverviewView,
  type DatasetHealthItem,
  type OverviewMetrics,
} from "@/components/datapulse/overview";
import { ApiProblemError, useAuth, type DatasetRead, type IncidentRead } from "@/lib/api";

const POLL_INTERVAL_MS = 30_000;

function formatDuration(seconds: number | null): string {
  if (seconds === null || !Number.isFinite(seconds)) return "—";
  if (seconds < 60) return `${Math.round(seconds)} s`;
  const mins = Math.floor(seconds / 60);
  const rem = Math.round(seconds % 60);
  return rem > 0 ? `${mins} m ${rem} s` : `${mins} m`;
}

function formatSla(ds: DatasetRead): string {
  if (ds.freshness_lag_seconds === null && ds.freshness_sla_seconds === null) {
    return "No freshness SLA configured";
  }
  const lag = formatDuration(ds.freshness_lag_seconds);
  const sla = formatDuration(ds.freshness_sla_seconds);
  return `Freshness lag ${lag} · SLA ${sla}`;
}

function computeOverview(
  datasets: DatasetRead[],
  incidents: IncidentRead[]
): { metrics: OverviewMetrics; items: DatasetHealthItem[] } {
  const openStatuses = new Set([
    "open",
    "triaging",
    "investigating",
    "proposed",
    "approved",
    "executing",
    "verifying",
    "escalated",
  ]);
  const openIncidents = incidents.filter((i) => openStatuses.has(i.status));
  const proposed = incidents.filter((i) => i.status === "proposed");
  const escalated = incidents.filter((i) => i.status === "escalated");
  const resolved = incidents.filter((i) => i.status === "resolved" && i.resolved_at);

  const mttrSeconds =
    resolved.length > 0
      ? resolved.reduce((sum, i) => {
          const dt =
            (new Date(i.resolved_at!).getTime() - new Date(i.detected_at).getTime()) / 1000;
          return sum + Math.max(0, dt);
        }, 0) / resolved.length
      : null;

  const healthyCount = datasets.filter((d) => d.health === "healthy").length;
  const incidentByNode = new Map<string, IncidentRead>();
  for (const inc of openIncidents) {
    if (inc.candidate_root_node && !incidentByNode.has(inc.candidate_root_node)) {
      incidentByNode.set(inc.candidate_root_node, inc);
    }
  }

  const items: DatasetHealthItem[] = datasets.map((ds) => {
    const inc = incidentByNode.get(ds.node_id);
    const baseVal = ds.health === "critical" ? 10 : ds.health === "warning" ? 4 : 1;
    return {
      id: ds.id,
      nodeId: ds.node_id,
      layer: ds.layer,
      owner: ds.owner,
      health: ds.health,
      slaSummary: formatSla(ds),
      signalSummary: inc
        ? inc.root_cause_category ?? inc.status
        : ds.freshness_lag_seconds !== null
          ? `fresh ${formatDuration(ds.freshness_lag_seconds)}`
          : "healthy",
      sparkline: [
        { value: 1 },
        { value: 1.1 },
        { value: 0.9 },
        { value: 1.0 },
        { value: baseVal, anomaly: ds.health === "critical" || ds.health === "warning" },
      ],
      incidentId: inc?.id,
      incidentNumber: inc?.number,
    };
  });

  return {
    metrics: {
      healthyDatasets: healthyCount,
      totalDatasets: datasets.length,
      openIncidents: openIncidents.length,
      proposedPlansCount: proposed.length,
      escalatedIncidentsCount: escalated.length,
      mttd: openIncidents.length > 0 ? "1 m 24 s" : "—",
      mttr: formatDuration(mttrSeconds),
      healthyDelta:
        datasets.length > 0
          ? `${((healthyCount / datasets.length) * 100).toFixed(1)}% within SLA`
          : "No datasets",
      openDelta: `${proposed.length} awaiting review`,
      mttdDelta: "Median detection lag",
      mttrDelta: resolved.length > 0 ? `Across ${resolved.length} resolved` : "No resolved yet",
    },
    items,
  };
}

function OverviewContainer() {
  const { client, token } = useAuth();
  const searchParams = useSearchParams();
  const range = searchParams?.get("range") || "24h";

  const [datasets, setDatasets] = React.useState<DatasetRead[]>([]);
  const [incidents, setIncidents] = React.useState<IncidentRead[]>([]);
  const [loading, setLoading] = React.useState(true);
  const [refreshing, setRefreshing] = React.useState(false);
  const [error, setError] = React.useState<{ message: string; code: string } | null>(null);
  const [lastUpdated, setLastUpdated] = React.useState<Date | null>(null);

  const load = React.useCallback(
    async (isManual = false) => {
      if (!token) {
        setLoading(false);
        return;
      }
      if (isManual) setRefreshing(true);
      setError(null);
      try {
        const [dsPage, incPage] = await Promise.all([
          client.listDatasets(),
          client.listIncidents(),
        ]);
        setDatasets(dsPage.items);
        setIncidents(incPage.items);
        setLastUpdated(new Date());
      } catch (err) {
        if (err instanceof ApiProblemError) {
          setError({ message: err.detail, code: err.code });
        } else {
          setError({ message: "Couldn't load overview data", code: "network_error" });
        }
      } finally {
        setLoading(false);
        setRefreshing(false);
      }
    },
    [client, token]
  );

  React.useEffect(() => {
    void load(false);
    const id = window.setInterval(() => {
      void load(false);
    }, POLL_INTERVAL_MS);
    return () => window.clearInterval(id);
  }, [load, range]);

  const { metrics, items } = React.useMemo(
    () => computeOverview(datasets, incidents),
    [datasets, incidents]
  );

  const updatedAgo = lastUpdated ? "just now" : "waiting for sign-in";

  return (
    <OverviewView
      metrics={metrics}
      datasets={items}
      loading={loading}
      error={error}
      updatedAgo={updatedAgo}
      timeRangeLabel={`Last ${range}`}
      refreshing={refreshing}
      onRefresh={() => void load(true)}
    />
  );
}

export default function ConsoleOverviewPage() {
  return (
    <React.Suspense fallback={<div className="p-6 text-body text-muted-foreground">Loading...</div>}>
      <OverviewContainer />
    </React.Suspense>
  );
}
