import { Check, X } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";

export interface MetricDiff {
  name: string;
  before: string;
  after: string;
}

export interface DryRunSummaryProps {
  rowsAffected: number;
  metricDiffs: MetricDiff[];
  passedChecks: number;
  failedChecks: number;
  /** Overall verdict; defaults to "no failing checks" when omitted. */
  passed?: boolean;
  /** Why the dry-run could not complete, such as a statement that failed to run. */
  error?: string | null;
}

export function DryRunSummary({
  rowsAffected,
  metricDiffs,
  passedChecks,
  failedChecks,
  passed = failedChecks === 0,
  error = null,
}: DryRunSummaryProps) {
  const ok = passed && !error;
  return (
    <Card>
      <CardHeader>
        <div className="flex items-center justify-between gap-2">
          <CardTitle>Sandbox dry-run</CardTitle>
          <Badge variant={ok ? "healthy" : "critical"}>
            {ok ? (
              <Check className="h-3.5 w-3.5" strokeWidth={1.5} aria-hidden="true" />
            ) : (
              <X className="h-3.5 w-3.5" strokeWidth={1.5} aria-hidden="true" />
            )}
            <span>
              {ok ? "Passed" : "Failed"} · {passedChecks} passed · {failedChecks} failed
            </span>
          </Badge>
        </div>
      </CardHeader>
      <CardContent className="flex flex-col gap-2">
        {error && (
          <div
            role="alert"
            className="rounded-control border border-status-critical bg-status-critical-bg p-3 text-caption text-status-critical"
          >
            <span className="font-medium">The dry-run could not complete: </span>
            <span className="break-words font-mono">{error}</span>
          </div>
        )}
        {!ok && !error && failedChecks > 0 && (
          <p className="text-caption text-status-critical">
            {failedChecks} quality {failedChecks === 1 ? "check still fails" : "checks still fail"}{" "}
            after the change.
          </p>
        )}
        <div className="flex items-center justify-between text-body">
          <span className="text-muted-foreground">Rows affected</span>
          <span className="font-mono font-medium tabular-nums text-foreground">
            {rowsAffected.toLocaleString("en-US")}
          </span>
        </div>
        {metricDiffs.map((diff) => (
          <div key={diff.name} className="flex items-center justify-between text-body">
            <span className="font-mono text-caption text-muted-foreground">{diff.name}</span>
            <span className="font-mono text-caption tabular-nums text-foreground">
              {diff.before} → {diff.after}
            </span>
          </div>
        ))}
      </CardContent>
    </Card>
  );
}
