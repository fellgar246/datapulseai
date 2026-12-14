export interface ChartSeries {
  labelColumn: string | null;
  valueColumn: string;
  points: { label: string; value: number }[];
  /** Rows left out because the chart shows at most `maxPoints`. */
  omitted: number;
}

function toNumber(value: unknown): number | null {
  if (typeof value === "number") return Number.isFinite(value) ? value : null;
  if (typeof value === "string" && value.trim() !== "") {
    const parsed = Number(value);
    return Number.isFinite(parsed) ? parsed : null;
  }
  return null;
}

/**
 * Choose what to plot from a query result: the first numeric column as the value,
 * labelled by the first non-numeric column (or by the first column when every column
 * is numeric, or by row number when there is only one). Returns null when no column is
 * numeric.
 */
export function buildChartSeries(
  columns: string[],
  rows: unknown[][],
  maxPoints = 50
): ChartSeries | null {
  if (rows.length === 0) return null;
  const numeric = columns.map((_, idx) =>
    rows.every((row) => row[idx] === null || row[idx] === undefined || toNumber(row[idx]) !== null) &&
    rows.some((row) => toNumber(row[idx]) !== null)
  );
  const labelIdx = numeric.findIndex((isNumeric) => !isNumeric);
  let valueIdx: number;
  let labelColumnIdx: number | null;
  if (labelIdx >= 0) {
    valueIdx = numeric.findIndex((isNumeric) => isNumeric);
    labelColumnIdx = labelIdx;
  } else if (columns.length >= 2) {
    labelColumnIdx = 0;
    valueIdx = 1;
  } else {
    labelColumnIdx = null;
    valueIdx = 0;
  }
  if (valueIdx < 0) return null;

  const shown = rows.slice(0, maxPoints);
  return {
    labelColumn: labelColumnIdx === null ? null : columns[labelColumnIdx],
    valueColumn: columns[valueIdx],
    points: shown.map((row, i) => ({
      label: labelColumnIdx === null ? String(i + 1) : String(row[labelColumnIdx] ?? "NULL"),
      value: toNumber(row[valueIdx]) ?? 0,
    })),
    omitted: rows.length - shown.length,
  };
}

export interface ResultChartProps {
  columns: string[];
  rows: unknown[][];
}

/** Bar chart of a SQL result, for a quick visual check of the numbers. */
export function ResultChart({ columns, rows }: ResultChartProps) {
  const series = buildChartSeries(columns, rows);
  if (!series) {
    return (
      <p className="text-body text-muted-foreground">
        Nothing to chart: the result has no numeric column.
      </p>
    );
  }

  const width = 640;
  const height = 240;
  const padX = 48;
  const padTop = 12;
  const padBottom = 36;
  const values = series.points.map((p) => p.value);
  const min = Math.min(0, ...values);
  const max = Math.max(0, ...values);
  const span = max - min || 1;
  const plotW = width - padX - 8;
  const plotH = height - padTop - padBottom;
  const slot = plotW / series.points.length;
  const barW = Math.max(2, slot * 0.7);
  const toY = (v: number) => padTop + ((max - v) / span) * plotH;
  const zeroY = toY(0);
  const labelEvery = Math.ceil(series.points.length / 12);
  const fmt = (v: number) => v.toLocaleString("en-US", { maximumFractionDigits: 2 });

  return (
    <figure className="flex flex-col gap-2">
      <svg
        viewBox={`0 0 ${width} ${height}`}
        role="img"
        aria-label={`Bar chart of ${series.valueColumn}${
          series.labelColumn ? ` by ${series.labelColumn}` : ""
        }, ${series.points.length} bars`}
        className="h-64 w-full"
      >
        <text x={padX - 6} y={padTop + 4} textAnchor="end" className="fill-muted-foreground text-caption">
          {fmt(max)}
        </text>
        <text x={padX - 6} y={padTop + plotH} textAnchor="end" className="fill-muted-foreground text-caption">
          {fmt(min)}
        </text>
        <line x1={padX} x2={width - 8} y1={zeroY} y2={zeroY} className="stroke-border" />
        {series.points.map((p, i) => {
          const x = padX + i * slot + (slot - barW) / 2;
          const y = Math.min(toY(p.value), zeroY);
          const h = Math.max(1, Math.abs(toY(p.value) - zeroY));
          return (
            <g key={`${p.label}-${i}`}>
              <rect x={x} y={y} width={barW} height={h} className="fill-chart-1">
                <title>{`${p.label}: ${fmt(p.value)}`}</title>
              </rect>
              {i % labelEvery === 0 && (
                <text
                  x={x + barW / 2}
                  y={height - padBottom + 16}
                  textAnchor="middle"
                  className="fill-muted-foreground text-caption"
                >
                  {p.label.length > 12 ? `${p.label.slice(0, 11)}…` : p.label}
                </text>
              )}
            </g>
          );
        })}
      </svg>
      <figcaption className="text-caption text-muted-foreground">
        <span className="font-mono">{series.valueColumn}</span>
        {series.labelColumn && (
          <>
            {" "}by <span className="font-mono">{series.labelColumn}</span>
          </>
        )}
        {series.omitted > 0 && ` · first ${series.points.length} rows (${series.omitted} more not shown)`}
      </figcaption>
    </figure>
  );
}
