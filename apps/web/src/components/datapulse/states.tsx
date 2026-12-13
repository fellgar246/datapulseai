import * as React from "react";
import { AlertCircle, BarChart3, Inbox, Lock, Radio, RefreshCw } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";

export function EmptyState({
  title,
  description,
  action,
}: {
  title: string;
  description: string;
  action?: React.ReactNode;
}) {
  return (
    <Card>
      <CardContent className="flex flex-col items-center gap-2 p-8 text-center">
        <Inbox className="h-6 w-6 text-muted-foreground" strokeWidth={1.5} aria-hidden="true" />
        <h3 className="text-body-strong text-foreground">{title}</h3>
        <p className="max-w-md text-caption text-muted-foreground">{description}</p>
        {action && <div className="mt-2">{action}</div>}
      </CardContent>
    </Card>
  );
}

export function InsufficientDataState({
  observed,
  required,
}: {
  observed: number;
  required: number;
}) {
  return (
    <Card>
      <CardContent className="flex items-center gap-3 p-4">
        <BarChart3 className="h-5 w-5 text-muted-foreground" strokeWidth={1.5} aria-hidden="true" />
        <p className="text-body text-muted-foreground">
          Not enough data to display a trend ({observed} of {required} runs).
        </p>
      </CardContent>
    </Card>
  );
}

export function ErrorState({
  message,
  code,
  onRetry,
}: {
  message: string;
  code: string;
  onRetry?: () => void;
}) {
  return (
    <Card role="alert">
      <CardContent className="flex flex-wrap items-center justify-between gap-3 p-4">
        <div className="flex items-center gap-2">
          <AlertCircle className="h-5 w-5 text-status-critical" strokeWidth={1.5} aria-hidden="true" />
          <span className="text-body text-foreground">
            {message}{" "}
            <code className="font-mono text-caption text-muted-foreground">({code})</code>
          </span>
        </div>
        {onRetry && (
          <Button type="button" variant="outline" size="sm" onClick={onRetry}>
            <RefreshCw className="h-3.5 w-3.5" strokeWidth={1.5} aria-hidden="true" />
            <span>Retry</span>
          </Button>
        )}
      </CardContent>
    </Card>
  );
}

export function NoPermissionState({ requiredRole }: { requiredRole: string }) {
  return (
    <Card>
      <CardContent className="flex items-center gap-3 p-4">
        <Lock className="h-5 w-5 text-muted-foreground" strokeWidth={1.5} aria-hidden="true" />
        <p className="text-body text-muted-foreground">
          This view requires the <code className="font-mono text-foreground">{requiredRole}</code>{" "}
          role.
        </p>
      </CardContent>
    </Card>
  );
}

export function LiveIndicator({
  live,
  updatedAgo,
}: {
  live: boolean;
  updatedAgo?: string;
}) {
  return live ? (
    <Badge variant="healthy">
      <Radio className="h-3.5 w-3.5" strokeWidth={1.5} aria-hidden="true" />
      <span>Live</span>
    </Badge>
  ) : (
    <Badge variant="neutral">
      <span>Updated {updatedAgo ?? "3 min ago"}</span>
    </Badge>
  );
}

export function LoadingTableSkeleton({ rows = 3 }: { rows?: number }) {
  return (
    <div className="flex flex-col gap-2 rounded-card border border-border bg-card p-4" aria-busy="true">
      {Array.from({ length: rows }).map((_, idx) => (
        <Skeleton key={idx} className="h-7 w-full" />
      ))}
    </div>
  );
}
