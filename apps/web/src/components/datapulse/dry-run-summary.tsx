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
}

export function DryRunSummary({
  rowsAffected,
  metricDiffs,
  passedChecks,
  failedChecks,
}: DryRunSummaryProps) {
  return (
    <Card>
      <CardHeader>
        <div className="flex items-center justify-between gap-2">
          <CardTitle>Sandbox dry-run</CardTitle>
          <Badge variant={failedChecks === 0 ? "healthy" : "critical"}>
            {failedChecks === 0 ? (
              <Check className="h-3.5 w-3.5" strokeWidth={1.5} aria-hidden="true" />
            ) : (
              <X className="h-3.5 w-3.5" strokeWidth={1.5} aria-hidden="true" />
            )}
            <span>
              {passedChecks} passed · {failedChecks} failed
            </span>
          </Badge>
        </div>
      </CardHeader>
      <CardContent className="flex flex-col gap-2">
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
