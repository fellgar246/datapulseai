"use client";

import * as React from "react";
import { useRouter, useSearchParams } from "next/navigation";

import {
  LineageExplorerView,
  type LineageGraphEdge,
  type LineageGraphNode,
  type LineageLayer,
  type LineageLevel,
  type LineageViewMode,
} from "@/components/datapulse/lineage";
import { ApiProblemError, useAuth } from "@/lib/api";

function LineageContainer() {
  const { client, token } = useAuth();
  const router = useRouter();
  const searchParams = useSearchParams();

  const rootParam = searchParams?.get("root") ?? null;
  const levelParam = (searchParams?.get("level") as LineageLevel) || "table";
  const modeParam = (searchParams?.get("view") as LineageViewMode) || "graph";
  const depthParam = Number(searchParams?.get("depth") || "2");

  const [nodes, setNodes] = React.useState<LineageGraphNode[]>([]);
  const [edges, setEdges] = React.useState<LineageGraphEdge[]>([]);
  const [selectedNodeId, setSelectedNodeId] = React.useState<string | null>(rootParam);
  const [blastMode, setBlastMode] = React.useState(false);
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
      if (rootParam) params.set("root", rootParam);
      params.set("depth", String(depthParam));
      const [graph, dsPage] = await Promise.all([
        client.getLineageGraph(params),
        client.listDatasets(),
      ]);
      const dsByNode = new Map(dsPage.items.map((d) => [d.node_id, d]));

      const columnsByParent = new Map<string, { name: string; dataType: string }[]>();
      for (const n of graph.nodes) {
        if (n.kind === "column" && n.parent_node_id) {
          const list = columnsByParent.get(n.parent_node_id) ?? [];
          list.push({
            name: n.node_id.split(".").pop() ?? n.node_id,
            dataType: String(n.attributes.data_type ?? "unknown"),
          });
          columnsByParent.set(n.parent_node_id, list);
        }
      }

      const tableNodes: LineageGraphNode[] = graph.nodes
        .filter((n) => n.kind !== "column")
        .map((n) => {
          const ds = dsByNode.get(n.node_id);
          return {
            nodeId: n.node_id,
            layer: (n.layer as LineageLayer) ?? "raw",
            health: ds?.health ?? "unknown",
            owner: ds?.owner ?? null,
            columns: columnsByParent.get(n.node_id),
          };
        });

      setNodes(tableNodes);
      setEdges(graph.edges);
    } catch (err) {
      if (err instanceof ApiProblemError) {
        setError({ message: err.detail, code: err.code });
      } else {
        setError({ message: "Couldn't load lineage", code: "lineage_unavailable" });
      }
    } finally {
      setLoading(false);
    }
  }, [client, depthParam, rootParam, token]);

  React.useEffect(() => {
    void load();
  }, [load]);

  const updateUrl = (mutator: (p: URLSearchParams) => void) => {
    const next = new URLSearchParams(searchParams?.toString() ?? "");
    mutator(next);
    router.replace(`/lineage?${next.toString()}`);
  };

  return (
    <LineageExplorerView
      nodes={nodes}
      edges={edges}
      selectedNodeId={selectedNodeId}
      level={levelParam}
      viewMode={modeParam}
      blastRadiusMode={blastMode}
      depth={depthParam}
      loading={loading}
      error={error}
      onSelectNode={(id) => {
        setSelectedNodeId(id);
        updateUrl((p) => (id ? p.set("root", id) : p.delete("root")));
      }}
      onLevelChange={(lvl) => updateUrl((p) => p.set("level", lvl))}
      onViewModeChange={(mode) => updateUrl((p) => p.set("view", mode))}
      onToggleBlastRadius={() => setBlastMode((v) => !v)}
      onExpandDepth={() => updateUrl((p) => p.set("depth", String(Math.min(5, depthParam + 1))))}
      onRetry={() => void load()}
    />
  );
}

export default function LineagePage() {
  return (
    <React.Suspense fallback={<div className="p-6 text-body text-muted-foreground">Loading...</div>}>
      <LineageContainer />
    </React.Suspense>
  );
}
