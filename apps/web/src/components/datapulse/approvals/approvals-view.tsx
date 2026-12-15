"use client";

import * as React from "react";
import Link from "next/link";
import { ChevronDown, ChevronRight } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { ApprovalBox } from "@/components/datapulse/approval-box";
import { CodeBlock } from "@/components/datapulse/code-block";
import { DiffViewer, type DiffLine } from "@/components/datapulse/diff-viewer";
import { DryRunSummary, type MetricDiff } from "@/components/datapulse/dry-run-summary";
import {
  EmptyState,
  ErrorState,
  LoadingTableSkeleton,
} from "@/components/datapulse/states";
import { StatusBadge, type DomainStatus } from "@/components/datapulse/status-badge";
import { cn } from "@/lib/utils";

export interface PlanQueueItem {
  id: string;
  number: number;
  incidentId: string;
  incidentNumber: number;
  incidentTitle: string;
  action: string;
  risk: "low" | "medium" | "high";
  status: DomainStatus;
}

export interface PlanReviewData {
  id: string;
  number: number;
  incidentId: string;
  incidentNumber: number;
  action: string;
  targetNodes: string[];
  statements: string[];
  rollback: string[];
  risk: "low" | "medium" | "high";
  requiresApprovers: 1 | 2;
  rationale: string;
  status: DomainStatus;
  approvals: { userId: string; actor: string; decision: "approve" | "request_changes" }[];
  dryRun: {
    passed: boolean;
    rowsAffected: number;
    passedChecks: number;
    failedChecks: number;
    metricDiffs: MetricDiff[];
    error: string | null;
  } | null;
}

export interface ApprovalsViewProps {
  queue: PlanQueueItem[];
  selectedPlan: PlanReviewData | null;
  currentUserId: string | null;
  canApprove: boolean;
  loading?: boolean;
  error?: { message: string; code: string } | null;
  onSelectPlan: (planId: string) => void;
  onSubmitDecision: (
    planId: string,
    decision: "approve" | "request_changes",
    comment: string
  ) => void;
  onRetry?: () => void;
}

function buildSqlDiff(statements: string[], rollback: string[]): DiffLine[] {
  const lines: DiffLine[] = [];
  for (const r of rollback) {
    lines.push({ kind: "removed", text: r });
  }
  for (const s of statements) {
    lines.push({ kind: "added", text: s });
  }
  return lines;
}

