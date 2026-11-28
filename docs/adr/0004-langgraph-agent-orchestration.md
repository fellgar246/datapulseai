# ADR-0004: LangGraph to orchestrate agents

- **Status:** Accepted
- **Date:** 2026-11-27

## Context

The agents (triage, root cause analysis, SQL and remediation) run multi-step investigations: plan, call tools, form hypotheses, verify evidence and conclude. Investigations must stream each step to the console, respect step, token and cost budgets, survive worker restarts, and pause for a human decision before any remediation is executed.

## Decision

We will use **LangGraph** to model each agent as an explicit state graph, with the Anthropic SDK (Claude) behind an `LLMProvider` interface. Checkpoints persist investigation state, and graph interrupts implement the human-in-the-loop pause before remediation.

## Alternatives considered

| Option | Why it was not chosen |
|---|---|
| Hand-written agent loop | Full control, but we would reimplement checkpointing, interrupts and streaming. |
| PydanticAI | Strong typed outputs, but less mature support for long-running graphs with interrupts and resumable state. |
| Higher-level agent frameworks | Hide control flow, which makes budgets, guardrails and evaluation harder to reason about. |

## Consequences

- **Positive:** control flow is explicit and testable node by node; budgets and guardrails are graph edges, not prompt text.
- **Positive:** checkpoints and interrupts give resumable investigations and a natural approval pause.
- **Negative:** adds a framework dependency whose API evolves quickly; versions must be pinned.
- **Negative:** contributors need to learn LangGraph concepts.
