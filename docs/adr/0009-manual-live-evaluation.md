# ADR-0009: LLM cassettes in CI, full evaluation on demand

- **Status:** Accepted
- **Date:** 2026-12-26

## Context

[ADR-0008](0008-llm-cassettes-in-ci.md) chose LLM cassettes for CI and a full evaluation with the real model, nightly or on demand. A nightly run repeats the evaluation even when no prompt, tool or model has changed, and with an API key configured each run costs money.

## Decision

We will keep the **cassettes** from ADR-0008: unit, integration and end-to-end tests replay recorded LLM responses through the `LLMProvider` interface, and a deterministic subset of the evaluation harness also runs on them in CI.

The **full evaluation** with the real model runs **only on demand**, from the [`Eval Live (LLM)`](../../.github/workflows/eval-live.yml) workflow or with `make eval`. The workflow stores its report as an artifact. Run it after changing prompts, agent tools or the model.

## Alternatives considered

| Option | Why it was not chosen |
|---|---|
| Keep the nightly schedule | Pays for repeated runs when nothing has changed. |
| Run it on every push to `main` | Slow and costly, and most changes do not affect the agents. |
| Remove the live evaluation | Leaves no signal of how the real model behaves. |

## Consequences

- **Positive:** fast, free and deterministic CI; contributors can run all tests without an API key.
- **Positive:** the project pays for a live evaluation only when someone asks for one.
- **Negative:** nobody is told when the provider's model changes behavior; a regression stays hidden until the next manual run.
- **Negative:** cassettes go stale when prompts or tools change and must be re-recorded deliberately.
