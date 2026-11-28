# ADR-0005: Agents are strictly read-only; only the executor writes

- **Status:** Accepted
- **Date:** 2026-11-27

## Context

Agents read untrusted content: data values, documents and tool results can contain text that looks like instructions (prompt injection). An agent that can write could be tricked into changing or deleting data. At the same time, the platform must apply fixes such as SQL patches, backfills and reruns.

## Decision

We will **separate privileges**:

- Agents use database roles with read-only grants and cannot see the simulator's ground-truth schema. Their SQL goes through guardrails on the sqlglot AST: a single `SELECT` statement, an allowlist of schemas, a forced `LIMIT` and a statement timeout.
- Agents can only **propose** a typed remediation plan with a dry-run and a rollback.
- A separate **executor** service, with its own credentials, applies only plans that a human has approved (two approvers for high-risk plans). It runs the plan in a sandbox first, verifies the affected checks, and rolls back automatically if they fail.
- Every approval and execution is recorded in an append-only audit log.

## Alternatives considered

| Option | Why it was not chosen |
|---|---|
| Agents with write tools gated by prompts | Prompt-level rules are not a security boundary; injection could bypass them. |
| Single service with a runtime "approved" flag | One compromised process would hold both read and write credentials. |
| No automated execution at all | Safe, but loses the end-to-end loop and the measurable remediation outcome. |

## Consequences

- **Positive:** an injected instruction cannot cause a write, because no agent holds write credentials; this is verifiable by tests.
- **Positive:** a clear audit trail of who approved what, when and with which evidence.
- **Negative:** more moving parts (roles, executor service, approval flow).
- **Negative:** every fix waits for a human, which is intended but adds latency to resolution.
