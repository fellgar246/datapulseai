# ADR-0007: A simulator with ground truth as the source of truth for evaluation

- **Status:** Accepted
- **Date:** 2026-11-27

## Context

Claims such as "the agent finds the root cause" are only meaningful if they can be measured. Real production incidents are rare, private and lack a reliable record of their true cause. We need repeatable failures with a known answer to measure detection recall, time to detection, root cause accuracy and remediation success.

## Decision

We will build a **pipeline simulator** for a fictional e-commerce (ShopFlow) that generates seeded synthetic data and injects failures from a catalog of YAML scenarios (schema drift, duplicate ingestion, late data, null explosions, distribution shift, missing partitions and broken transformation logic). Each injected failure is recorded in a ground-truth log stored in a separate schema that agents cannot read. The evaluation harness runs each scenario across several seeds and compares the platform's findings against that log.

## Alternatives considered

| Option | Why it was not chosen |
|---|---|
| Public datasets with manually labeled issues | Few incidents, labels are subjective and not reproducible on demand. |
| Hand-checked demos | Not measurable and easy to cherry-pick. |
| LLM-as-judge only | Useful for explanation quality, but not a substitute for a known correct answer. |

## Consequences

- **Positive:** agent quality becomes a set of objective, trackable metrics that can gate changes.
- **Positive:** the demo is reproducible from a seed.
- **Negative:** synthetic failures may be easier than real ones; the scenario catalog must keep growing in realism.
- **Negative:** the ground-truth schema needs strict access control so it never leaks into agent context.
