"use client";

import * as React from "react";
import type { ColumnDef } from "@tanstack/react-table";
import { toast } from "sonner";

import { ThemeToggle } from "@/components/theme-provider";
import { Button } from "@/components/ui/button";
import { Separator } from "@/components/ui/separator";
import {
  AgentStep,
  ApprovalBox,
  CodeBlock,
  CommandPalette,
  ConfidenceMeter,
  ConfirmDialog,
  DataTable,
  DiffViewer,
  DryRunSummary,
  EmptyState,
  ErrorState,
  FilterBar,
  HealthDot,
  HypothesisCard,
  InsufficientDataState,
  KpiCard,
  LineageNode,
  LiveIndicator,
  LoadingTableSkeleton,
  NoPermissionState,
  PropertiesPanel,
  SeverityBadge,
  SqlEditor,
  StatusBadge,
  TimeSeriesChart,
  Timeline,
  type DomainStatus,
  type SeverityLevel,
} from "@/components/datapulse";

interface SampleIncidentRow {
  id: string;
  title: string;
  severity: SeverityLevel;
  status: DomainStatus;
  duration: string;
}

const SAMPLE_INCIDENTS: SampleIncidentRow[] = [
  {
    id: "INC-12",
    title: "Revenue spike in marts.daily_revenue",
    severity: "critical",
    status: "proposed",
    duration: "14 m",
  },
  {
    id: "INC-11",
    title: "Late payment feed in staging.stg_payments",
    severity: "high",
    status: "investigating",
    duration: "28 m",
  },
  {
    id: "INC-10",
    title: "Duplicate order batch in raw.orders",
    severity: "medium",
    status: "resolved",
    duration: "9 m",
  },
];

const INCIDENT_COLUMNS: ColumnDef<SampleIncidentRow, unknown>[] = [
  {
    accessorKey: "id",
    header: "ID",
    cell: ({ row }) => (
      <span className="font-mono text-caption text-muted-foreground">{row.original.id}</span>
    ),
  },
  { accessorKey: "title", header: "Title" },
  {
    accessorKey: "severity",
    header: "Severity",
    cell: ({ row }) => <SeverityBadge severity={row.original.severity} />,
  },
  {
    accessorKey: "status",
    header: "Status",
    cell: ({ row }) => <StatusBadge status={row.original.status} />,
  },
  {
    accessorKey: "duration",
    header: "Duration",
    cell: ({ row }) => <span className="font-mono text-caption">{row.original.duration}</span>,
  },
];

const ALL_STATUSES: DomainStatus[] = [
  "open",
  "triaging",
  "investigating",
  "proposed",
  "approved",
  "executing",
  "verifying",
  "resolved",
  "rolled_back",
  "escalated",
  "rejected",
  "healthy",
  "warning",
  "critical",
  "passed",
  "failed",
  "unknown",
];

const ALL_SEVERITIES: SeverityLevel[] = ["low", "medium", "high", "critical"];

