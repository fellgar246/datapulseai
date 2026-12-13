import { BookOpen, Check, Database, GitBranch, X } from "lucide-react";

import { Badge } from "@/components/ui/badge";

export interface EvidenceItemProps {
  kind: "query" | "lineage" | "profile" | "check" | "change" | "knowledge";
  summary: string;
  valid?: boolean | null;
  query?: string;
  citationTitle?: string;
  onInspect?: () => void;
}

export function EvidenceItem({
  kind,
  summary,
  valid,
  query,
  citationTitle,
  onInspect,
}: EvidenceItemProps) {
  const Icon = kind === "knowledge" ? BookOpen : kind === "lineage" ? GitBranch : Database;
  const content = (
    <div className="flex items-start gap-2 rounded-control border border-border bg-background p-2.5 text-left">
      <Icon className="mt-0.5 h-4 w-4 shrink-0 text-muted-foreground" strokeWidth={1.5} aria-hidden="true" />
      <div className="flex flex-1 flex-col gap-1">
        <div className="flex flex-wrap items-center gap-2">
          <Badge variant="neutral">{kind}</Badge>
          {valid === true && (
            <Badge variant="healthy">
              <Check className="h-3 w-3" strokeWidth={1.5} aria-hidden="true" />
              <span>Verified</span>
            </Badge>
          )}
          {valid === false && (
            <Badge variant="critical">
              <X className="h-3 w-3" strokeWidth={1.5} aria-hidden="true" />
              <span>Invalid</span>
            </Badge>
          )}
        </div>
        <p className="text-body text-foreground">{summary}</p>
        {query && (
          <code className="truncate font-mono text-caption text-muted-foreground">{query}</code>
        )}
        {citationTitle && (
          <span className="text-caption text-primary underline">{citationTitle}</span>
        )}
      </div>
    </div>
  );

  return onInspect ? (
    <button type="button" onClick={onInspect} className="w-full rounded-control hover:bg-accent">
      {content}
    </button>
  ) : (
    content
  );
}
