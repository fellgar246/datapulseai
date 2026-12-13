import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";

export interface TimeSeriesPoint {
  label: string;
  value: number;
  expectedMin?: number;
  expectedMax?: number;
  anomaly?: boolean;
  annotation?: string;
}

export interface TimeSeriesChartProps {
  title: string;
  unit: string;
  points: TimeSeriesPoint[];
  minWarmupPoints?: number;
}

export function TimeSeriesChart({
  title,
  unit,
  points,
  minWarmupPoints = 6,
}: TimeSeriesChartProps) {
  if (points.length < minWarmupPoints) {
    return (
      <Card>
        <CardHeader>
          <CardTitle>{title}</CardTitle>
          <CardDescription>{unit}</CardDescription>
        </CardHeader>
        <CardContent>
          <p className="text-body text-muted-foreground">
            Not enough data to display a trend ({points.length} of {minWarmupPoints} runs).
          </p>
        </CardContent>
      </Card>
    );
  }

  const width = 480;
  const height = 140;
  const pad = 16;
  const allVals = points.flatMap((p) =>
    [p.value, p.expectedMin, p.expectedMax].filter((v): v is number => v !== undefined)
  );
  const minVal = Math.min(0, ...allVals);
  const maxVal = Math.max(...allVals);
  const span = maxVal - minVal || 1;

  const toX = (idx: number) =>
    pad + (idx / (points.length - 1)) * (width - pad * 2);
  const toY = (v: number) =>
    height - pad - ((v - minVal) / span) * (height - pad * 2);

  const linePath = points
    .map((p, i) => `${i === 0 ? "M" : "L"}${toX(i).toFixed(1)},${toY(p.value).toFixed(1)}`)
    .join(" ");

  const hasBand = points.every(
    (p) => p.expectedMin !== undefined && p.expectedMax !== undefined
  );
  const bandPath = hasBand
    ? [
        ...points.map(
          (p, i) => `${i === 0 ? "M" : "L"}${toX(i).toFixed(1)},${toY(p.expectedMax!).toFixed(1)}`
        ),
        ...points
          .slice()
          .reverse()
          .map((p, revIdx) => {
            const idx = points.length - 1 - revIdx;
            return `L${toX(idx).toFixed(1)},${toY(p.expectedMin!).toFixed(1)}`;
          }),
        "Z",
      ].join(" ")
    : null;

  const anomalyCount = points.filter((p) => p.anomaly).length;
  const latest = points[points.length - 1];

  return (
    <Card>
      <CardHeader>
        <div className="flex items-center justify-between gap-2">
          <CardTitle>{title}</CardTitle>
          <span className="font-mono text-caption tabular-nums text-muted-foreground">{unit}</span>
        </div>
        <CardDescription>
          Latest: <span className="font-mono tabular-nums text-foreground">{latest.value}</span> ·{" "}
          {anomalyCount} anomal{anomalyCount === 1 ? "y" : "ies"} detected
        </CardDescription>
      </CardHeader>
      <CardContent>
        <svg
          viewBox={`0 0 ${width} ${height}`}
          role="img"
          aria-label={`${title} (${unit}): latest value ${latest.value}, ${anomalyCount} anomalies`}
          className="h-36 w-full"
        >
          {bandPath && <path d={bandPath} className="fill-muted opacity-60" />}
          {points.map(
            (p, i) =>
              p.annotation && (
                <line
                  key={`ann-${i}`}
                  x1={toX(i)}
                  y1={pad}
                  x2={toX(i)}
                  y2={height - pad}
                  strokeDasharray="3 3"
                  className="stroke-status-warning"
                />
              )
          )}
          <path d={linePath} fill="none" strokeWidth="2" className="stroke-chart-1" />
          {points.map(
            (p, i) =>
              p.anomaly && (
                <circle
                  key={`anom-${i}`}
                  cx={toX(i)}
                  cy={toY(p.value)}
                  r="4"
                  className="fill-status-critical"
                />
              )
          )}
        </svg>
      </CardContent>
    </Card>
  );
}
