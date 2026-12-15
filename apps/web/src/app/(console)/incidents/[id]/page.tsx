"use client";

import * as React from "react";
import { useParams, useRouter, useSearchParams } from "next/navigation";
import { toast } from "sonner";

import {
  IncidentDetailView,
  type DetailTab,
  type IncidentHypothesisView,
  type LiveAgentStepItem,
} from "@/components/datapulse/incidents";
import type { EvidenceItemProps } from "@/components/datapulse/evidence-item";
import { ErrorState, LoadingTableSkeleton } from "@/components/datapulse/states";
import type { TimelineEntry } from "@/components/datapulse/timeline";
import {
  ApiProblemError,
  useAuth,
  useIncidentStream,
  useRefetchOnIncidentChange,
  type IncidentDetail,
  type IncidentEventRead,
  type IncidentStreamMessage,
} from "@/lib/api";

function mapHypothesis(raw: Record<string, unknown> | null): IncidentHypothesisView | null {
  if (!raw || typeof raw.root_node !== "string") return null;
  const rawEvidence = Array.isArray(raw.evidence) ? raw.evidence : [];
  const evidence: EvidenceItemProps[] = rawEvidence.map((item) => {
    const rec = item as Record<string, unknown>;
    const citation = rec.citation as Record<string, unknown> | null | undefined;
    return {
      kind: (rec.kind as EvidenceItemProps["kind"]) ?? "query",
      summary: String(rec.summary ?? ""),
      valid: typeof rec.valid === "boolean" ? rec.valid : null,
      query: typeof rec.query === "string" ? rec.query : undefined,
      citationTitle: citation && typeof citation.title === "string" ? citation.title : undefined,
    };
  });
  return {
    rootNode: raw.root_node,
    category: String(raw.category ?? "unknown"),
    explanation: String(raw.explanation ?? ""),
    confidence: typeof raw.confidence === "number" ? raw.confidence : 0,
    evidence,
  };
}

function mapStreamStep(msg: IncidentStreamMessage): LiveAgentStepItem | null {
  if (msg.event !== "agent.step") return null;
  const p = msg.payload;
  const stepType = (p.step_type as LiveAgentStepItem["type"]) ?? "tool";
  const name = typeof p.name === "string" && p.name ? p.name : stepType;
  const latencyMs = typeof p.latency_ms === "number" ? p.latency_ms : 0;
  return {
    id: msg.id || `${msg.ts}-${name}`,
    type: stepType,
    title: name,
    duration: latencyMs >= 1000 ? `${(latencyMs / 1000).toFixed(1)} s` : `${latencyMs} ms`,
    output: p.output,
    verified: typeof p.is_verified === "boolean" ? p.is_verified : null,
  };
}

function mapTimeline(events: IncidentEventRead[]): TimelineEntry[] {
  return events.map((ev) => {
    const dt = new Date(ev.created_at);
    return {
      id: ev.id,
      day: dt.toLocaleDateString(),
      time: dt.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }),
      actorType: (ev.actor_type as TimelineEntry["actorType"]) ?? "system",
      actor: ev.actor,
      summary:
        ev.event_type === "incident.status_changed" && ev.to_status
          ? `changed status to ${ev.to_status}`
          : ev.event_type,
    };
  });
}

function IncidentDetailContainer() {
  const params = useParams<{ id: string }>();
  const incidentId = params?.id ?? "";
  const router = useRouter();
  const searchParams = useSearchParams();
  const activeTab = (searchParams?.get("tab") as DetailTab) || "summary";

  const { client, token } = useAuth();
  const [detail, setDetail] = React.useState<IncidentDetail | null>(null);
  const [events, setEvents] = React.useState<IncidentEventRead[]>([]);
  const [blastNodes, setBlastNodes] = React.useState<string[]>([]);
  const [loading, setLoading] = React.useState(true);
  const [error, setError] = React.useState<{ message: string; code: string } | null>(null);

  const load = React.useCallback(async () => {
    if (!token || !incidentId) {
      setLoading(false);
      return;
    }
    setError(null);
    try {
      const [inc, evPage] = await Promise.all([
        client.getIncident(incidentId),
        client.listIncidentEvents(incidentId),
      ]);
      setDetail(inc);
      setEvents(evPage.items);
      if (inc.candidate_root_node) {
        try {
          const br = await client.getBlastRadius(inc.candidate_root_node);
          setBlastNodes(br.nodes.map((n) => n.node_id));
        } catch {
          setBlastNodes([]);
        }
      }
    } catch (err) {
      if (err instanceof ApiProblemError) {
        setError({ message: err.detail, code: err.code });
      } else {
        setError({ message: "Couldn't load incident", code: "network_error" });
      }
    } finally {
      setLoading(false);
    }
  }, [client, incidentId, token]);

  React.useEffect(() => {
    void load();
  }, [load]);

  const stream = useIncidentStream({
    incidentId,
    token,
    enabled: Boolean(token && incidentId),
  });

  // Status changes, a finished RCA or a new plan update the Summary and Evidence tabs.
  useRefetchOnIncidentChange(stream.events, () => void load());

  const liveSteps = React.useMemo(
    () =>
      stream.events
        .map(mapStreamStep)
        .filter((s): s is LiveAgentStepItem => s !== null),
    [stream.events]
  );

  if (loading) {
    return <LoadingTableSkeleton rows={5} />;
  }
  if (error || !detail) {
    return (
      <ErrorState
        message={error?.message ?? "Incident not found"}
        code={error?.code ?? "not_found"}
        onRetry={() => void load()}
      />
    );
  }

  const latestPlan = detail.plans[0];

  return (
    <IncidentDetailView
      id={detail.id}
      number={detail.number}
      title={detail.title}
      severity={detail.severity}
      status={detail.status}
      candidateRoot={detail.candidate_root_node}
      openedAt={new Date(detail.detected_at).toLocaleString()}
      detectedAt={new Date(detail.detected_at).toLocaleString()}
      resolvedAt={detail.resolved_at ? new Date(detail.resolved_at).toLocaleString() : null}
      planId={latestPlan?.id ?? null}
      planNumber={latestPlan?.number ?? null}
      blastRadiusNodes={blastNodes}
      hypothesis={mapHypothesis(detail.hypothesis)}
      liveSteps={liveSteps}
      timeline={mapTimeline(events)}
      streamConnected={stream.connected}
      streamNotice={stream.disconnectedError}
      activeTab={activeTab}
      onTabChange={(tab) => {
        const next = new URLSearchParams(searchParams?.toString() ?? "");
        next.set("tab", tab);
        router.replace(`/incidents/${incidentId}?${next.toString()}`);
      }}
      onReinvestigate={async () => {
        try {
          await client.investigateIncident(incidentId);
          toast.success("Re-investigation queued");
          void load();
        } catch (err) {
          if (err instanceof ApiProblemError) {
            toast.error(`${err.detail} (${err.code})`);
          }
        }
      }}
    />
  );
}

export default function IncidentDetailPage() {
  return (
    <React.Suspense fallback={<div className="p-6 text-body text-muted-foreground">Loading...</div>}>
      <IncidentDetailContainer />
    </React.Suspense>
  );
}
