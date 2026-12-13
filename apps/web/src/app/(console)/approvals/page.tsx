"use client";

import * as React from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { toast } from "sonner";

import {
  ApprovalsView,
  type PlanQueueItem,
  type PlanReviewData,
} from "@/components/datapulse/approvals";
import type { MetricDiff } from "@/components/datapulse/dry-run-summary";
import type { DomainStatus } from "@/components/datapulse/status-badge";
import { ApiProblemError, useAuth, type PlanDetail } from "@/lib/api";

function parseDryRun(raw: Record<string, unknown> | null): PlanReviewData["dryRun"] {
  if (!raw) return null;
  const diffs: MetricDiff[] = [];
  const sampleDiff = Array.isArray(raw.sample_diff) ? raw.sample_diff : [];
  for (const entry of sampleDiff) {
    const rec = entry as Record<string, unknown>;
    const table = typeof rec.table === "string" ? rec.table : "table";
    const before = rec.metrics_before as Record<string, { avg?: number | null }> | undefined;
    const after = rec.metrics_after as Record<string, { avg?: number | null }> | undefined;
    if (before && after) {
      for (const col of Object.keys(before)) {
        diffs.push({
          name: `${table}.${col} (avg)`,
          before: String(before[col]?.avg ?? "—"),
          after: String(after[col]?.avg ?? "—"),
        });
      }
    }
  }
  const failingAfter = typeof raw.failing_checks_after === "number" ? raw.failing_checks_after : 0;
  const failingBefore =
    typeof raw.failing_checks_before === "number" ? raw.failing_checks_before : 0;
  return {
    passed: Boolean(raw.passed),
    rowsAffected: typeof raw.rows_affected === "number" ? raw.rows_affected : 0,
    passedChecks: Math.max(0, failingBefore - failingAfter),
    failedChecks: failingAfter,
    metricDiffs: diffs,
  };
}

function toReviewData(plan: PlanDetail, incidentNumber: number): PlanReviewData {
  return {
    id: plan.id,
    number: plan.number,
    incidentId: plan.incident_id,
    incidentNumber,
    action: plan.action,
    targetNodes: plan.target_nodes,
    statements: plan.statements,
    rollback: plan.rollback,
    risk: (plan.risk as "low" | "medium" | "high") ?? "medium",
    requiresApprovers: plan.requires_approvers === 2 ? 2 : 1,
    rationale: plan.rationale,
    status: (plan.status as DomainStatus) ?? "proposed",
    approvals: plan.approvals.map((a) => ({
      userId: a.user_id,
      actor: a.user_id.slice(0, 8),
      decision: a.decision === "request_changes" ? "request_changes" : "approve",
    })),
    dryRun: parseDryRun(plan.dry_run),
  };
}

function ApprovalsContainer() {
  const { client, token, user } = useAuth();
  const router = useRouter();
  const searchParams = useSearchParams();
  const requestedPlanId = searchParams?.get("plan");

  const [queue, setQueue] = React.useState<PlanQueueItem[]>([]);
  const [selectedPlan, setSelectedPlan] = React.useState<PlanReviewData | null>(null);
  const [loading, setLoading] = React.useState(true);
  const [error, setError] = React.useState<{ message: string; code: string } | null>(null);

  const load = React.useCallback(async () => {
    if (!token) {
      setLoading(false);
      return;
    }
    setError(null);
    try {
      const incPage = await client.listIncidents(new URLSearchParams("status=proposed"));
      const details = await Promise.all(incPage.items.map((i) => client.getIncident(i.id)));
      const items: PlanQueueItem[] = [];
      const incNumberByPlan = new Map<string, number>();

      for (const d of details) {
        for (const p of d.plans) {
          incNumberByPlan.set(p.id, d.number);
          items.push({
            id: p.id,
            number: p.number,
            incidentId: d.id,
            incidentNumber: d.number,
            incidentTitle: d.title,
            action: p.action,
            risk: (p.risk as "low" | "medium" | "high") ?? "medium",
            status: (p.status as DomainStatus) ?? "proposed",
          });
        }
      }
      setQueue(items);

      const activeId = requestedPlanId ?? items[0]?.id ?? null;
      if (activeId) {
        const plan = await client.getPlan(activeId);
        setSelectedPlan(toReviewData(plan, incNumberByPlan.get(activeId) ?? 0));
      } else {
        setSelectedPlan(null);
      }
    } catch (err) {
      if (err instanceof ApiProblemError) {
        setError({ message: err.detail, code: err.code });
      } else {
        setError({ message: "Couldn't load approvals", code: "network_error" });
      }
    } finally {
      setLoading(false);
    }
  }, [client, requestedPlanId, token]);

  React.useEffect(() => {
    void load();
  }, [load]);

  const canApprove = user?.role === "approver" || user?.role === "admin";

  const handleDecision = async (
    planId: string,
    decision: "approve" | "request_changes",
    comment: string
  ) => {
    try {
      if (decision === "approve") {
        const res = await client.approvePlan(planId, comment || undefined);
        toast.success(
          res.ready_to_execute
            ? "Quorum reached — execution queued"
            : `Approval recorded (${res.approvals_count} of ${res.requires_approvers})`
        );
      } else {
        await client.rejectPlan(planId, comment);
        toast.info("Changes requested — incident transitioned to rejected");
      }
      void load();
    } catch (err) {
      if (err instanceof ApiProblemError) {
        toast.error(`${err.detail} (${err.code})`);
      } else {
        toast.error("Failed to record review decision");
      }
    }
  };

  return (
    <ApprovalsView
      queue={queue}
      selectedPlan={selectedPlan}
      currentUserId={user?.id ?? null}
      canApprove={canApprove}
      loading={loading}
      error={error}
      onSelectPlan={(planId) => router.replace(`/approvals?plan=${planId}`)}
      onSubmitDecision={(id, dec, comment) => void handleDecision(id, dec, comment)}
      onRetry={() => void load()}
    />
  );
}

export default function ApprovalsPage() {
  return (
    <React.Suspense fallback={<div className="p-6 text-body text-muted-foreground">Loading...</div>}>
      <ApprovalsContainer />
    </React.Suspense>
  );
}
