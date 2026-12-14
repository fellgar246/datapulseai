"use client";

import * as React from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Textarea } from "@/components/ui/textarea";

export interface ApprovalBoxProps {
  requiresApprovers: 1 | 2;
  approvals: { actor: string; decision: "approve" | "request_changes" }[];
  risk: "low" | "medium" | "high";
  canApprove: boolean;
  dryRunPassed: boolean;
  alreadyVoted?: boolean;
  onSubmitDecision: (decision: "approve" | "request_changes", comment: string) => void;
}

export function ApprovalBox({
  requiresApprovers,
  approvals,
  risk,
  canApprove,
  dryRunPassed,
  alreadyVoted = false,
  onSubmitDecision,
}: ApprovalBoxProps) {
  const [decision, setDecision] = React.useState<"approve" | "request_changes" | null>(null);
  const [comment, setComment] = React.useState("");
  const [reviewed, setReviewed] = React.useState(false);

  const approveCount = approvals.filter((a) => a.decision === "approve").length;
  const needsChecklist = risk === "high";

  if (!canApprove) {
    return (
      <Card>
        <CardContent className="flex items-center justify-between p-4">
          <span className="text-body text-muted-foreground">Waiting for an approver</span>
          <Badge variant="neutral">
            {approveCount} of {requiresApprovers} approvals
          </Badge>
        </CardContent>
      </Card>
    );
  }

  const canSubmit =
    !alreadyVoted &&
    decision !== null &&
    (decision === "request_changes"
      ? comment.trim().length > 0
      : dryRunPassed && (!needsChecklist || reviewed));

  return (
    <Card>
      <CardHeader>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <CardTitle>Your review</CardTitle>
          <Badge variant={approveCount >= requiresApprovers ? "healthy" : "warning"}>
            {approveCount} of {requiresApprovers} approvals
          </Badge>
        </div>
      </CardHeader>
      <CardContent className="flex flex-col gap-3">
        {approvals.length > 0 && (
          <div className="text-caption text-muted-foreground">
            Recorded:{" "}
            {approvals.map((a) => `${a.actor} (${a.decision})`).join(", ")}
          </div>
        )}

        {needsChecklist && (
          <label className="flex items-center gap-2 text-body text-foreground">
            <input
              type="checkbox"
              checked={reviewed}
              onChange={(e) => setReviewed(e.target.checked)}
              disabled={alreadyVoted}
            />
            <span>I reviewed the change, the dry-run and the rollback</span>
          </label>
        )}

        <div className="flex flex-col gap-1">
          <label htmlFor="approval-comment" className="text-caption text-muted-foreground">
            Comment (required to request changes)
          </label>
          <Textarea
            id="approval-comment"
            value={comment}
            onChange={(e) => setComment(e.target.value)}
            disabled={alreadyVoted}
            placeholder="Add context or feedback for the agent..."
          />
        </div>

        <fieldset className="flex flex-wrap items-center justify-between gap-3">
          <legend className="sr-only">Review decision</legend>
          <div className="flex items-center gap-4">
            <label className="inline-flex items-center gap-2 text-body text-foreground">
              <input
                type="radio"
                name="review-decision"
                value="approve"
                checked={decision === "approve"}
                onChange={() => setDecision("approve")}
                disabled={alreadyVoted || !dryRunPassed}
              />
              <span>Approve</span>
            </label>
            <label className="inline-flex items-center gap-2 text-body text-foreground">
              <input
                type="radio"
                name="review-decision"
                value="request_changes"
                checked={decision === "request_changes"}
                onChange={() => setDecision("request_changes")}
                disabled={alreadyVoted}
              />
              <span>Request changes</span>
            </label>
          </div>
          {!dryRunPassed && !alreadyVoted && (
            <p className="w-full text-caption text-muted-foreground">
              Approve is available once the sandbox dry-run passes.
            </p>
          )}
          <Button
            type="button"
            disabled={!canSubmit}
            onClick={() => decision && onSubmitDecision(decision, comment.trim())}
          >
            Submit review
          </Button>
        </fieldset>
      </CardContent>
    </Card>
  );
}
