import { cn } from "@/lib/utils";

export type SeverityLevel = "low" | "medium" | "high" | "critical";

const SEVERITY_CONFIG: Record<
  SeverityLevel,
  { bars: number; label: string; containerClass: string }
> = {
  low: {
    bars: 1,
    label: "Low",
    containerClass: "text-status-neutral border-transparent bg-transparent",
  },
  medium: {
    bars: 2,
    label: "Medium",
    containerClass: "text-status-warning border-transparent bg-transparent",
  },
  high: {
    bars: 3,
    label: "High",
    containerClass: "text-status-high border-transparent bg-status-high-bg",
  },
  critical: {
    bars: 4,
    label: "Critical",
    containerClass: "text-status-critical-foreground border-transparent bg-status-critical",
  },
};

export function SeverityBadge({ severity }: { severity: SeverityLevel }) {
  const cfg = SEVERITY_CONFIG[severity];
  return (
    <span
      className={cn(
        "inline-flex items-center gap-1.5 rounded-control border px-2 py-0.5 text-caption font-medium whitespace-nowrap",
        cfg.containerClass
      )}
    >
      <svg
        width="14"
        height="14"
        viewBox="0 0 14 14"
        fill="none"
        aria-hidden="true"
        className="shrink-0"
      >
        {[1, 2, 3, 4].map((bar) => {
          const height = 2 + bar * 2.5;
          const y = 13 - height;
          const x = 1 + (bar - 1) * 3.2;
          return (
            <rect
              key={bar}
              x={x}
              y={y}
              width="2.2"
              height={height}
              rx="0.6"
              fill="currentColor"
              opacity={bar <= cfg.bars ? 1 : 0.25}
            />
          );
        })}
      </svg>
      <span>{cfg.label}</span>
    </span>
  );
}
