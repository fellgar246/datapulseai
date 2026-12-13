"use client";

import * as React from "react";
import { useRouter } from "next/navigation";
import { toast } from "sonner";

import {
  SimulatorView,
  type SimulatorScenarioItem,
} from "@/components/datapulse/simulator/simulator-view";
import { ApiProblemError, useAuth } from "@/lib/api";

export default function SimulatorPage() {
  const { client, token, user } = useAuth();
  const router = useRouter();
  const [currentTick, setCurrentTick] = React.useState<number | null>(null);
  const [scenarios, setScenarios] = React.useState<SimulatorScenarioItem[]>([]);
  const [loading, setLoading] = React.useState(true);
  const [busy, setBusy] = React.useState(false);
  const [error, setError] = React.useState<{ message: string; code: string } | null>(null);

  const load = React.useCallback(async () => {
    if (!token) {
      setLoading(false);
      return;
    }
    setError(null);
    try {
      const catalog = await client.listScenarios();
      setCurrentTick(catalog.clock?.next_tick ?? null);
      setScenarios(
        catalog.scenarios.map((s) => ({
          id: s.id,
          title: s.title,
          mutation: s.mutation,
          target: s.target,
          state: s.state,
        }))
      );
    } catch (err) {
      if (err instanceof ApiProblemError) {
        setError({ message: err.detail, code: err.code });
      } else {
        setError({ message: "Couldn't load simulator catalog", code: "network_error" });
      }
    } finally {
      setLoading(false);
    }
  }, [client, token]);

  React.useEffect(() => {
    void load();
  }, [load]);

  const canControl =
    user?.role === "engineer" || user?.role === "approver" || user?.role === "admin";

  const handleActivate = async (id: string) => {
    setBusy(true);
    try {
      await client.activateScenario(id);
      toast.success(`Scenario ${id} activated`, {
        action: {
          label: "Watch detection →",
          onClick: () => router.push("/"),
        },
      });
      await load();
    } catch (err) {
      if (err instanceof ApiProblemError) {
        toast.error(`${err.detail} (${err.code})`);
      }
    } finally {
      setBusy(false);
    }
  };

  const handleDeactivate = async (id: string) => {
    setBusy(true);
    try {
      await client.deactivateScenario(id);
      toast.info(`Scenario ${id} deactivated`);
      await load();
    } catch (err) {
      if (err instanceof ApiProblemError) {
        toast.error(`${err.detail} (${err.code})`);
      }
    } finally {
      setBusy(false);
    }
  };

  const handleAdvance = async (count: number) => {
    setBusy(true);
    try {
      const res = await client.advanceTicks(count);
      const latest = res.ticks[res.ticks.length - 1];
      if (latest) setCurrentTick(latest.tick);
      toast.success(`Advanced ${count} tick(s)`);
      await load();
    } catch (err) {
      if (err instanceof ApiProblemError) {
        toast.error(`${err.detail} (${err.code})`);
      }
    } finally {
      setBusy(false);
    }
  };

  return (
    <SimulatorView
      currentTick={currentTick}
      scenarios={scenarios}
      canControl={canControl}
      busy={busy}
      loading={loading}
      error={error}
      onActivate={(id) => void handleActivate(id)}
      onDeactivate={(id) => void handleDeactivate(id)}
      onAdvanceTicks={(n) => void handleAdvance(n)}
      onRetry={() => void load()}
    />
  );
}