export function UiCatalog() {
  const [query, setQuery] = React.useState("");
  const [chips, setChips] = React.useState([
    { key: "status", label: "Status", value: "proposed" },
    { key: "severity", label: "Severity", value: "critical" },
  ]);
  const [sql, setSql] = React.useState(
    "SELECT day, SUM(revenue) AS total_rev\nFROM marts.daily_revenue\nGROUP BY day\nORDER BY day DESC\nLIMIT 10;"
  );
  const [dialogOpen, setDialogOpen] = React.useState(false);

  return (
    <main className="mx-auto flex max-w-6xl flex-col gap-8 p-6">
      <header className="flex flex-wrap items-center justify-between gap-4 border-b border-border pb-4">
        <div className="flex flex-col gap-1">
          <div className="flex items-center gap-3">
            <h1 className="text-display text-foreground">DataPulse UI Catalog</h1>
            <LiveIndicator live />
          </div>
          <p className="text-caption text-muted-foreground">
            Development-only visual catalog of design tokens (§3), domain components (§6), and
            interface states (§7).
          </p>
        </div>
        <div className="flex items-center gap-2">
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={() => toast.success("Sample confirmation toast")}
          >
            Trigger toast
          </Button>
          <ThemeToggle />
        </div>
      </header>

      {/* Badges & Health */}
      <section aria-labelledby="sec-badges" className="flex flex-col gap-3">
        <h2 id="sec-badges" className="text-title text-foreground">
          Status, severity, and health
        </h2>
        <div className="flex flex-wrap gap-2">
          {ALL_STATUSES.map((s) => (
            <StatusBadge key={s} status={s} />
          ))}
        </div>
        <div className="flex flex-wrap items-center gap-3">
          {ALL_SEVERITIES.map((sev) => (
            <SeverityBadge key={sev} severity={sev} />
          ))}
          <Separator orientation="vertical" className="h-5" />
          <HealthDot state="healthy" />
          <HealthDot state="warning" />
          <HealthDot state="critical" />
          <HealthDot state="unknown" />
        </div>
      </section>

      {/* KPI Cards & Charts */}
      <section aria-labelledby="sec-kpis" className="flex flex-col gap-3">
        <h2 id="sec-kpis" className="text-title text-foreground">
          KPI cards and time series
        </h2>
        <div className="grid grid-cols-1 gap-4 md:grid-cols-4">
          <KpiCard
            label="Healthy datasets"
            value="18 / 20"
            delta="90.0% meeting SLA"
            href="/ui"
            sparkline={[
              { value: 19 },
              { value: 20 },
              { value: 20 },
              { value: 18, anomaly: true },
              { value: 18 },
            ]}
          />
          <KpiCard label="Open incidents" value="2" delta="1 awaiting approval" />
          <KpiCard label="MTTD" value="1m 42s" delta="−18% vs last week" />
          <KpiCard label="MTTR" value="11m 05s" delta="p50 resolution time" />
        </div>
        <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
          <TimeSeriesChart
            title="null_rate · raw.orders.customer_id"
            unit="null rate (%)"
            points={[
              { label: "t1", value: 0.4, expectedMin: 0, expectedMax: 1.0 },
              { label: "t2", value: 0.3, expectedMin: 0, expectedMax: 1.0 },
              { label: "t3", value: 0.5, expectedMin: 0, expectedMax: 1.0 },
              { label: "t4", value: 0.4, expectedMin: 0, expectedMax: 1.0 },
              {
                label: "t5",
                value: 31.0,
                expectedMin: 0,
                expectedMax: 1.0,
                anomaly: true,
                annotation: "INC-12",
              },
              { label: "t6", value: 0.2, expectedMin: 0, expectedMax: 1.0 },
            ]}
          />
          <TimeSeriesChart
            title="New dataset · warmup"
            unit="rows per tick"
            points={[
              { label: "t1", value: 120 },
              { label: "t2", value: 130 },
            ]}
            minWarmupPoints={24}
          />
        </div>
      </section>

      {/* FilterBar & DataTable */}
      <section aria-labelledby="sec-table" className="flex flex-col gap-3">
        <h2 id="sec-table" className="text-title text-foreground">
          Filter bar and data table
        </h2>
        <FilterBar
          query={query}
          onQueryChange={setQuery}
          chips={chips}
          onRemoveChip={(key) => setChips((prev) => prev.filter((c) => c.key !== key))}
          onClearAll={() => setChips([])}
        />
        <DataTable
          columns={INCIDENT_COLUMNS}
          data={SAMPLE_INCIDENTS}
          caption="Sample incidents table"
        />
      </section>

      {/* Agent, Hypothesis, Timeline & Properties */}
      <section aria-labelledby="sec-agent" className="flex flex-col gap-3">
        <h2 id="sec-agent" className="text-title text-foreground">
          Agent trace, hypothesis, timeline, and properties
        </h2>
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
          <div className="flex flex-col gap-3 lg:col-span-2">
            <AgentStep
              type="reason"
              title="Start investigation from candidate root source.orders"
              duration="0:02"
            />
            <AgentStep
              type="tool"
              title="run_sql_readonly(SELECT AVG(revenue) FROM marts.daily_revenue)"
              duration="0:04"
              verified
              defaultOpen
              input={{ query: "SELECT AVG(revenue) FROM marts.daily_revenue" }}
              output={{ columns: ["avg"], rows: [[15000.0]] }}
            />
            <AgentStep
              type="error"
              title="run_sql_readonly blocked: schema sim is forbidden"
              duration="0:01"
              verified={false}
            />
            <HypothesisCard
              rootNode="source.orders.amount"
              category="schema_change"
              explanation="Payment amounts arrived in cents instead of dollars after tick 14, multiplying daily revenue by 100x."
              confidence={0.91}
              evidence={[
                {
                  kind: "query",
                  summary: "AVG(revenue) jumped from 150.0 to 15,000.0 at tick 14.",
                  valid: true,
                  query: "SELECT day, AVG(revenue) FROM marts.daily_revenue GROUP BY day",
                },
                {
                  kind: "knowledge",
                  summary: "Matches runbook for cents-to-dollars schema drift.",
                  valid: true,
                  citationTitle: "Runbook: schema_drift_amount.md",
                },
              ]}
            />
            <ConfidenceMeter value={0.38} />
          </div>
          <div className="flex flex-col gap-4">
            <PropertiesPanel
              sections={[
                {
                  id: "meta",
                  title: "Properties",
                  items: [
                    { label: "Incident", value: <code className="font-mono">INC-12</code> },
                    { label: "Severity", value: <SeverityBadge severity="critical" /> },
                    { label: "Status", value: <StatusBadge status="proposed" /> },
                  ],
                },
              ]}
            />
            <Timeline
              entries={[
                {
                  id: "1",
                  day: "Today",
                  time: "10:14",
                  actorType: "system",
                  actor: "Detector",
                  summary: "opened INC-12 on marts.daily_revenue",
                },
                {
                  id: "2",
                  day: "Today",
                  time: "10:16",
                  actorType: "agent",
                  actor: "RCA agent",
                  summary: "submitted verified hypothesis (0.91)",
                },
                {
                  id: "3",
                  day: "Today",
                  time: "12:18",
                  gapLabel: "2 hours later...",
                  actorType: "human",
                  actor: "approver1@datapulse.local",
                  summary: "recorded approval 1 of 2",
                },
              ]}
            />
          </div>
        </div>
      </section>

      {/* Approvals, Diff, Dry-Run, Code, SQL, Lineage, Command Palette */}
      <section aria-labelledby="sec-review" className="flex flex-col gap-3">
        <h2 id="sec-review" className="text-title text-foreground">
          Review, SQL, lineage, and command palette
        </h2>
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
          <DiffViewer
            lines={[
              { kind: "context", text: "SELECT order_id, country," },
              { kind: "removed", text: "  amount AS revenue" },
              { kind: "added", text: "  amount / 100.0 AS revenue" },
              { kind: "context", text: "FROM staging.stg_orders" },
            ]}
          />
          <DryRunSummary
            rowsAffected={1284}
            passedChecks={6}
            failedChecks={0}
            metricDiffs={[
              { name: "marts.daily_revenue.avg", before: "15,000.0", after: "150.0" },
              { name: "raw.orders.null_pct", before: "31.0%", after: "0.2%" },
            ]}
          />
        </div>
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
          <ApprovalBox
            requiresApprovers={2}
            approvals={[{ actor: "approver1@datapulse.local", decision: "approve" }]}
            risk="high"
            canApprove
            dryRunPassed
            onSubmitDecision={(dec) => toast.info(`Submitted decision: ${dec}`)}
          />
          <ApprovalBox
            requiresApprovers={2}
            approvals={[{ actor: "approver1@datapulse.local", decision: "approve" }]}
            risk="high"
            canApprove={false}
            dryRunPassed
            onSubmitDecision={() => undefined}
          />
        </div>
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
          <CodeBlock
            language="yaml"
            code={"id: marts.daily_revenue.range\ntype: range\ncolumn: revenue\nmin: 0\nmax: 500"}
          />
          <SqlEditor
            value={sql}
            onChange={setSql}
            onRun={() => toast.info("Executed read-only SQL")}
            guardrailError="The query touches schema `sim`, which agents can't read. Use `staging` or `marts`."
          />
        </div>
        <div className="flex flex-wrap gap-4">
          <LineageNode
            nodeId="staging.stg_orders"
            layer="staging"
            health="warning"
            incidentId="INC-12"
            columns={[
              { name: "order_id", dataType: "INTEGER" },
              { name: "amount", dataType: "DOUBLE" },
            ]}
          />
          <LineageNode nodeId="marts.daily_revenue" layer="marts" health="critical" />
          <div className="min-w-72 flex-1">
            <CommandPalette
              commands={[
                {
                  id: "go-overview",
                  group: "Pages",
                  label: "Overview",
                  section: "Monitor",
                  shortcut: "g o",
                  onSelect: () => undefined,
                },
                {
                  id: "go-incidents",
                  group: "Pages",
                  label: "Incidents",
                  section: "Monitor",
                  shortcut: "g i",
                  onSelect: () => undefined,
                },
                {
                  id: "open-inc",
                  group: "Incidents",
                  label: "INC-12 · Revenue spike",
                  onSelect: () => undefined,
                },
              ]}
            />
          </div>
        </div>
      </section>

      {/* §7 Interface states */}
      <section aria-labelledby="sec-states" className="flex flex-col gap-3">
        <div className="flex items-center justify-between">
          <h2 id="sec-states" className="text-title text-foreground">
            Interface states (§7)
          </h2>
          <div className="flex items-center gap-2">
            <LiveIndicator live={false} updatedAgo="3 min ago" />
            <Button type="button" variant="outline" size="sm" onClick={() => setDialogOpen(true)}>
              Open confirm dialog
            </Button>
          </div>
        </div>
        <LoadingTableSkeleton rows={3} />
        <EmptyState
          title="No incidents in the last 24 h"
          description="Activate a scenario in Simulator to see detection and RCA in action."
          action={
            <Button type="button" size="sm">
              Open simulator
            </Button>
          }
        />
        <InsufficientDataState observed={12} required={24} />
        <ErrorState
          message="Couldn't load lineage"
          code="lineage_unavailable"
          onRetry={() => toast.info("Retrying lineage fetch...")}
        />
        <NoPermissionState requiredRole="approver" />
        <ConfirmDialog
          open={dialogOpen}
          title="Dismiss rule suggestion?"
          description="The suggestion will be archived and logged in the audit trail."
          confirmLabel="Dismiss suggestion"
          destructive
          onCancel={() => setDialogOpen(false)}
          onConfirm={() => setDialogOpen(false)}
        />
      </section>
    </main>
  );
}
