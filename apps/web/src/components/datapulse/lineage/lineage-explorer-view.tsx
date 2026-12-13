"use client";

import * as React from "react";
import { GitBranch, List, Plus, ZoomIn, ZoomOut } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { HealthDot, type HealthState } from "@/components/datapulse/health-dot";
import { LineageNode, type LineageColumn } from "@/components/datapulse/lineage-node";
import { PropertiesPanel } from "@/components/datapulse/properties-panel";
import {
  EmptyState,
  ErrorState,
  LoadingTableSkeleton,
} from "@/components/datapulse/states";
import { cn } from "@/lib/utils";

export type LineageLayer = "source" | "raw" | "staging" | "marts";
export type LineageLevel = "table" | "column";
export type LineageViewMode = "graph" | "list";

export interface LineageGraphNode {
  nodeId: string;
  layer: LineageLayer;
  health: HealthState;
  owner?: string | null;
  incidentId?: string;
  columns?: LineageColumn[];
}

export interface LineageGraphEdge {
  upstream: string;
  downstream: string;
  origin: string;
}

export interface LineageExplorerViewProps {
  nodes: LineageGraphNode[];
  edges: LineageGraphEdge[];
  selectedNodeId: string | null;
  level: LineageLevel;
  viewMode: LineageViewMode;
  blastRadiusMode: boolean;
  depth: number;
  loading?: boolean;
  error?: { message: string; code: string } | null;
  onSelectNode: (nodeId: string | null) => void;
  onLevelChange: (level: LineageLevel) => void;
  onViewModeChange: (mode: LineageViewMode) => void;
  onToggleBlastRadius: () => void;
  onExpandDepth: () => void;
  onRetry?: () => void;
}

const LAYERS: LineageLayer[] = ["source", "raw", "staging", "marts"];

function collectReachable(
  start: string,
  edges: LineageGraphEdge[],
  direction: "up" | "down"
): Set<string> {
  const visited = new Set<string>();
  const queue = [start];
  while (queue.length > 0) {
    const curr = queue.shift()!;
    for (const edge of edges) {
      const next =
        direction === "down"
          ? edge.upstream === curr
            ? edge.downstream
            : null
          : edge.downstream === curr
            ? edge.upstream
            : null;
      if (next && !visited.has(next)) {
        visited.add(next);
        queue.push(next);
      }
    }
  }
  return visited;
}

