import {
  CircleAlert,
  CircleArrowRight,
  CircleCheck,
  CircleDot,
  CircleHelp,
  CircleX,
  Loader,
  TriangleAlert,
  Undo2,
} from "lucide-react";

import { Badge, type BadgeProps } from "@/components/ui/badge";

export type DomainStatus =
  | "open"
  | "triaging"
  | "investigating"
  | "proposed"
  | "approved"
  | "executing"
  | "executed"
  | "verifying"
  | "resolved"
  | "rolled_back"
  | "escalated"
  | "rejected"
  | "healthy"
  | "warning"
  | "critical"
  | "passed"
  | "failed"
  | "unknown";

interface StatusConfig {
  label: string;
  variant: NonNullable<BadgeProps["variant"]>;
  icon: typeof CircleDot;
  animate?: boolean;
}

const STATUS_MAP: Record<DomainStatus, StatusConfig> = {
  open: { label: "Open", variant: "info", icon: CircleDot },
  triaging: { label: "Triaging", variant: "info", icon: CircleDot },
  investigating: { label: "Investigating", variant: "info", icon: Loader, animate: true },
  proposed: { label: "Proposed", variant: "warning", icon: CircleAlert },
  approved: { label: "Approved", variant: "info", icon: CircleArrowRight },
  executing: { label: "Executing", variant: "info", icon: CircleArrowRight },
  executed: { label: "Executed", variant: "healthy", icon: CircleCheck },
  verifying: { label: "Verifying", variant: "info", icon: CircleArrowRight },
  resolved: { label: "Resolved", variant: "healthy", icon: CircleCheck },
  rolled_back: { label: "Rolled back", variant: "critical", icon: Undo2 },
  escalated: { label: "Escalated", variant: "high", icon: TriangleAlert },
  rejected: { label: "Rejected", variant: "neutral", icon: CircleX },
  healthy: { label: "Healthy", variant: "healthy", icon: CircleCheck },
  warning: { label: "Warning", variant: "warning", icon: CircleAlert },
  critical: { label: "Critical", variant: "critical", icon: TriangleAlert },
  passed: { label: "Passed", variant: "healthy", icon: CircleCheck },
  failed: { label: "Failed", variant: "critical", icon: CircleX },
  unknown: { label: "Unknown", variant: "neutral", icon: CircleHelp },
};

export function StatusBadge({ status }: { status: DomainStatus }) {
  // Statuses come from the API as plain strings; an unexpected one must not crash the page.
  const cfg = STATUS_MAP[status] ?? STATUS_MAP.unknown;
  const Icon = cfg.icon;
  return (
    <Badge variant={cfg.variant}>
      <Icon
        className={cfg.animate ? "h-3.5 w-3.5 animate-spin" : "h-3.5 w-3.5"}
        strokeWidth={1.5}
        aria-hidden="true"
      />
      <span>{cfg.label}</span>
    </Badge>
  );
}
