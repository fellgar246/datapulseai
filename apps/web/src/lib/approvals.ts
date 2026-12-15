import type { PlanReviewData } from "@/components/datapulse/approvals";
import type { MetricDiff } from "@/components/datapulse/dry-run-summary";

/** Map a plan's stored `dry_run` summary to what the approvals view shows. */
export function parseDryRun(raw: Record<string, unknown> | null): PlanReviewData["dryRun"] {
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
    error: typeof raw.error === "string" && raw.error ? raw.error : null,
  };
}

/**
 * The incident number to show for a plan. The approvals queue only lists incidents
 * still in `proposed`; once a plan is approved its incident moves on, so its number is
 * fetched instead of falling back to 0.
 */
export async function incidentNumberForPlan(
  plan: { id: string; incident_id: string },
  knownNumbers: ReadonlyMap<string, number>,
  getIncident: (incidentId: string) => Promise<{ number: number }>
): Promise<number> {
  const known = knownNumbers.get(plan.id);
  if (known !== undefined) return known;
  return (await getIncident(plan.incident_id)).number;
}
