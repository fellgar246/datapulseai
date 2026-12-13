"use client";

import { FlaskConical, Play, Power } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import {
  EmptyState,
  ErrorState,
  LoadingTableSkeleton,
} from "@/components/datapulse/states";

export interface SimulatorScenarioItem {
  id: string;
  title: string;
  mutation: string;
  target: string;
  state: "inactive" | "scheduled" | "active" | "ended";
}

export interface SimulatorViewProps {
  currentTick: number | null;
  scenarios: SimulatorScenarioItem[];
  canControl: boolean;
  busy?: boolean;
  loading?: boolean;
  error?: { message: string; code: string } | null;
  onActivate: (id: string) => void;
  onDeactivate: (id: string) => void;
  onAdvanceTicks: (count: number) => void;
  onRetry?: () => void;
}

export function SimulatorView({
  currentTick,
  scenarios,
  canControl,
  busy = false,
  loading = false,
  error = null,
  onActivate,
  onDeactivate,
  onAdvanceTicks,
  onRetry,
}: SimulatorViewProps) {
  return (
    <div className="flex flex-col gap-5">
      {/* UI-SIM-01: Demo panel banner */}
      <Card className="border-status-info bg-status-info-bg">
        <CardContent className="flex items-center gap-2 p-3 text-body-strong text-status-info">
          <FlaskConical className="h-4 w-4 shrink-0" strokeWidth={1.5} aria-hidden="true" />
          <span>Simulation controls · affects only synthetic data</span>
        </CardContent>
      </Card>

      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-display text-foreground">ShopFlow simulator</h1>
          <p className="text-caption text-muted-foreground">
            Inject realistic data faults and advance the simulated clock to observe detection.
          </p>
        </div>

        {/* UI-SIM-03: Clock control */}
        <div className="flex flex-wrap items-center gap-2">
          <Badge variant="secondary">
            <span className="font-mono tabular-nums">
              Tick {currentTick !== null ? currentTick : "—"}
            </span>
          </Badge>
          {canControl && (
            <>
              {[1, 6, 24].map((n) => (
                <Button
                  key={n}
                  type="button"
                  variant="outline"
                  size="sm"
                  disabled={busy}
                  onClick={() => onAdvanceTicks(n)}
                >
                  <Play className="h-3.5 w-3.5" strokeWidth={1.5} aria-hidden="true" />
                  <span className="font-mono">+{n}</span>
                </Button>
              ))}
            </>
          )}
        </div>
      </div>

      {error ? (
        <ErrorState message={error.message} code={error.code} onRetry={onRetry} />
      ) : loading ? (
        <LoadingTableSkeleton rows={4} />
      ) : scenarios.length === 0 ? (
        <EmptyState
          title="No scenarios registered"
          description="Check the simulator catalog configuration."
        />
      ) : (
        /* UI-SIM-02: Scenario cards (no ground truth shown) */
        <div className="grid grid-cols-1 gap-4 md:grid-cols-2 lg:grid-cols-3">
          {scenarios.map((sc) => {
            const isActive = sc.state === "active" || sc.state === "scheduled";
            return (
              <Card key={sc.id}>
                <CardHeader>
                  <div className="flex items-center justify-between gap-2">
                    <Badge variant={isActive ? "critical" : "neutral"}>{sc.state}</Badge>
                    <Badge variant="secondary">
                      <span className="font-mono">{sc.mutation}</span>
                    </Badge>
                  </div>
                  <CardTitle className="mt-1">{sc.title}</CardTitle>
                </CardHeader>
                <CardContent className="flex items-center justify-between gap-2">
                  <code className="truncate font-mono text-caption text-muted-foreground">
                    {sc.target}
                  </code>
                  {canControl && (
                    <Button
                      type="button"
                      size="sm"
                      variant={isActive ? "destructive" : "default"}
                      disabled={busy}
                      onClick={() => (isActive ? onDeactivate(sc.id) : onActivate(sc.id))}
                    >
                      <Power className="h-3.5 w-3.5" strokeWidth={1.5} aria-hidden="true" />
                      <span>{isActive ? "Deactivate" : "Activate"}</span>
                    </Button>
                  )}
                </CardContent>
              </Card>
            );
          })}
        </div>
      )}
    </div>
  );
}
