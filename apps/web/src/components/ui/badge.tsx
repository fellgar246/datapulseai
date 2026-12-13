import * as React from "react";
import { cva, type VariantProps } from "class-variance-authority";

import { cn } from "@/lib/utils";

const badgeVariants = cva(
  "inline-flex items-center gap-1.5 rounded-control border px-2 py-0.5 text-caption font-medium whitespace-nowrap",
  {
    variants: {
      variant: {
        default: "border-transparent bg-primary text-primary-foreground",
        secondary: "border-border bg-secondary text-secondary-foreground",
        outline: "border-border bg-background text-foreground",
        healthy: "border-transparent bg-status-healthy-bg text-status-healthy",
        warning: "border-transparent bg-status-warning-bg text-status-warning",
        high: "border-transparent bg-status-high-bg text-status-high",
        critical: "border-transparent bg-status-critical-bg text-status-critical",
        "critical-solid": "border-transparent bg-status-critical text-status-critical-foreground",
        info: "border-transparent bg-status-info-bg text-status-info",
        neutral: "border-transparent bg-status-neutral-bg text-status-neutral",
      },
    },
    defaultVariants: {
      variant: "secondary",
    },
  }
);

export interface BadgeProps
  extends React.HTMLAttributes<HTMLSpanElement>,
    VariantProps<typeof badgeVariants> {}

export function Badge({ className, variant, ...props }: BadgeProps) {
  return <span className={cn(badgeVariants({ variant }), className)} {...props} />;
}
