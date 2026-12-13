import { fireEvent, render, screen } from "@testing-library/react";
import axe from "axe-core";
import { describe, expect, it, vi } from "vitest";

import {
  ApprovalsView,
  type PlanQueueItem,
  type PlanReviewData,
} from "@/components/datapulse/approvals";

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
});
