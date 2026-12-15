import { fireEvent, render, screen } from "@testing-library/react";
import axe from "axe-core";
import { describe, expect, it, vi } from "vitest";

import {
  ApprovalsView,
  type PlanQueueItem,
  type PlanReviewData,
} from "@/components/datapulse/approvals";
import { StatusBadge, type DomainStatus } from "@/components/datapulse/status-badge";
import { incidentNumberForPlan, parseDryRun } from "@/lib/approvals";

const QUEUE: PlanQueueItem[] = [
  {
    id: "plan-7",
    number: 7,
    incidentId: "inc-12",
    incidentNumber: 12,
    incidentTitle: "Revenue spike",
    action: "sql_patch",
    risk: "high",
    status: "proposed",
  },
];

const HIGH_RISK_PLAN: PlanReviewData = {
  id: "plan-7",
  number: 7,
  incidentId: "inc-12",
  incidentNumber: 12,
  action: "sql_patch",
  targetNodes: ["marts.daily_revenue"],
  statements: ["UPDATE marts.daily_revenue SET revenue = revenue / 100"],
  rollback: ["UPDATE marts.daily_revenue SET revenue = revenue * 100"],
  risk: "high",
  requiresApprovers: 2,
  rationale: "Correct 100x scaling error.",
  status: "proposed",
  approvals: [{ userId: "user-1", actor: "approver1@datapulse.local", decision: "approve" }],
  dryRun: {
    passed: true,
    rowsAffected: 1284,
    passedChecks: 6,
    failedChecks: 0,
    metricDiffs: [{ name: "marts.daily_revenue.revenue (avg)", before: "15000", after: "150" }],
    error: null,
  },
};