export function LineageExplorerView({
  nodes,
  edges,
  selectedNodeId,
  level,
  viewMode,
  blastRadiusMode,
  depth,
  loading = false,
  error = null,
  onSelectNode,
  onLevelChange,
  onViewModeChange,
  onToggleBlastRadius,
  onExpandDepth,
  onRetry,
}: LineageExplorerViewProps) {
  const [layerFilter, setLayerFilter] = React.useState<Set<LineageLayer>>(
    () => new Set(LAYERS)
  );
  const [zoom, setZoom] = React.useState(100);

  const visibleNodes = React.useMemo(
    () => nodes.filter((n) => layerFilter.has(n.layer)),
    [layerFilter, nodes]
  );

  const upstreamSet = React.useMemo(
    () => (selectedNodeId ? collectReachable(selectedNodeId, edges, "up") : new Set<string>()),
    [edges, selectedNodeId]
  );
  const downstreamSet = React.useMemo(
    () => (selectedNodeId ? collectReachable(selectedNodeId, edges, "down") : new Set<string>()),
    [edges, selectedNodeId]
  );

  const selectedNode = nodes.find((n) => n.nodeId === selectedNodeId) ?? null;

  const toggleLayer = (layer: LineageLayer) => {
    setLayerFilter((prev) => {
      const next = new Set(prev);
      if (next.has(layer) && next.size > 1) next.delete(layer);
      else next.add(layer);
      return next;
    });
  };

  return (
    <div className="flex flex-col gap-4">
      {/* Header + Blast radius count (UI-LIN-06) */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-col gap-1">
          <div className="flex items-center gap-2">
            <h1 className="text-display text-foreground">Lineage explorer</h1>
            {blastRadiusMode && selectedNodeId && (
              <Badge variant="critical">
                <span className="font-mono tabular-nums">
                  Blast radius: {downstreamSet.size} downstream
                </span>
              </Badge>
            )}
          </div>
          <p className="text-caption text-muted-foreground">
            Left-to-right dependency DAG across source, raw, staging, and marts layers.
          </p>
        </div>

        {/* UI-LIN-03 & UI-LIN-07 Controls */}
        <div className="flex flex-wrap items-center gap-2">
          <div role="group" aria-label="Lineage level" className="flex items-center gap-1">
            <Button
              type="button"
              size="sm"
              variant={level === "table" ? "secondary" : "outline"}
              onClick={() => onLevelChange("table")}
            >
              Table level
            </Button>
            <Button
              type="button"
              size="sm"
              variant={level === "column" ? "secondary" : "outline"}
              onClick={() => onLevelChange("column")}
            >
              Column level
            </Button>
          </div>

          <Button
            type="button"
            size="sm"
            variant={blastRadiusMode ? "default" : "outline"}
            onClick={onToggleBlastRadius}
          >
            Blast radius
          </Button>

          <Button type="button" size="sm" variant="outline" onClick={onExpandDepth}>
            <Plus className="h-3.5 w-3.5" strokeWidth={1.5} aria-hidden="true" />
            <span>Expand depth ({depth})</span>
          </Button>

          <div role="group" aria-label="View mode" className="flex items-center gap-1">
            <Button
              type="button"
              size="sm"
              variant={viewMode === "graph" ? "secondary" : "outline"}
              onClick={() => onViewModeChange("graph")}
            >
              <GitBranch className="h-3.5 w-3.5" strokeWidth={1.5} aria-hidden="true" />
              <span>Graph</span>
            </Button>
            <Button
              type="button"
              size="sm"
              variant={viewMode === "list" ? "secondary" : "outline"}
              onClick={() => onViewModeChange("list")}
            >
              <List className="h-3.5 w-3.5" strokeWidth={1.5} aria-hidden="true" />
              <span>List</span>
            </Button>
          </div>
        </div>
      </div>

      {/* Layer filter bar */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-1.5" role="group" aria-label="Layer filters">
          {LAYERS.map((layer) => {
            const active = layerFilter.has(layer);
            return (
              <Button
                key={layer}
                type="button"
                size="sm"
                variant={active ? "secondary" : "ghost"}
                onClick={() => toggleLayer(layer)}
              >
                <span className="font-mono">{layer}</span>
              </Button>
            );
          })}
        </div>

        {viewMode === "graph" && (
          <div className="flex items-center gap-1" role="group" aria-label="Zoom controls">
            <Button
              type="button"
              size="icon"
              variant="outline"
              onClick={() => setZoom((z) => Math.max(60, z - 10))}
              aria-label="Zoom out"
            >
              <ZoomOut className="h-4 w-4" strokeWidth={1.5} aria-hidden="true" />
            </Button>
            <span className="w-12 text-center font-mono text-caption tabular-nums text-muted-foreground">
              {zoom}%
            </span>
            <Button
              type="button"
              size="icon"
              variant="outline"
              onClick={() => setZoom((z) => Math.min(140, z + 10))}
              aria-label="Zoom in"
            >
              <ZoomIn className="h-4 w-4" strokeWidth={1.5} aria-hidden="true" />
            </Button>
            <Button type="button" size="sm" variant="ghost" onClick={() => setZoom(100)}>
              Fit view
            </Button>
          </div>
        )}
      </div>

      {error ? (
        <ErrorState message={error.message} code={error.code} onRetry={onRetry} />
      ) : loading ? (
        <LoadingTableSkeleton rows={5} />
      ) : visibleNodes.length === 0 ? (
        <EmptyState
          title="No lineage nodes available"
          description="Ingest dbt manifest or OpenLineage events to populate the dependency graph."
        />
      ) : (
        <div className="grid grid-cols-1 gap-6 lg:grid-cols-4">
          <div className="lg:col-span-3">
            {viewMode === "graph" ? (
              /* UI-LIN-01: Left-to-right layered DAG */
              <Card>
                <CardContent className="overflow-x-auto p-4">
                  <div className="grid min-w-max grid-cols-4 gap-6">
                    {LAYERS.map((layer) => {
                      const layerNodes = visibleNodes.filter((n) => n.layer === layer);
                      return (
                        <div key={layer} className="flex flex-col gap-3">
                          <div className="label-caps border-b border-border pb-1">
                            {layer} ({layerNodes.length})
                          </div>
                          {layerNodes.map((node) => {
                            const isSelected = node.nodeId === selectedNodeId;
                            const isUpstream = upstreamSet.has(node.nodeId);
                            const isDownstream = downstreamSet.has(node.nodeId);
                            const dimmed =
                              selectedNodeId !== null &&
                              !isSelected &&
                              !isUpstream &&
                              !isDownstream;
                            return (
                              <button
                                key={node.nodeId}
                                type="button"
                                onClick={() => onSelectNode(isSelected ? null : node.nodeId)}
                                aria-pressed={isSelected}
                                className={cn(
                                  "rounded-card text-left transition-opacity",
                                  isSelected && "ring-2 ring-primary",
                                  blastRadiusMode &&
                                    isDownstream &&
                                    "ring-2 ring-status-critical",
                                  dimmed && "opacity-40"
                                )}
                              >
                                <LineageNode
                                  nodeId={node.nodeId}
                                  layer={node.layer}
                                  health={node.health}
                                  incidentId={node.incidentId}
                                  columns={level === "column" ? node.columns : undefined}
                                />
                              </button>
                            );
                          })}
                        </div>
                      );
                    })}
                  </div>
                </CardContent>
              </Card>
            ) : (
              /* UI-LIN-07: Alternative accessible list view */
              <div className="overflow-x-auto rounded-card border border-border bg-card">
                <table className="w-full border-collapse text-left text-body">
                  <caption className="sr-only">Lineage nodes list view</caption>
                  <thead className="border-b border-border bg-muted">
                    <tr>
                      <th scope="col" className="px-3 py-2 text-caption font-medium text-muted-foreground">
                        Node
                      </th>
                      <th scope="col" className="px-3 py-2 text-caption font-medium text-muted-foreground">
                        Layer
                      </th>
                      <th scope="col" className="px-3 py-2 text-caption font-medium text-muted-foreground">
                        Health
                      </th>
                      <th scope="col" className="px-3 py-2 text-caption font-medium text-muted-foreground">
                        Upstream
                      </th>
                      <th scope="col" className="px-3 py-2 text-caption font-medium text-muted-foreground">
                        Downstream
                      </th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-border">
                    {visibleNodes.map((node) => {
                      const upCount = edges.filter((e) => e.downstream === node.nodeId).length;
                      const downCount = edges.filter((e) => e.upstream === node.nodeId).length;
                      const isSelected = node.nodeId === selectedNodeId;
                      return (
                        <tr
                          key={node.nodeId}
                          onClick={() => onSelectNode(node.nodeId)}
                          className={cn(
                            "h-9 cursor-pointer hover:bg-accent",
                            isSelected && "bg-accent"
                          )}
                        >
                          <td className="px-3 py-1.5 font-mono text-caption text-foreground">
                            {node.nodeId}
                          </td>
                          <td className="px-3 py-1.5 font-mono text-caption text-muted-foreground">
                            {node.layer}
                          </td>
                          <td className="px-3 py-1.5">
                            <HealthDot state={node.health} />
                          </td>
                          <td className="px-3 py-1.5 font-mono text-caption tabular-nums">
                            {upCount}
                          </td>
                          <td className="px-3 py-1.5 font-mono text-caption tabular-nums">
                            {downCount}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </div>

          {/* UI-LIN-05: Right detail panel */}
          <aside aria-label="Selected node details">
            {selectedNode ? (
              <PropertiesPanel
                sections={[
                  {
                    id: "node",
                    title: "Node detail",
                    items: [
                      {
                        label: "Node ID",
                        value: <code className="font-mono">{selectedNode.nodeId}</code>,
                      },
                      { label: "Layer", value: <code className="font-mono">{selectedNode.layer}</code> },
                      { label: "Health", value: <HealthDot state={selectedNode.health} /> },
                      { label: "Owner", value: selectedNode.owner ?? "—" },
                      {
                        label: "Upstream",
                        value: <span className="font-mono tabular-nums">{upstreamSet.size}</span>,
                      },
                      {
                        label: "Downstream",
                        value: <span className="font-mono tabular-nums">{downstreamSet.size}</span>,
                      },
                    ],
                  },
                ]}
              />
            ) : (
              <Card>
                <CardHeader>
                  <CardTitle>Node detail</CardTitle>
                </CardHeader>
                <CardContent className="text-caption text-muted-foreground">
                  Select a node in the graph or list to highlight its upstream and downstream
                  dependencies.
                </CardContent>
              </Card>
            )}
          </aside>
        </div>
      )}
    </div>
  );
}
