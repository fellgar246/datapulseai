import { cn } from "@/lib/utils";

export type HealthState = "healthy" | "warning" | "critical" | "unknown";

const HEALTH_CONFIG: Record<HealthState, { dotClass: string; defaultLabel: string }> = {
  healthy: { dotClass: "bg-status-healthy", defaultLabel: "Healthy" },
  warning: { dotClass: "bg-status-warning", defaultLabel: "Warning" },
  critical: { dotClass: "bg-status-critical", defaultLabel: "Critical" },
  unknown: { dotClass: "bg-status-neutral", defaultLabel: "Unknown" },
};

export function HealthDot({
  state,
  label,
}: {
  state: HealthState;
  label?: string;
}) {
  const cfg = HEALTH_CONFIG[state];
  const text = label ?? cfg.defaultLabel;
  return (
    <span className="inline-flex items-center gap-1.5 text-caption text-foreground">
      <span className={cn("h-2 w-2 shrink-0 rounded-full", cfg.dotClass)} aria-hidden="true" />
      <span>{text}</span>
    </span>
  );
}
