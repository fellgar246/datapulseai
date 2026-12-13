"use client";

import * as React from "react";
import { Check, X } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Textarea } from "@/components/ui/textarea";
import { CodeBlock } from "@/components/datapulse/code-block";
import { ConfirmDialog } from "@/components/datapulse/confirm-dialog";
import { SeverityBadge, type SeverityLevel } from "@/components/datapulse/severity-badge";
import {
  EmptyState,
  ErrorState,
  LoadingTableSkeleton,
} from "@/components/datapulse/states";
import { StatusBadge, type DomainStatus } from "@/components/datapulse/status-badge";
import { cn } from "@/lib/utils";

export interface RuleTableItem {
  id: string;
  ruleKey: string;
  dataset: string;
  ruleType: string;
  severity: SeverityLevel;
  status: DomainStatus;
  observedValue: number | null;
  lastRunAt: string;
  origin: string;
}

export interface RuleSuggestionItem {
  id: string;
  ruleType: string;
  rationale: string;
  definition: Record<string, unknown>;
  status: string;
}

export interface RulesViewProps {
  rules: RuleTableItem[];
  suggestions: RuleSuggestionItem[];
  activeTab: "rules" | "suggestions";
  canEdit: boolean;
  loading?: boolean;
  error?: { message: string; code: string } | null;
  yamlError?: string | null;
  onTabChange: (tab: "rules" | "suggestions") => void;
  onAcceptSuggestion: (id: string) => void;
  onDismissSuggestion: (id: string) => void;
  onRetry?: () => void;
}

