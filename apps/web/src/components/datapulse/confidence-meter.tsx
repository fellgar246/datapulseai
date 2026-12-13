import { Progress } from "@/components/ui/progress";

export function ConfidenceMeter({
  value,
  minConfidence = 0.5,
}: {
  value: number;
  minConfidence?: number;
}) {
  const pct = Math.max(0, Math.min(100, Math.round(value * 100)));
  const low = value < minConfidence;

  return (
    <div className="flex flex-col gap-1.5">
      <div className="flex items-center justify-between gap-2 text-caption">
        <span className="text-muted-foreground">Confidence</span>
        <span className="font-mono font-medium tabular-nums text-foreground">
          {value.toFixed(2)} ({pct}%)
        </span>
      </div>
      <Progress
        value={pct}
        label="Hypothesis confidence"
        indicatorClassName={low ? "bg-status-warning" : "bg-status-healthy"}
      />
      {low && (
        <span className="text-caption text-status-warning">
          Low confidence: escalated for human review
        </span>
      )}
    </div>
  );
}
