"use client";

import * as React from "react";
import { RefreshCw } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { FilterBar, type FilterChip } from "@/components/datapulse/filter-bar";
import { SeverityBadge, type SeverityLevel } from "@/components/datapulse/severity-badge";
import {
  EmptyState,
  ErrorState,
  LoadingTableSkeleton,
} from "@/components/datapulse/states";
import { StatusBadge, type DomainStatus } from "@/components/datapulse/status-badge";
import { cn } from "@/lib/utils";

export type SavedIncidentView =
  | "all"
  | "needs_review"
  | "investigating"
  | "escalated"
  | "resolved";

export interface IncidentRowItem {
  id: string;
  number: number;
  title: string;
  severity: SeverityLevel;
  status: DomainStatus;
  candidateRoot: string | null;
  duration: string;
  openedAgo: string;
}

export interface IncidentListViewProps {
  incidents: IncidentRowItem[];
  activeView: SavedIncidentView;
  onViewChange: (view: SavedIncidentView) => void;
  query: string;
  onQueryChange: (q: string) => void;
  chips: FilterChip[];
  onRemoveChip: (key: string) => void;
  onClearChips: () => void;
  onOpenIncident: (id: string) => void;
  onReinvestigateSelected?: (ids: string[]) => void;
  loading?: boolean;
  error?: { message: string; code: string } | null;
  onRetry?: () => void;
}

const VIEWS: { id: SavedIncidentView; label: string }[] = [
  { id: "all", label: "All" },
  { id: "needs_review", label: "Needs review" },
  { id: "investigating", label: "Investigating" },
  { id: "escalated", label: "Escalated" },
  { id: "resolved", label: "Resolved" },
];

function matchesView(item: IncidentRowItem, view: SavedIncidentView): boolean {
  if (view === "all") return true;
  if (view === "needs_review") return item.status === "proposed";
  if (view === "investigating") {
    return item.status === "open" || item.status === "triaging" || item.status === "investigating";
  }
  if (view === "escalated") return item.status === "escalated";
  return item.status === "resolved";
}

