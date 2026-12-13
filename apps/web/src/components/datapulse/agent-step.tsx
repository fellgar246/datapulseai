"use client";

import * as React from "react";
import { Check, ChevronDown, ChevronRight, Copy, X } from "lucide-react";

import { Badge, type BadgeProps } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";

export type AgentStepType = "reason" | "tool" | "hypothesis" | "error";

export interface AgentStepProps {
  type: AgentStepType;
  title: string;
  duration: string;
  input?: unknown;
  output?: unknown;
  verified?: boolean | null;
  defaultOpen?: boolean;
}

const STEP_BADGE: Record<AgentStepType, { label: string; variant: NonNullable<BadgeProps["variant"]> }> = {
  reason: { label: "Reason", variant: "neutral" },
  tool: { label: "Tool", variant: "info" },
  hypothesis: { label: "Hypothesis", variant: "healthy" },
  error: { label: "Error", variant: "critical" },
};

export function AgentStep({
  type,
  title,
  duration,
  input,
  output,
  verified,
  defaultOpen = false,
}: AgentStepProps) {
  const [open, setOpen] = React.useState(defaultOpen);
  const [copied, setCopied] = React.useState(false);
  const cfg = STEP_BADGE[type];

  const handleCopy = async () => {
    const text = JSON.stringify(output ?? input ?? {}, null, 2);
    if (navigator.clipboard) {
      await navigator.clipboard.writeText(text);
    }
    setCopied(true);
    setTimeout(() => setCopied(false), 1500);
  };

  return (
    <div className="rounded-card border border-border bg-card">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
        className="flex w-full items-center gap-2 px-3 py-2 text-left hover:bg-accent"
      >
        {open ? (
          <ChevronDown className="h-4 w-4 shrink-0 text-muted-foreground" strokeWidth={1.5} aria-hidden="true" />
        ) : (
          <ChevronRight className="h-4 w-4 shrink-0 text-muted-foreground" strokeWidth={1.5} aria-hidden="true" />
        )}
        <Badge variant={cfg.variant}>{cfg.label}</Badge>
        <span className="flex-1 truncate font-mono text-caption text-foreground">{title}</span>
        {verified === true && (
          <Badge variant="healthy">
            <Check className="h-3 w-3" strokeWidth={1.5} aria-hidden="true" />
            <span>Verified</span>
          </Badge>
        )}
        {verified === false && (
          <Badge variant="critical">
            <X className="h-3 w-3" strokeWidth={1.5} aria-hidden="true" />
            <span>Invalid</span>
          </Badge>
        )}
        <span className="shrink-0 font-mono text-caption tabular-nums text-muted-foreground">
          {duration}
        </span>
      </button>

      {open && (input !== undefined || output !== undefined) && (
        <div className="flex flex-col gap-3 border-t border-border bg-muted p-3">
          {input !== undefined && (
            <div>
              <div className="label-caps mb-1">Input</div>
              <pre className="overflow-x-auto rounded-control border border-border bg-background p-2 font-mono text-caption text-foreground">
                {JSON.stringify(input, null, 2)}
              </pre>
            </div>
          )}
          {output !== undefined && (
            <div>
              <div className="mb-1 flex items-center justify-between">
                <span className="label-caps">Output</span>
                <Button type="button" variant="ghost" size="sm" onClick={handleCopy}>
                  <Copy className="h-3.5 w-3.5" strokeWidth={1.5} aria-hidden="true" />
                  <span>{copied ? "Copied" : "Copy"}</span>
                </Button>
              </div>
              <pre className="overflow-x-auto rounded-control border border-border bg-background p-2 font-mono text-caption text-foreground">
                {JSON.stringify(output, null, 2)}
              </pre>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
