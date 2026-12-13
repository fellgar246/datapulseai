"use client";

import Link from "next/link";
import { AlertTriangle, ArrowRight, RefreshCw } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { HealthDot, type HealthState } from "@/components/datapulse/health-dot";
import { KpiCard } from "@/components/datapulse/kpi-card";
import { Sparkline, type SparklinePoint } from "@/components/datapulse/sparkline";
import {
  EmptyState,
  ErrorState,
  LiveIndicator,
  LoadingTableSkeleton,
} from "@/components/datapulse/states";

export interface DatasetHealthItem {
  id: string;
  nodeId: string;
  layer: string;
  owner: string | null;
  health: HealthState;
  slaSummary: string;
  signalSummary: string;
  sparkline: SparklinePoint[];
  incidentId?: string;
  incidentNumber?: number;
}

export interface OverviewMetrics {
  healthyDatasets: number;
  totalDatasets: number;
  openIncidents: number;
  proposedPlansCount: number;
  escalatedIncidentsCount: number;
  mttd: string;
  mttr: string;
  healthyDelta: string;
  openDelta: string;
  mttdDelta: string;
  mttrDelta: string;
}

export interface OverviewViewProps {
  metrics: OverviewMetrics;
  datasets: DatasetHealthItem[];
  loading: boolean;
  error: { message: string; code: string } | null;
  updatedAgo: string;
  timeRangeLabel: string;
  refreshing?: boolean;
  onRefresh: () => void;
}

const HEALTH_PRIORITY: Record<HealthState, number> = {
  critical: 0,
  warning: 1,
  unknown: 2,
  healthy: 3,
};

