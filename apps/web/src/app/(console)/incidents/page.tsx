"use client";

import * as React from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { toast } from "sonner";

import {
  IncidentListView,
  type IncidentRowItem,
  type SavedIncidentView,
} from "@/components/datapulse/incidents";
import type { FilterChip } from "@/components/datapulse/filter-bar";
import { ApiProblemError, useAuth, type IncidentRead } from "@/lib/api";

function toRow(inc: IncidentRead): IncidentRowItem {
  const detected = new Date(inc.detected_at);
  const end = inc.resolved_at ? new Date(inc.resolved_at) : new Date();
  const mins = Math.max(0, Math.round((end.getTime() - detected.getTime()) / 60000));
  return {
    id: inc.id,
    number: inc.number,
    title: inc.title,
    severity: inc.severity,
    status: inc.status,
    candidateRoot: inc.candidate_root_node,
    duration: `${mins} m`,
    openedAgo: detected.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }),
  };
}

function IncidentsContainer() {
  const { client, token } = useAuth();
  const router = useRouter();
  const searchParams = useSearchParams();

  const viewParam = (searchParams?.get("view") as SavedIncidentView) || "all";
  const statusFilter = searchParams?.get("status");
  const severityFilter = searchParams?.get("severity");

  const [query, setQuery] = React.useState(searchParams?.get("q") || "");
  const [incidents, setIncidents] = React.useState<IncidentRead[]>([]);
  const [loading, setLoading] = React.useState(true);
  const [error, setError] = React.useState<{ message: string; code: string } | null>(null);

  const load = React.useCallback(async () => {
    if (!token) {
      setLoading(false);
      return;
    }
    setError(null);
    try {
      const params = new URLSearchParams();
      if (statusFilter) params.set("status", statusFilter);
      if (severityFilter) params.set("severity", severityFilter);
      const page = await client.listIncidents(params);
      setIncidents(page.items);
    } catch (err) {
      if (err instanceof ApiProblemError) {
        setError({ message: err.detail, code: err.code });
      } else {
        setError({ message: "Couldn't load incidents", code: "network_error" });
      }
    } finally {
      setLoading(false);
    }
  }, [client, severityFilter, statusFilter, token]);

  React.useEffect(() => {
    void load();
  }, [load]);

  const chips: FilterChip[] = [];
  if (statusFilter) chips.push({ key: "status", label: "Status", value: statusFilter });
  if (severityFilter) chips.push({ key: "severity", label: "Severity", value: severityFilter });

  const updateUrl = (mutator: (p: URLSearchParams) => void) => {
    const params = new URLSearchParams(searchParams?.toString() ?? "");
    mutator(params);
    router.replace(`/incidents${params.toString() ? `?${params.toString()}` : ""}`);
  };

  const handleReinvestigate = async (ids: string[]) => {
    for (const id of ids) {
      try {
        await client.investigateIncident(id);
      } catch (err) {
        if (err instanceof ApiProblemError) {
          toast.error(`${err.detail} (${err.code})`);
        }
      }
    }
    toast.success(`Queued investigation for ${ids.length} incident(s)`);
    void load();
  };

  return (
    <IncidentListView
      incidents={incidents.map(toRow)}
      activeView={viewParam}
      onViewChange={(view) => updateUrl((p) => p.set("view", view))}
      query={query}
      onQueryChange={(q) => {
        setQuery(q);
        updateUrl((p) => (q ? p.set("q", q) : p.delete("q")));
      }}
      chips={chips}
      onRemoveChip={(key) => updateUrl((p) => p.delete(key))}
      onClearChips={() =>
        updateUrl((p) => {
          p.delete("status");
          p.delete("severity");
        })
      }
      onOpenIncident={(id) => router.push(`/incidents/${id}`)}
      onReinvestigateSelected={(ids) => void handleReinvestigate(ids)}
      loading={loading}
      error={error}
      onRetry={() => void load()}
    />
  );
}

export default function IncidentsPage() {
  return (
    <React.Suspense fallback={<div className="p-6 text-body text-muted-foreground">Loading...</div>}>
      <IncidentsContainer />
    </React.Suspense>
  );
}
