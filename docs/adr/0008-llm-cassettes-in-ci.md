# ADR-0008: LLM cassettes in CI, full evaluation nightly

- **Status:** Superseded by [ADR-0009](0009-manual-live-evaluation.md)
- **Date:** 2026-11-27

## Context

Agent code must be tested on every pull request, but calling a real LLM in CI is slow, costs money, needs secrets and produces non-deterministic results that make tests flaky. Still, we need a real signal of agent quality as prompts and models change.

## Decision

We will record LLM responses as **cassettes** and replay them through the `LLMProvider` interface in unit, integration and end-to-end tests, so CI runs deterministically, offline and for free. A deterministic subset of the evaluation harness also runs on cassettes in CI. The **full evaluation** with the real model runs nightly or on demand, and its report is stored as an artifact.

## Alternatives considered

| Option | Why it was not chosen |
|---|---|
| Real LLM calls in every CI run | Slow, costly, flaky, and requires secrets on every pull request. |
| Mocks written by hand | Drift from real model behavior and are tedious to maintain. |
| No automated agent tests | Regressions in prompts or tool wiring would go unnoticed. |

## Consequences

- **Positive:** fast, free and deterministic CI; contributors can run all tests without an API key.
- **Positive:** the nightly evaluation still tracks real quality, cost and latency.
- **Negative:** cassettes go stale when prompts or tools change and must be re-recorded deliberately.
- **Negative:** a passing CI run does not prove the real model still behaves the same; the nightly report closes that gap.
