"use client";

import * as React from "react";
import Link from "next/link";
import { ArrowDown, ArrowRight, Bot, Loader, RefreshCw } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { AgentStep, type AgentStepType } from "@/components/datapulse/agent-step";
import { EvidenceItem, type EvidenceItemProps } from "@/components/datapulse/evidence-item";
import { HypothesisCard } from "@/components/datapulse/hypothesis-card";
import { PropertiesPanel } from "@/components/datapulse/properties-panel";
import { SeverityBadge, type SeverityLevel } from "@/components/datapulse/severity-badge";
import {
  EmptyState,
  LiveIndicator,
} from "@/components/datapulse/states";
import { StatusBadge, type DomainStatus } from "@/components/datapulse/status-badge";
import { Timeline, type TimelineEntry } from "@/components/datapulse/timeline";
import { cn } from "@/lib/utils";

export type DetailTab = "summary" | "investigation" | "evidence" | "lineage" | "timeline";

export interface LiveAgentStepItem {
  id: string;
  type: AgentStepType;
  title: string;
  duration: string;
  input?: unknown;
  output?: unknown;
  verified?: boolean | null;
}

export interface IncidentHypothesisView {
  rootNode: string;
  category: string;
  explanation: string;
  confidence: number;
  evidence: EvidenceItemProps[];
}

export interface IncidentDetailViewProps {
  id: string;
  number: number;
  title: string;
  severity: SeverityLevel;
  status: DomainStatus;
  candidateRoot: string | null;
  openedAt: string;
  detectedAt: string;
  resolvedAt?: string | null;
  planId?: string | null;
  planNumber?: number | null;
  blastRadiusNodes: string[];
  hypothesis: IncidentHypothesisView | null;
  liveSteps: LiveAgentStepItem[];
  timeline: TimelineEntry[];
  streamConnected: boolean;
  streamNotice?: string | null;
  activeTab: DetailTab;
  onTabChange: (tab: DetailTab) => void;
  onReinvestigate?: () => void;
}

const TABS: { id: DetailTab; label: string }[] = [
  { id: "summary", label: "Summary" },
  { id: "investigation", label: "Investigation" },
  { id: "evidence", label: "Evidence" },
  { id: "lineage", label: "Lineage" },
  { id: "timeline", label: "Timeline" },
];

