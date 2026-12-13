import { Database, Layers, Table2 } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { HealthDot, type HealthState } from "@/components/datapulse/health-dot";

export interface LineageColumn {
  name: string;
  dataType: string;
}

export interface LineageNodeProps {
  nodeId: string;
  layer: "source" | "raw" | "staging" | "marts";
  health: HealthState;
  incidentId?: string;
  columns?: LineageColumn[];
}

export function LineageNode({
  nodeId,
  layer,
  health,
  incidentId,
  columns,
}: LineageNodeProps) {
  const Icon = layer === "source" ? Database : layer === "marts" ? Layers : Table2;
  return (
    <div className="w-64 rounded-card border border-border bg-card p-3">
      <div className="flex items-center justify-between gap-2">
        <div className="flex items-center gap-1.5 truncate">
          <Icon className="h-4 w-4 shrink-0 text-muted-foreground" strokeWidth={1.5} aria-hidden="true" />
          <code className="truncate font-mono text-caption font-medium text-foreground">
            {nodeId}
          </code>
        </div>
        <HealthDot state={health} label={layer} />
      </div>
      {incidentId && (
        <div className="mt-2">
          <Badge variant="critical">
            <span className="font-mono">{incidentId}</span>
          </Badge>
        </div>
      )}
      {columns && columns.length > 0 && (
        <ul className="mt-2 divide-y divide-border border-t border-border pt-1.5">
          {columns.map((col) => (
            <li key={col.name} className="flex items-center justify-between py-1 font-mono text-caption">
              <span className="text-foreground">{col.name}</span>
              <span className="text-muted-foreground">{col.dataType}</span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
