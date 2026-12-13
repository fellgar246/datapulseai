export interface SparklinePoint {
  value: number;
  anomaly?: boolean;
}

export function Sparkline({
  data,
  label = "Trend sparkline",
}: {
  data: SparklinePoint[];
  label?: string;
}) {
  if (data.length < 2) {
    return (
      <span className="text-caption text-muted-foreground">Not enough data</span>
    );
  }
  const width = 120;
  const height = 28;
  const values = data.map((d) => d.value);
  const min = Math.min(...values);
  const max = Math.max(...values);
  const span = max - min || 1;

  const coords = data.map((d, idx) => {
    const x = (idx / (data.length - 1)) * (width - 8) + 4;
    const y = height - 4 - ((d.value - min) / span) * (height - 8);
    return { x, y, anomaly: d.anomaly };
  });

  const path = coords
    .map((pt, idx) => `${idx === 0 ? "M" : "L"}${pt.x.toFixed(1)},${pt.y.toFixed(1)}`)
    .join(" ");

  return (
    <svg
      width={width}
      height={height}
      viewBox={`0 0 ${width} ${height}`}
      role="img"
      aria-label={label}
      className="overflow-visible text-chart-1"
    >
      <path d={path} fill="none" stroke="currentColor" strokeWidth="1.5" />
      {coords.map(
        (pt, idx) =>
          pt.anomaly && (
            <circle
              key={idx}
              cx={pt.x}
              cy={pt.y}
              r="3"
              className="fill-status-critical"
            />
          )
      )}
    </svg>
  );
}