export function RulesView({
  rules,
  suggestions,
  activeTab,
  canEdit,
  loading = false,
  error = null,
  yamlError = null,
  onTabChange,
  onAcceptSuggestion,
  onDismissSuggestion,
  onRetry,
}: RulesViewProps) {
  const [yamlDraft, setYamlDraft] = React.useState(
    "id: marts.daily_revenue.range\ntype: range\ncolumn: revenue\nmin: 0\nmax: 500\nseverity: high"
  );
  const [dismissTarget, setDismissTarget] = React.useState<string | null>(null);

  return (
    <div className="flex flex-col gap-5">
      <div>
        <h1 className="text-display text-foreground">Quality rules</h1>
        <p className="text-caption text-muted-foreground">
          Declarative YAML rules and LLM-generated suggestions awaiting manual review.
        </p>
      </div>

      {/* UI-RUL-02: Rules · Suggestions (n) tabs */}
      <div
        role="tablist"
        aria-label="Rules sections"
        className="flex items-center gap-1 border-b border-border pb-2"
      >
        <button
          type="button"
          role="tab"
          aria-selected={activeTab === "rules"}
          onClick={() => onTabChange("rules")}
          className={cn(
            "inline-flex items-center gap-2 rounded-control px-3 py-1.5 text-body-strong",
            activeTab === "rules"
              ? "bg-accent text-primary"
              : "text-muted-foreground hover:bg-accent hover:text-foreground"
          )}
        >
          <span>Rules</span>
          <Badge variant="neutral">
            <span className="font-mono tabular-nums">{rules.length}</span>
          </Badge>
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={activeTab === "suggestions"}
          onClick={() => onTabChange("suggestions")}
          className={cn(
            "inline-flex items-center gap-2 rounded-control px-3 py-1.5 text-body-strong",
            activeTab === "suggestions"
              ? "bg-accent text-primary"
              : "text-muted-foreground hover:bg-accent hover:text-foreground"
          )}
        >
          <span>Suggestions</span>
          <Badge variant={suggestions.length > 0 ? "warning" : "neutral"}>
            <span className="font-mono tabular-nums">{suggestions.length}</span>
          </Badge>
        </button>
      </div>

      {error ? (
        <ErrorState message={error.message} code={error.code} onRetry={onRetry} />
      ) : loading ? (
        <LoadingTableSkeleton rows={4} />
      ) : activeTab === "rules" ? (
        <div className="grid grid-cols-1 gap-6 lg:grid-cols-3">
          <div className="lg:col-span-2">
            {rules.length === 0 ? (
              <EmptyState
                title="No quality rules evaluated yet"
                description="Accept a suggested rule or run a pipeline check to see rule status here."
              />
            ) : (
              <div className="overflow-x-auto rounded-card border border-border bg-card">
                <table className="w-full border-collapse text-left text-body">
                  <caption className="sr-only">Quality rules list</caption>
                  <thead className="border-b border-border bg-muted">
                    <tr>
                      <th scope="col" className="px-3 py-2 text-caption font-medium text-muted-foreground">
                        Status
                      </th>
                      <th scope="col" className="px-3 py-2 text-caption font-medium text-muted-foreground">
                        Rule ID
                      </th>
                      <th scope="col" className="px-3 py-2 text-caption font-medium text-muted-foreground">
                        Dataset
                      </th>
                      <th scope="col" className="px-3 py-2 text-caption font-medium text-muted-foreground">
                        Type
                      </th>
                      <th scope="col" className="px-3 py-2 text-caption font-medium text-muted-foreground">
                        Severity
                      </th>
                      <th scope="col" className="px-3 py-2 text-caption font-medium text-muted-foreground">
                        Observed
                      </th>
                      <th scope="col" className="px-3 py-2 text-caption font-medium text-muted-foreground">
                        Origin
                      </th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-border">
                    {rules.map((r) => (
                      <tr key={r.id} className="h-9 hover:bg-accent">
                        <td className="px-3 py-1.5">
                          <StatusBadge status={r.status} />
                        </td>
                        <td className="px-3 py-1.5 font-mono text-caption text-foreground">
                          {r.ruleKey}
                        </td>
                        <td className="px-3 py-1.5 font-mono text-caption text-muted-foreground">
                          {r.dataset}
                        </td>
                        <td className="px-3 py-1.5 font-mono text-caption text-muted-foreground">
                          {r.ruleType}
                        </td>
                        <td className="px-3 py-1.5">
                          <SeverityBadge severity={r.severity} />
                        </td>
                        <td className="px-3 py-1.5 font-mono text-caption tabular-nums">
                          {r.observedValue !== null ? r.observedValue : "—"}
                        </td>
                        <td className="px-3 py-1.5">
                          <Badge variant="neutral">
                            <span className="font-mono">{r.origin}</span>
                          </Badge>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>

          {/* UI-RUL-03: YAML rule editor panel */}
          <Card>
            <CardHeader>
              <CardTitle>YAML rule draft</CardTitle>
            </CardHeader>
            <CardContent className="flex flex-col gap-2">
              {yamlError && (
                <div
                  role="alert"
                  className="rounded-control border border-status-critical bg-status-critical-bg p-2 text-caption text-status-critical"
                >
                  {yamlError}
                </div>
              )}
              <Textarea
                value={yamlDraft}
                onChange={(e) => setYamlDraft(e.target.value)}
                aria-label="YAML rule definition"
                className="min-h-40 font-mono text-caption"
                readOnly={!canEdit}
              />
            </CardContent>
          </Card>
        </div>
      ) : suggestions.length === 0 ? (
        <EmptyState
          title="No pending rule suggestions"
          description="Suggestions proposed from dataset profiles appear here and never execute until accepted."
        />
      ) : (
        <div className="flex flex-col gap-3">
          {suggestions.map((sug) => (
            <Card key={sug.id}>
              <CardHeader>
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <Badge variant="info">
                      <span className="font-mono">{sug.ruleType}</span>
                    </Badge>
                    <span className="text-body-strong text-foreground">{sug.rationale}</span>
                  </div>
                  {canEdit && (
                    <div className="flex items-center gap-2">
                      <Button
                        type="button"
                        size="sm"
                        onClick={() => onAcceptSuggestion(sug.id)}
                      >
                        <Check className="h-3.5 w-3.5" strokeWidth={1.5} aria-hidden="true" />
                        <span>Accept</span>
                      </Button>
                      <Button
                        type="button"
                        variant="outline"
                        size="sm"
                        onClick={() => setDismissTarget(sug.id)}
                      >
                        <X className="h-3.5 w-3.5" strokeWidth={1.5} aria-hidden="true" />
                        <span>Dismiss</span>
                      </Button>
                    </div>
                  )}
                </div>
              </CardHeader>
              <CardContent>
                <CodeBlock language="json" code={JSON.stringify(sug.definition, null, 2)} />
              </CardContent>
            </Card>
          ))}
        </div>
      )}

      <ConfirmDialog
        open={dismissTarget !== null}
        title="Dismiss rule suggestion?"
        description="The suggestion will be marked as dismissed and recorded in the audit log."
        confirmLabel="Dismiss suggestion"
        destructive
        onCancel={() => setDismissTarget(null)}
        onConfirm={() => {
          if (dismissTarget) onDismissSuggestion(dismissTarget);
          setDismissTarget(null);
        }}
      />
    </div>
  );
}