export function IncidentListView({
  incidents,
  activeView,
  onViewChange,
  query,
  onQueryChange,
  chips,
  onRemoveChip,
  onClearChips,
  onOpenIncident,
  onReinvestigateSelected,
  loading = false,
  error = null,
  onRetry,
}: IncidentListViewProps) {
  const [focusedIndex, setFocusedIndex] = React.useState(0);
  const [selectedIds, setSelectedIds] = React.useState<Set<string>>(new Set());

  const filtered = React.useMemo(() => {
    const q = query.trim().toLowerCase();
    return incidents.filter((item) => {
      if (!matchesView(item, activeView)) return false;
      if (!q) return true;
      return (
        item.title.toLowerCase().includes(q) ||
        `inc-${item.number}`.includes(q) ||
        (item.candidateRoot ?? "").toLowerCase().includes(q)
      );
    });
  }, [activeView, incidents, query]);

  // UI-INC-04: j/k moves row selection, Enter opens the focused incident.
  React.useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (
        e.target instanceof HTMLInputElement ||
        e.target instanceof HTMLTextAreaElement ||
        filtered.length === 0
      ) {
        return;
      }
      if (e.key === "j") {
        e.preventDefault();
        setFocusedIndex((prev) => Math.min(filtered.length - 1, prev + 1));
      } else if (e.key === "k") {
        e.preventDefault();
        setFocusedIndex((prev) => Math.max(0, prev - 1));
      } else if (e.key === "Enter" && filtered[focusedIndex]) {
        e.preventDefault();
        onOpenIncident(filtered[focusedIndex].id);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [filtered, focusedIndex, onOpenIncident]);

  const toggleSelect = (id: string) => {
    setSelectedIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h1 className="text-display text-foreground">Incidents</h1>
          <p className="text-caption text-muted-foreground">
            Grouped data anomalies and failed checks under investigation.
          </p>
        </div>
      </div>

      {/* UI-INC-01: Saved views as tabs with counts */}
      <div
        role="tablist"
        aria-label="Incident views"
        className="flex flex-wrap items-center gap-1 border-b border-border pb-2"
      >
        {VIEWS.map((v) => {
          const count = incidents.filter((item) => matchesView(item, v.id)).length;
          const active = activeView === v.id;
          return (
            <button
              key={v.id}
              type="button"
              role="tab"
              aria-selected={active}
              onClick={() => onViewChange(v.id)}
              className={cn(
                "inline-flex items-center gap-2 rounded-control px-3 py-1.5 text-body-strong transition-colors",
                active
                  ? "bg-accent text-primary"
                  : "text-muted-foreground hover:bg-accent hover:text-foreground"
              )}
            >
              <span>{v.label}</span>
              <Badge variant="neutral">
                <span className="font-mono tabular-nums">{count}</span>
              </Badge>
            </button>
          );
        })}
      </div>

      {/* UI-INC-03: Filter bar */}
      <FilterBar
        query={query}
        onQueryChange={onQueryChange}
        chips={chips}
        onRemoveChip={onRemoveChip}
        onClearAll={onClearChips}
        placeholder="Search by ID, title, or candidate root..."
      />

      {error ? (
        <ErrorState message={error.message} code={error.code} onRetry={onRetry} />
      ) : loading ? (
        <LoadingTableSkeleton rows={5} />
      ) : filtered.length === 0 ? (
        <EmptyState
          title="No incidents match the current filter"
          description="Activate a fault scenario in Simulator or clear your filters to see all incidents."
        />
      ) : (
        <div className="w-full overflow-x-auto rounded-card border border-border bg-card">
          <table className="w-full border-collapse text-left text-body">
            <caption className="sr-only">Incidents list</caption>
            <thead className="sticky top-0 border-b border-border bg-muted">
              <tr>
                <th scope="col" className="w-10 px-3 py-2">
                  <span className="sr-only">Select</span>
                </th>
                <th scope="col" className="px-3 py-2 text-caption font-medium text-muted-foreground">
                  ID
                </th>
                <th scope="col" className="px-3 py-2 text-caption font-medium text-muted-foreground">
                  Title
                </th>
                <th scope="col" className="px-3 py-2 text-caption font-medium text-muted-foreground">
                  Severity
                </th>
                <th scope="col" className="px-3 py-2 text-caption font-medium text-muted-foreground">
                  Status
                </th>
                <th scope="col" className="px-3 py-2 text-caption font-medium text-muted-foreground">
                  Candidate root
                </th>
                <th scope="col" className="px-3 py-2 text-caption font-medium text-muted-foreground">
                  Duration
                </th>
                <th scope="col" className="px-3 py-2 text-caption font-medium text-muted-foreground">
                  Opened
                </th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border">
              {filtered.map((item, idx) => {
                const isSelected = selectedIds.has(item.id);
                const isFocused = idx === focusedIndex;
                return (
                  <tr
                    key={item.id}
                    onClick={() => onOpenIncident(item.id)}
                    className={cn(
                      "h-9 cursor-pointer transition-colors hover:bg-accent",
                      isFocused && "bg-accent"
                    )}
                  >
                    <td
                      className="px-3 py-1.5"
                      onClick={(e) => e.stopPropagation()}
                    >
                      <input
                        type="checkbox"
                        checked={isSelected}
                        onChange={() => toggleSelect(item.id)}
                        aria-label={`Select INC-${item.number}`}
                      />
                    </td>
                    <td className="px-3 py-1.5 font-mono text-caption text-muted-foreground">
                      INC-{item.number}
                    </td>
                    <td className="px-3 py-1.5 font-medium text-foreground">{item.title}</td>
                    <td className="px-3 py-1.5">
                      <SeverityBadge severity={item.severity} />
                    </td>
                    <td className="px-3 py-1.5">
                      <StatusBadge status={item.status} />
                    </td>
                    <td className="px-3 py-1.5 font-mono text-caption text-muted-foreground">
                      {item.candidateRoot ?? "—"}
                    </td>
                    <td className="px-3 py-1.5 font-mono text-caption tabular-nums text-muted-foreground">
                      {item.duration}
                    </td>
                    <td className="px-3 py-1.5 text-caption text-muted-foreground">
                      {item.openedAgo}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}

      {/* UI-INC-05: Floating non-destructive action bar for multi-select */}
      {selectedIds.size > 0 && onReinvestigateSelected && (
        <div className="flex items-center justify-between rounded-card border border-border bg-card px-4 py-2 shadow-md">
          <span className="text-body-strong text-foreground">
            {selectedIds.size} incident{selectedIds.size === 1 ? "" : "s"} selected
          </span>
          <div className="flex items-center gap-2">
            <Button
              type="button"
              size="sm"
              onClick={() => {
                onReinvestigateSelected(Array.from(selectedIds));
                setSelectedIds(new Set());
              }}
            >
              <RefreshCw className="h-3.5 w-3.5" strokeWidth={1.5} aria-hidden="true" />
              <span>Re-investigate</span>
            </Button>
            <Button
              type="button"
              variant="ghost"
              size="sm"
              onClick={() => setSelectedIds(new Set())}
            >
              Clear
            </Button>
          </div>
        </div>
      )}
    </div>
  );
}
