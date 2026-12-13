"use client";

import * as React from "react";

import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

export interface DiffLine {
  kind: "context" | "added" | "removed";
  text: string;
}

export function DiffViewer({ lines }: { lines: DiffLine[] }) {
  const [mode, setMode] = React.useState<"unified" | "split">("unified");
  const added = lines.filter((l) => l.kind === "added").length;
  const removed = lines.filter((l) => l.kind === "removed").length;

  return (
    <div className="overflow-hidden rounded-card border border-border bg-card">
      <div className="flex items-center justify-between border-b border-border bg-muted px-3 py-1.5">
        <div className="flex items-center gap-2 font-mono text-caption tabular-nums">
          <span className="text-status-healthy">+{added}</span>
          <span className="text-status-critical">−{removed}</span>
        </div>
        <div className="flex items-center gap-1" role="group" aria-label="Diff view mode">
          <Button
            type="button"
            variant={mode === "unified" ? "secondary" : "ghost"}
            size="sm"
            onClick={() => setMode("unified")}
          >
            Unified
          </Button>
          <Button
            type="button"
            variant={mode === "split" ? "secondary" : "ghost"}
            size="sm"
            onClick={() => setMode("split")}
          >
            Split
          </Button>
        </div>
      </div>

      {mode === "unified" ? (
        <pre className="overflow-x-auto p-3 font-mono text-caption">
          {lines.map((line, idx) => (
            <div
              key={idx}
              className={cn(
                "px-2 py-0.5",
                line.kind === "added" && "bg-status-healthy-bg text-status-healthy",
                line.kind === "removed" && "bg-status-critical-bg text-status-critical",
                line.kind === "context" && "text-foreground"
              )}
            >
              {line.kind === "added" ? "+ " : line.kind === "removed" ? "- " : "  "}
              {line.text}
            </div>
          ))}
        </pre>
      ) : (
        <div className="grid grid-cols-2 divide-x divide-border font-mono text-caption">
          <div className="p-3">
            {lines
              .filter((l) => l.kind !== "added")
              .map((line, idx) => (
                <div
                  key={idx}
                  className={cn(
                    "px-2 py-0.5",
                    line.kind === "removed" && "bg-status-critical-bg text-status-critical"
                  )}
                >
                  {line.text}
                </div>
              ))}
          </div>
          <div className="p-3">
            {lines
              .filter((l) => l.kind !== "removed")
              .map((line, idx) => (
                <div
                  key={idx}
                  className={cn(
                    "px-2 py-0.5",
                    line.kind === "added" && "bg-status-healthy-bg text-status-healthy"
                  )}
                >
                  {line.text}
                </div>
              ))}
          </div>
        </div>
      )}
    </div>
  );
}
