"use client";

import * as React from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { toast } from "sonner";

import {
  RulesView,
  type RuleSuggestionItem,
  type RuleTableItem,
} from "@/components/datapulse/rules/rules-view";
import { ApiProblemError, useAuth } from "@/lib/api";

function RulesContainer() {
  const { client, token, user } = useAuth();
  const router = useRouter();
  const searchParams = useSearchParams();
  const activeTab = searchParams?.get("tab") === "suggestions" ? "suggestions" : "rules";

  const [rules, setRules] = React.useState<RuleTableItem[]>([]);
  const [suggestions, setSuggestions] = React.useState<RuleSuggestionItem[]>([]);
  const [loading, setLoading] = React.useState(true);
  const [error, setError] = React.useState<{ message: string; code: string } | null>(null);

  const load = React.useCallback(async () => {
    if (!token) {
      setLoading(false);
      return;
    }
    setError(null);
    try {
      const [checksPage, sugPage] = await Promise.all([
        client.listChecks(),
        client.listRuleSuggestions(new URLSearchParams("status=pending")),
      ]);

      const latestByRule = new Map<string, RuleTableItem>();
      for (const chk of checksPage.items) {
        if (!latestByRule.has(chk.rule_key)) {
          latestByRule.set(chk.rule_key, {
            id: chk.rule_id,
            ruleKey: chk.rule_key,
            dataset: chk.dataset,
            ruleType: chk.rule_type,
            severity: chk.severity,
            status: chk.status === "passed" ? "passed" : "failed",
            observedValue: chk.observed_value,
            lastRunAt: chk.created_at,
            origin: "yaml",
          });
        }
      }
      setRules(Array.from(latestByRule.values()));
      setSuggestions(
        sugPage.items.map((s) => ({
          id: s.id,
          ruleType: s.rule_type,
          rationale: s.rationale,
          definition: s.definition,
          status: s.status,
        }))
      );
    } catch (err) {
      if (err instanceof ApiProblemError) {
        setError({ message: err.detail, code: err.code });
      } else {
        setError({ message: "Couldn't load rules", code: "network_error" });
      }
    } finally {
      setLoading(false);
    }
  }, [client, token]);

  React.useEffect(() => {
    void load();
  }, [load]);

  const canEdit =
    user?.role === "engineer" || user?.role === "approver" || user?.role === "admin";

  const handleAccept = async (id: string) => {
    try {
      const res = await client.acceptRuleSuggestion(id);
      toast.success(`Accepted rule ${res.rule_key ?? ""}`);
      void load();
    } catch (err) {
      if (err instanceof ApiProblemError) {
        toast.error(`${err.detail} (${err.code})`);
      }
    }
  };

  const handleDismiss = async (id: string) => {
    try {
      await client.dismissRuleSuggestion(id);
      toast.info("Rule suggestion dismissed");
      void load();
    } catch (err) {
      if (err instanceof ApiProblemError) {
        toast.error(`${err.detail} (${err.code})`);
      }
    }
  };

  return (
    <RulesView
      rules={rules}
      suggestions={suggestions}
      activeTab={activeTab}
      canEdit={canEdit}
      loading={loading}
      error={error}
      onTabChange={(tab) => router.replace(`/rules?tab=${tab}`)}
      onAcceptSuggestion={(id) => void handleAccept(id)}
      onDismissSuggestion={(id) => void handleDismiss(id)}
      onRetry={() => void load()}
    />
  );
}

export default function RulesPage() {
  return (
    <React.Suspense fallback={<div className="p-6 text-body text-muted-foreground">Loading...</div>}>
      <RulesContainer />
    </React.Suspense>
  );
}