export function OverviewView({
  metrics,
  datasets,
  loading,
  error,
  updatedAgo,
  timeRangeLabel,
  refreshing = false,
  onRefresh,
}: OverviewViewProps) {
  const needsAttention =
    metrics.proposedPlansCount > 0 || metrics.escalatedIncidentsCount > 0;

  const sortedDatasets = [...datasets].sort(
    (a, b) => HEALTH_PRIORITY[a.health] - HEALTH_PRIORITY[b.health]
  );

  return (
    <div className="flex flex-col gap-6">
      {/* Page header (§4.2 + UI-OVR-04) */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-col gap-1">
          <div className="flex items-center gap-3">
            <h1 className="text-display text-foreground">Overview</h1>
            <LiveIndicator live={false} updatedAgo={updatedAgo} />
          </div>
          <p className="text-caption text-muted-foreground">
            Dataset health, SLAs, open incidents, and detection latency · {timeRangeLabel}
          </p>
        </div>
        <Button
          type="button"
          variant="outline"
          size="sm"
          onClick={onRefresh}
          disabled={refreshing}
        >
          <RefreshCw
            className={refreshing ? "h-3.5 w-3.5 animate-spin" : "h-3.5 w-3.5"}
            strokeWidth={1.5}
            aria-hidden="true"
          />
          <span>{refreshing ? "Refreshing..." : "Refresh"}</span>
        </Button>
      </div>

      {/* UI-OVR-01: "Needs your attention" strip only when action is required */}
      {needsAttention && (
        <Card className="border-status-warning bg-status-warning-bg">
          <CardContent className="flex flex-wrap items-center justify-between gap-3 p-3">
            <div className="flex flex-wrap items-center gap-2 text-body-strong text-status-warning">
              <AlertTriangle className="h-4 w-4 shrink-0" strokeWidth={1.5} aria-hidden="true" />
              <span>Needs your attention:</span>
              {metrics.proposedPlansCount > 0 && (
                <span>
                  {metrics.proposedPlansCount} plan
                  {metrics.proposedPlansCount === 1 ? "" : "s"} awaiting approval
                </span>
              )}
              {metrics.proposedPlansCount > 0 && metrics.escalatedIncidentsCount > 0 && (
                <span>·</span>
              )}
              {metrics.escalatedIncidentsCount > 0 && (
                <span>
                  {metrics.escalatedIncidentsCount} escalated incident
                  {metrics.escalatedIncidentsCount === 1 ? "" : "s"}
                </span>
              )}
            </div>
            <Link
              href={metrics.proposedPlansCount > 0 ? "/approvals" : "/incidents?status=escalated"}
              className="inline-flex items-center gap-1 text-caption font-medium text-status-warning underline"
            >
              <span>Review now</span>
              <ArrowRight className="h-3.5 w-3.5" strokeWidth={1.5} aria-hidden="true" />
            </Link>
          </CardContent>
        </Card>
      )}

      {/* UI-OVR-02: At most 4 KPI cards */}
      <section aria-label="Key reliability metrics" className="grid grid-cols-1 gap-4 md:grid-cols-4">
        <KpiCard
          label="Datasets healthy"
          value={`${metrics.healthyDatasets} / ${metrics.totalDatasets}`}
          delta={metrics.healthyDelta}
          href="/lineage"
        />
        <KpiCard
          label="Open incidents"
          value={String(metrics.openIncidents)}
          delta={metrics.openDelta}
          href="/incidents"
        />
        <KpiCard
          label="MTTD"
          value={metrics.mttd}
          delta={metrics.mttdDelta}
          href="/incidents"
        />
        <KpiCard
          label="MTTR"
          value={metrics.mttr}
          delta={metrics.mttrDelta}
          href="/incidents?status=resolved"
        />
      </section>

      {/* UI-OVR-03: Dataset health list sorted by severity */}
      <section aria-labelledby="dataset-health-heading" className="flex flex-col gap-3">
        <div className="flex items-center justify-between">
          <h2 id="dataset-health-heading" className="text-title text-foreground">
            Dataset health
          </h2>
          <span className="text-caption text-muted-foreground">
            Sorted by severity · Updated {updatedAgo}
          </span>
        </div>

        {error ? (
          <ErrorState message={error.message} code={error.code} onRetry={onRefresh} />
        ) : loading ? (
          <LoadingTableSkeleton rows={4} />
        ) : sortedDatasets.length === 0 ? (
          <EmptyState
            title="No datasets monitored yet"
            description="Run the ShopFlow simulator or materialize dbt models to populate dataset health."
            action={
              <Link
                href="/simulator"
                className="inline-flex h-8 items-center rounded-control bg-primary px-3 text-caption font-medium text-primary-foreground"
              >
                Open simulator
              </Link>
            }
          />
        ) : (
          <div className="divide-y divide-border overflow-hidden rounded-card border border-border bg-card">
            {sortedDatasets.map((ds) => (
              <div
                key={ds.id}
                className="flex flex-wrap items-center justify-between gap-3 px-4 py-3 hover:bg-accent"
              >
                <div className="flex min-w-60 flex-1 flex-col gap-0.5">
                  <div className="flex items-center gap-2">
                    <code className="font-mono text-body-strong text-foreground">{ds.nodeId}</code>
                    <Badge variant="neutral">
                      <span className="font-mono">{ds.layer}</span>
                    </Badge>
                    {ds.owner && (
                      <span className="text-caption text-muted-foreground">{ds.owner}</span>
                    )}
                  </div>
                  <span className="text-caption text-muted-foreground">{ds.slaSummary}</span>
                </div>

                <div className="flex items-center gap-4">
                  <HealthDot state={ds.health} />
                  <span className="w-40 truncate font-mono text-caption text-muted-foreground">
                    {ds.signalSummary}
                  </span>
                  <Sparkline data={ds.sparkline} label={`${ds.nodeId} health trend`} />
                  {ds.incidentId && ds.incidentNumber !== undefined ? (
                    <Link
                      href={`/incidents/${ds.incidentId}`}
                      className="inline-flex items-center gap-1 rounded-control border border-border bg-background px-2 py-1 font-mono text-caption text-foreground hover:bg-secondary"
                    >
                      <span>INC-{ds.incidentNumber}</span>
                      <ArrowRight className="h-3 w-3" strokeWidth={1.5} aria-hidden="true" />
                    </Link>
                  ) : (
                    <span className="w-20 text-right text-caption text-muted-foreground">—</span>
                  )}
                </div>
              </div>
            ))}
          </div>
        )}
      </section>
    </div>
  );
}