export function ApprovalsView({
  queue,
  selectedPlan,
  currentUserId,
  canApprove,
  loading = false,
  error = null,
  onSelectPlan,
  onSubmitDecision,
  onRetry,
}: ApprovalsViewProps) {
  const [rollbackOpen, setRollbackOpen] = React.useState(false);

  if (error) {
    return <ErrorState message={error.message} code={error.code} onRetry={onRetry} />;
  }
  if (loading) {
    return <LoadingTableSkeleton rows={5} />;
  }
  if (queue.length === 0 && !selectedPlan) {
    return (
      <div className="flex flex-col gap-4">
        <div>
          <h1 className="text-display text-foreground">Approvals</h1>
          <p className="text-caption text-muted-foreground">
            Review remediation plans, sandbox dry-runs, and rollback steps before execution.
          </p>
        </div>
        <EmptyState
          title="No remediation plans awaiting approval"
          description="Proposed plans from the Remediation agent will appear here for human review."
        />
      </div>
    );
  }

  const alreadyVoted =
    selectedPlan !== null &&
    currentUserId !== null &&
    selectedPlan.approvals.some((a) => a.userId === currentUserId);

  // A plan can only be approved after its sandbox dry-run has run and passed.
  const dryRun = selectedPlan?.dryRun ?? null;
  const dryRunPassed =
    dryRun !== null && dryRun.passed && dryRun.failedChecks === 0 && !dryRun.error;

  return (
    <div className="flex flex-col gap-5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h1 className="text-display text-foreground">Approvals</h1>
          <p className="text-caption text-muted-foreground">
            Human-in-the-loop review for remediation plans. No plan executes without quorum.
          </p>
        </div>
        {queue.length > 0 && (
          <div className="flex flex-wrap items-center gap-1" role="tablist" aria-label="Pending plans">
            {queue.map((item) => {
              const active = selectedPlan?.id === item.id;
              return (
                <button
                  key={item.id}
                  type="button"
                  role="tab"
                  aria-selected={active}
                  onClick={() => onSelectPlan(item.id)}
                  className={cn(
                    "inline-flex items-center gap-2 rounded-control border px-3 py-1.5 text-caption font-medium transition-colors",
                    active
                      ? "border-primary bg-accent text-primary"
                      : "border-border bg-card text-foreground hover:bg-accent"
                  )}
                >
                  <span className="font-mono">PLAN-{item.number}</span>
                  <span>{item.action}</span>
                  <Badge variant={item.risk === "high" ? "critical" : "warning"}>
                    {item.risk}
                  </Badge>
                </button>
              );
            })}
          </div>
        )}
      </div>

      {selectedPlan && (
        <>
          {/* Plan header */}
          <div className="flex flex-wrap items-center gap-2 border-b border-border pb-3">
            <code className="font-mono text-title text-foreground">
              PLAN-{selectedPlan.number}
            </code>
            <Badge variant="secondary">
              <span className="font-mono">{selectedPlan.action}</span>
            </Badge>
            <Badge
              variant={
                selectedPlan.risk === "high"
                  ? "critical-solid"
                  : selectedPlan.risk === "medium"
                    ? "warning"
                    : "neutral"
              }
            >
              Risk {selectedPlan.risk.toUpperCase()}
            </Badge>
            <StatusBadge status={selectedPlan.status} />
            <span className="text-caption text-muted-foreground">
              {selectedPlan.approvals.filter((a) => a.decision === "approve").length} of{" "}
              {selectedPlan.requiresApprovers} approvals
            </span>
          </div>

          {/* UI-APR-01: Left summary + Center SQL diff & dry-run */}
          <div className="grid grid-cols-1 gap-6 lg:grid-cols-3">
            <Card>
              <CardHeader>
                <CardTitle>Summary</CardTitle>
              </CardHeader>
              <CardContent className="flex flex-col gap-3 text-body">
                <div className="flex items-baseline justify-between gap-2 text-caption">
                  <span className="text-muted-foreground">Incident</span>
                  <Link
                    href={`/incidents/${selectedPlan.incidentId}`}
                    className="font-mono text-primary underline"
                  >
                    INC-{selectedPlan.incidentNumber}
                  </Link>
                </div>
                <div className="flex items-baseline justify-between gap-2 text-caption">
                  <span className="text-muted-foreground">Action</span>
                  <code className="font-mono text-foreground">{selectedPlan.action}</code>
                </div>
                <div className="flex flex-col gap-1 text-caption">
                  <span className="text-muted-foreground">Target nodes</span>
                  <div className="flex flex-wrap gap-1">
                    {selectedPlan.targetNodes.map((n) => (
                      <Badge key={n} variant="neutral">
                        <span className="font-mono">{n}</span>
                      </Badge>
                    ))}
                  </div>
                </div>
                <div className="flex flex-col gap-1 text-caption">
                  <span className="text-muted-foreground">Rationale</span>
                  <p className="text-body text-foreground">{selectedPlan.rationale}</p>
                </div>
                <div className="border-t border-border pt-2">
                  <button
                    type="button"
                    onClick={() => setRollbackOpen((v) => !v)}
                    aria-expanded={rollbackOpen}
                    className="flex w-full items-center justify-between text-caption font-medium text-foreground"
                  >
                    <span>Rollback ({selectedPlan.rollback.length} statements)</span>
                    {rollbackOpen ? (
                      <ChevronDown className="h-4 w-4 text-muted-foreground" strokeWidth={1.5} aria-hidden="true" />
                    ) : (
                      <ChevronRight className="h-4 w-4 text-muted-foreground" strokeWidth={1.5} aria-hidden="true" />
                    )}
                  </button>
                  {rollbackOpen && (
                    <div className="mt-2">
                      <CodeBlock language="sql" code={selectedPlan.rollback.join(";\n")} />
                    </div>
                  )}
                </div>
              </CardContent>
            </Card>

            <div className="flex flex-col gap-4 lg:col-span-2">
              <DiffViewer lines={buildSqlDiff(selectedPlan.statements, selectedPlan.rollback)} />

              {selectedPlan.dryRun ? (
                <DryRunSummary
                  rowsAffected={selectedPlan.dryRun.rowsAffected}
                  passedChecks={selectedPlan.dryRun.passedChecks}
                  failedChecks={selectedPlan.dryRun.failedChecks}
                  metricDiffs={selectedPlan.dryRun.metricDiffs}
                  passed={selectedPlan.dryRun.passed}
                  error={selectedPlan.dryRun.error}
                />
              ) : (
                <Card>
                  <CardContent className="p-4 text-caption text-muted-foreground">
                    The sandbox dry-run for this plan has not finished yet.
                  </CardContent>
                </Card>
              )}
            </div>
          </div>

          {/* UI-APR-04..09: Explicit decision box pinned at bottom (hidden for non-approvers) */}
          <ApprovalBox
            requiresApprovers={selectedPlan.requiresApprovers}
            approvals={selectedPlan.approvals}
            risk={selectedPlan.risk}
            canApprove={canApprove}
            dryRunPassed={dryRunPassed}
            alreadyVoted={alreadyVoted}
            onSubmitDecision={(dec, comment) => onSubmitDecision(selectedPlan.id, dec, comment)}
          />
        </>
      )}
    </div>
  );
}