export function IncidentDetailView({
  number,
  title,
  severity,
  status,
  candidateRoot,
  openedAt,
  detectedAt,
  resolvedAt,
  planId,
  planNumber,
  blastRadiusNodes,
  hypothesis,
  liveSteps,
  timeline,
  streamConnected,
  streamNotice,
  activeTab,
  onTabChange,
  onReinvestigate,
}: IncidentDetailViewProps) {
  const stepsEndRef = React.useRef<HTMLDivElement | null>(null);
  const [userScrolledUp, setUserScrolledUp] = React.useState(false);

  const verifiedCount = hypothesis
    ? hypothesis.evidence.filter((e) => e.valid === true).length
    : 0;
  const invalidCount = hypothesis
    ? hypothesis.evidence.filter((e) => e.valid === false).length
    : 0;

  return (
    <div className="flex flex-col gap-5">
      {/* UI-DET-01: Header with ID, title, severity, status, and single primary action */}
      <div className="flex flex-wrap items-start justify-between gap-4 border-b border-border pb-4">
        <div className="flex flex-col gap-2">
          <div className="flex flex-wrap items-center gap-2">
            <code className="font-mono text-title text-muted-foreground">INC-{number}</code>
            <h1 className="text-display text-foreground">{title}</h1>
          </div>
          <div className="flex flex-wrap items-center gap-2 text-caption text-muted-foreground">
            <SeverityBadge severity={severity} />
            <StatusBadge status={status} />
            <LiveIndicator live={streamConnected} updatedAgo="just now" />
            {candidateRoot && (
              <span>
                Candidate root <code className="font-mono text-foreground">{candidateRoot}</code>
              </span>
            )}
          </div>
          {streamNotice && (
            <p className="text-caption text-status-warning" role="status">
              {streamNotice}
            </p>
          )}
        </div>

        <div className="flex items-center gap-2">
          {status === "proposed" && planId ? (
            <Link
              href={`/approvals?plan=${planId}`}
              className="inline-flex h-9 items-center gap-2 rounded-control bg-primary px-4 text-body-strong text-primary-foreground hover:opacity-90"
            >
              <span>Review plan</span>
              <ArrowRight className="h-4 w-4" strokeWidth={1.5} aria-hidden="true" />
            </Link>
          ) : onReinvestigate ? (
            <Button type="button" onClick={onReinvestigate}>
              <RefreshCw className="h-4 w-4" strokeWidth={1.5} aria-hidden="true" />
              <span>Re-investigate</span>
            </Button>
          ) : null}
        </div>
      </div>

      {/* UI-DET-02: Tabs */}
      <div
        role="tablist"
        aria-label="Incident detail sections"
        className="flex flex-wrap items-center gap-1 border-b border-border pb-2"
      >
        {TABS.map((tab) => {
          const active = activeTab === tab.id;
          return (
            <button
              key={tab.id}
              type="button"
              role="tab"
              aria-selected={active}
              onClick={() => onTabChange(tab.id)}
              className={cn(
                "rounded-control px-3 py-1.5 text-body-strong transition-colors",
                active
                  ? "bg-accent text-primary"
                  : "text-muted-foreground hover:bg-accent hover:text-foreground"
              )}
            >
              {tab.label}
            </button>
          );
        })}
      </div>

      {/* UI-LAY-05: Two-column layout: main content + 320 px properties panel */}
      <div className="grid grid-cols-1 gap-6 lg:grid-cols-3">
        <div className="flex flex-col gap-4 lg:col-span-2">
          {activeTab === "summary" && (
            <>
              {hypothesis ? (
                <div className="flex flex-col gap-2">
                  <HypothesisCard
                    rootNode={hypothesis.rootNode}
                    category={hypothesis.category}
                    explanation={hypothesis.explanation}
                    confidence={hypothesis.confidence}
                    evidence={hypothesis.evidence}
                  />
                  <div className="flex items-center justify-between text-caption text-muted-foreground">
                    <span>
                      Evidence verification: {verifiedCount} verified · {invalidCount} invalid
                    </span>
                    <Link
                      href={`/lineage?root=${encodeURIComponent(hypothesis.rootNode)}`}
                      className="text-primary underline"
                    >
                      Inspect root in lineage
                    </Link>
                  </div>
                </div>
              ) : (
                <EmptyState
                  title="No verified hypothesis yet"
                  description="Switch to the Investigation tab to watch the RCA agent gather evidence in real time."
                />
              )}
            </>
          )}

          {activeTab === "investigation" && (
            <Card>
              <CardHeader>
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <Bot className="h-4 w-4 text-primary" strokeWidth={1.5} aria-hidden="true" />
                    <CardTitle>RCA agent live trace</CardTitle>
                  </div>
                  <div className="flex items-center gap-2">
                    <Badge variant="neutral">
                      <span className="font-mono tabular-nums">{liveSteps.length} steps</span>
                    </Badge>
                    {userScrolledUp && (
                      <Button
                        type="button"
                        variant="outline"
                        size="sm"
                        onClick={() => {
                          setUserScrolledUp(false);
                          stepsEndRef.current?.scrollIntoView({ behavior: "smooth" });
                        }}
                      >
                        <ArrowDown className="h-3.5 w-3.5" strokeWidth={1.5} aria-hidden="true" />
                        <span>Jump to latest</span>
                      </Button>
                    )}
                  </div>
                </div>
              </CardHeader>
              <CardContent
                className="flex max-h-96 flex-col gap-2 overflow-y-auto"
                aria-live="polite"
                onScroll={(e) => {
                  const el = e.currentTarget;
                  const nearBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 24;
                  setUserScrolledUp(!nearBottom);
                }}
              >
                {liveSteps.length === 0 ? (
                  <p className="text-body text-muted-foreground">
                    Waiting for agent steps from the live SSE stream...
                  </p>
                ) : (
                  liveSteps.map((step) => <AgentStep key={step.id} {...step} />)
                )}
                {status === "investigating" && (
                  <div className="flex items-center gap-2 px-2 py-1 text-caption text-status-info">
                    <Loader className="h-3.5 w-3.5 animate-spin" strokeWidth={1.5} aria-hidden="true" />
                    <span>RCA agent running...</span>
                  </div>
                )}
                <div ref={stepsEndRef} />
              </CardContent>
            </Card>
          )}

          {activeTab === "evidence" && (
            <div className="flex flex-col gap-2">
              {hypothesis && hypothesis.evidence.length > 0 ? (
                hypothesis.evidence.map((item, idx) => <EvidenceItem key={idx} {...item} />)
              ) : (
                <EmptyState
                  title="No evidence recorded"
                  description="Evidence queries and RAG citations will appear here once the RCA agent completes."
                />
              )}
            </div>
          )}

          {activeTab === "lineage" && (
            <Card>
              <CardHeader>
                <div className="flex items-center justify-between gap-2">
                  <CardTitle>Blast radius ({blastRadiusNodes.length} nodes)</CardTitle>
                  {candidateRoot && (
                    <Link
                      href={`/lineage?root=${encodeURIComponent(candidateRoot)}`}
                      className="text-caption font-medium text-primary underline"
                    >
                      Open interactive graph
                    </Link>
                  )}
                </div>
              </CardHeader>
              <CardContent>
                {blastRadiusNodes.length === 0 ? (
                  <p className="text-body text-muted-foreground">
                    No downstream affected nodes detected.
                  </p>
                ) : (
                  <ul className="divide-y divide-border">
                    {blastRadiusNodes.map((node) => (
                      <li key={node} className="py-2 font-mono text-caption text-foreground">
                        {node}
                      </li>
                    ))}
                  </ul>
                )}
              </CardContent>
            </Card>
          )}

          {activeTab === "timeline" && (
            <Card>
              <CardContent className="p-4">
                {timeline.length > 0 ? (
                  <Timeline entries={timeline} />
                ) : (
                  <p className="text-body text-muted-foreground">No timeline events yet.</p>
                )}
              </CardContent>
            </Card>
          )}
        </div>

        {/* UI-DET-04: Right-hand Properties Panel */}
        <aside aria-label="Incident properties">
          <PropertiesPanel
            sections={[
              {
                id: "properties",
                title: "Properties",
                items: [
                  { label: "Status", value: <StatusBadge status={status} /> },
                  { label: "Severity", value: <SeverityBadge severity={severity} /> },
                  {
                    label: "Candidate root",
                    value: (
                      <code className="font-mono text-caption">{candidateRoot ?? "—"}</code>
                    ),
                  },
                  {
                    label: "Blast radius",
                    value: (
                      <span className="font-mono tabular-nums">
                        {blastRadiusNodes.length} node{blastRadiusNodes.length === 1 ? "" : "s"}
                      </span>
                    ),
                  },
                  {
                    label: "Remediation plan",
                    value:
                      planId && planNumber !== null && planNumber !== undefined ? (
                        <Link
                          href={`/approvals?plan=${planId}`}
                          className="font-mono text-primary underline"
                        >
                          PLAN-{planNumber}
                        </Link>
                      ) : (
                        "—"
                      ),
                  },
                ],
              },
              {
                id: "timestamps",
                title: "Timestamps & durations",
                items: [
                  { label: "Opened", value: <span className="font-mono">{openedAt}</span> },
                  { label: "Detected", value: <span className="font-mono">{detectedAt}</span> },
                  {
                    label: "Resolved",
                    value: <span className="font-mono">{resolvedAt ?? "—"}</span>,
                  },
                ],
              },
            ]}
          />
        </aside>
      </div>
    </div>
  );
}