describe("ApprovalsView (UI-APR-01 to UI-APR-09)", () => {
  it("enforces high-risk checklist and explicit Submit review, and passes axe-core", async () => {
    const onSubmit = vi.fn();
    const { container } = render(
      <ApprovalsView
        queue={QUEUE}
        selectedPlan={HIGH_RISK_PLAN}
        currentUserId="user-2"
        canApprove
        onSelectPlan={vi.fn()}
        onSubmitDecision={onSubmit}
      />
    );

    const submitBtn = screen.getByRole("button", { name: "Submit review" });
    expect(submitBtn).toBeDisabled();

    // Selecting Approve without ticking high-risk checklist keeps Submit disabled (UI-APR-05)
    fireEvent.click(screen.getByLabelText("Approve"));
    expect(submitBtn).toBeDisabled();

    // Ticking checklist enables Submit review
    fireEvent.click(screen.getByLabelText(/I reviewed the change, the dry-run and the rollback/));
    expect(submitBtn).toBeEnabled();

    fireEvent.click(submitBtn);
    expect(onSubmit).toHaveBeenCalledWith("plan-7", "approve", "");

    // Expand rollback statements
    fireEvent.click(screen.getByRole("button", { name: /Rollback \(1 statements\)/ }));
    expect(screen.getAllByText(/revenue \* 100/)).toHaveLength(2);

    const results = await axe.run(container, {
      rules: { "color-contrast": { enabled: false } },
    });
    expect(
      results.violations.filter((v) => v.impact === "serious" || v.impact === "critical")
    ).toEqual([]);
  });

  it("requires a comment when requesting changes (UI-APR-07)", () => {
    const onSubmit = vi.fn();
    render(
      <ApprovalsView
        queue={QUEUE}
        selectedPlan={HIGH_RISK_PLAN}
        currentUserId="user-2"
        canApprove
        onSelectPlan={vi.fn()}
        onSubmitDecision={onSubmit}
      />
    );

    fireEvent.click(screen.getByLabelText("Request changes"));
    const submitBtn = screen.getByRole("button", { name: "Submit review" });
    expect(submitBtn).toBeDisabled();

    fireEvent.change(screen.getByLabelText(/Comment/), {
      target: { value: "Scope patch to country='MX' only." },
    });
    expect(submitBtn).toBeEnabled();
    fireEvent.click(submitBtn);
    expect(onSubmit).toHaveBeenCalledWith(
      "plan-7",
      "request_changes",
      "Scope patch to country='MX' only."
    );
  });

  it("hides decision controls for non-approvers and blocks approval when dry-run fails", () => {
    const { rerender } = render(
      <ApprovalsView
        queue={QUEUE}
        selectedPlan={HIGH_RISK_PLAN}
        currentUserId="viewer-1"
        canApprove={false}
        onSelectPlan={vi.fn()}
        onSubmitDecision={vi.fn()}
      />
    );

    expect(screen.getByText("Waiting for an approver")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Submit review" })).not.toBeInTheDocument();

    // Failed dry-run disables Approve radio (UI-APR-03)
    rerender(
      <ApprovalsView
        queue={QUEUE}
        selectedPlan={{
          ...HIGH_RISK_PLAN,
          dryRun: {
            passed: false,
            rowsAffected: 1284,
            passedChecks: 5,
            failedChecks: 1,
            metricDiffs: [],
            error: null,
          },
        }}
        currentUserId="user-2"
        canApprove
        onSelectPlan={vi.fn()}
        onSubmitDecision={vi.fn()}
      />
    );
    expect(screen.getByLabelText("Approve")).toBeDisabled();
  });

  it("shows a failed dry-run with its error instead of a green check", () => {
    render(
      <ApprovalsView
        queue={QUEUE}
        selectedPlan={{
          ...HIGH_RISK_PLAN,
          dryRun: {
            passed: false,
            rowsAffected: 0,
            passedChecks: 0,
            failedChecks: 0,
            metricDiffs: [],
            error: "invalid SQL statement in remediation plan: Invalid expression",
          },
        }}
        currentUserId="user-2"
        canApprove
        onSelectPlan={vi.fn()}
        onSubmitDecision={vi.fn()}
      />
    );

    expect(screen.getByText(/Failed · 0 passed · 0 failed/)).toBeInTheDocument();
    expect(screen.queryByText(/^Passed/)).not.toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent(
      "invalid SQL statement in remediation plan: Invalid expression"
    );
    expect(screen.getByLabelText("Approve")).toBeDisabled();
  });

  it("keeps Approve disabled until the dry-run has run", () => {
    render(
      <ApprovalsView
        queue={QUEUE}
        selectedPlan={{ ...HIGH_RISK_PLAN, dryRun: null }}
        currentUserId="user-2"
        canApprove
        onSelectPlan={vi.fn()}
        onSubmitDecision={vi.fn()}
      />
    );

    expect(screen.getByText(/dry-run for this plan has not finished yet/)).toBeInTheDocument();
    expect(screen.getByLabelText("Approve")).toBeDisabled();
    expect(screen.getByText(/Approve is available once the sandbox dry-run passes/)).toBeInTheDocument();
  });

  it("shows a passing dry-run as passed", () => {
    render(
      <ApprovalsView
        queue={QUEUE}
        selectedPlan={HIGH_RISK_PLAN}
        currentUserId="user-2"
        canApprove
        onSelectPlan={vi.fn()}
        onSubmitDecision={vi.fn()}
      />
    );
    expect(screen.getByText(/Passed · 6 passed · 0 failed/)).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.getByLabelText("Approve")).toBeEnabled();
  });
});

describe("approvals helpers", () => {
  it("keeps the dry-run error and verdict from the stored summary", () => {
    expect(
      parseDryRun({
        passed: false,
        rows_affected: 0,
        failing_checks_before: 0,
        failing_checks_after: 0,
        sample_diff: [],
        error: "invalid SQL statement in remediation plan",
      })
    ).toEqual({
      passed: false,
      rowsAffected: 0,
      passedChecks: 0,
      failedChecks: 0,
      metricDiffs: [],
      error: "invalid SQL statement in remediation plan",
    });
    expect(parseDryRun(null)).toBeNull();
  });

  it("looks up the incident number of a plan whose incident left the queue", async () => {
    const getIncident = vi.fn().mockResolvedValue({ number: 42 });
    const plan = { id: "plan-9", incident_id: "inc-42" };

    expect(await incidentNumberForPlan(plan, new Map(), getIncident)).toBe(42);
    expect(getIncident).toHaveBeenCalledWith("inc-42");

    getIncident.mockClear();
    expect(await incidentNumberForPlan(plan, new Map([["plan-9", 7]]), getIncident)).toBe(7);
    expect(getIncident).not.toHaveBeenCalled();
  });
});

describe("StatusBadge", () => {
  it("labels executed plans and falls back for statuses it does not know", () => {
    const { rerender } = render(<StatusBadge status="executed" />);
    expect(screen.getByText("Executed")).toBeInTheDocument();
    rerender(<StatusBadge status={"archived" as DomainStatus} />);
    expect(screen.getByText("Unknown")).toBeInTheDocument();
  });
});
