# datapulse-agents

## LLM providers

Build the configured `LLMProvider` from runtime settings. Agent call sites choose `llm_model_fast` or `llm_model_reasoning` when they construct a request.

```python
from datapulse_agents.llm import build_llm_provider
from datapulse_core.interfaces import LLMMessage, LLMRequest
from datapulse_core.settings import get_settings

settings = get_settings()
provider = build_llm_provider(settings)
completion = provider.complete(
    LLMRequest(
        model=settings.llm_model_fast,
        messages=[LLMMessage(role="user", content="Reply with the word ready.")],
        max_tokens=128,
    )
)
```

| `DATAPULSE_LLM_MODE` | Behavior |
|---|---|
| `replay` (default) | Reads the cassette for the exact request. A missing record raises `NotFoundError`. Replay runs offline without API credentials. |
| `record` | Calls Claude and atomically saves the request and response as `<sha256>.json`. A new successful recording of the same request replaces the record. |
| `live` | Calls Claude and returns the result directly. |

Set `ANTHROPIC_API_KEY` for the `live` and `record` modes. `DATAPULSE_LLM_CASSETTE_DIR` defaults to `tests/cassettes`, relative to the process working directory. A cassette contains the full prompt, tool inputs and results, and model response. Use synthetic data for versioned fixtures and a separate directory for private recordings. The hash uses canonical JSON of the request, including the model, messages, system prompt, tool schemas and generation settings.

The Claude adapter uses the Messages API and standard service tier. It exposes text and client tool calls and keeps the full assistant turn in `LLMResponse.assistant_message`. Append that turn unchanged before the user message containing the `tool_result` blocks. The configured Claude 5.5 models use adaptive thinking defaults and omit `temperature`. [Messages API](https://platform.claude.com/docs/en/api/http/messages/create) · [Tool continuations](https://platform.claude.com/docs/en/build-with-claude/thinking-tool-workflows)

### OpenAI provider

Set `DATAPULSE_LLM_PROVIDER=openai` to route live or recorded completions through the OpenAI Responses API (`store=false`, with `include=["reasoning.encrypted_content"]` for reasoning models so multi-turn tool calls preserve reasoning continuity). Configure `OPENAI_API_KEY` for `live` or `record` mode. Choose models available to your OpenAI project for `DATAPULSE_LLM_MODEL_FAST` and `DATAPULSE_LLM_MODEL_REASONING`. For example, the bundled prices include `gpt-5.4-mini`. Claude (`DATAPULSE_LLM_PROVIDER=anthropic`) remains the default. Cached input tokens reported by OpenAI are counted once and billed at the model's `cache_read` rate in `prices.toml`. Models without configured rates raise `ConfigurationError`.

## Cost configuration

`LLMUsage.input_tokens` includes uncached tokens, cache reads and cache writes. `cost_usd` uses the separate rates for uncached input, output, cache reads and the two cache write lifetimes. Models with long-context pricing select the rate band using the full input token count. Replay returns the usage and cost captured when the cassette was recorded. [Claude API pricing](https://platform.claude.com/docs/en/about-claude/pricing)

The bundled [`prices.toml`](src/datapulse_agents/llm/prices.toml) supplies standard rates in USD per million tokens for the default models. Set `DATAPULSE_LLM_PRICING_PATH` to a TOML price book to override rates or configure another model. Add a `[models.<model-id>.rates]` table for each model used in live or record mode. Use `supports_temperature = false` in its model table when the API requires omitting that parameter.

## Agent SQL

`datapulse_worker.warehouse.build_agent_sql_reader(settings)` supplies the worker with a restricted DuckDB reader. Call its `query(sql)` method to validate and execute an agent query. `validate_sql(sql)` renders a normalized query with its effective limit for display or review.

Queries use a single `SELECT` with explicitly qualified tables and views in `raw`, `staging`, or `marts`. CTEs and set operations made of `SELECT` queries are supported. Functions are limited to approved analytic built-ins. The reader resolves relations in the current warehouse catalog and checks physical scan sources in the query plan.

The reader returns up to 200 rows, preserves a smaller explicit limit and sets `truncated` when an automatic cap cuts the result. The default budget allows five seconds across warehouse access, planning and execution and an estimated maximum of one million rows per plan operator. `AgentSqlReader` accepts time and row budget overrides at construction. [DuckDB query plans](https://duckdb.org/docs/guides/meta/explain)

A rejected query carries its `rule` in the error context. Each rejection increments `datapulse_guardrail_violations_total{rule=...}` in the process handling the query. SQL and result values are excluded from the counter.

## Read tools

Open `datapulse_worker.tools.agent_tools(settings)` as a context manager. It uses the agent's PostgreSQL connection and the restricted DuckDB reader. `tools.specs` supplies the JSON Schema for each available tool. `tools.result_message(call)` validates the model's arguments, calls the tool and places its JSON result in a `<untrusted_tool_output>` block in the `tool_result` message. Text resembling a delimiter inside a result is escaped before the message is assembled.

| Tool | Output |
|---|---|
| `run_sql_readonly` | Columns, up to 200 rows, truncation status and query duration |
| `get_lineage` | Nodes and edges up to five hops upstream or downstream |
| `get_profile_history` | Ordered `(tick, value)` pairs in the last 168 ticks at most, anchored to the latest successful tick for the dataset |
| `get_check_results` | Quality check summaries from `since_tick` onward, including IDs, rule, status, severity and observed value |
| `get_anomalies` | Linked anomaly summaries with dataset, column, detector, severity and episode measurements |
| `get_recent_changes` | Deployed dbt commits with model-file patches, observed schema diffs, and model deployments for a dataset |

`get_recent_changes` takes a dataset name such as `marts.daily_revenue` and an inclusive ISO 8601 `since` timestamp with a timezone. Results are newest first by pipeline completion time. Schema diffs include the run and its comparison baseline. A dbt deployment is the first recorded materialization of a model version or a change from the previously recorded version. Dagster records the model source digest and the corresponding Git patch when available. This preserves patches from isolated dbt builds after their checkouts advance. A deployment without Git evidence has a null `commit_sha`. Each commit appears once per response.

Sensitive columns are identified by catalog tags and propagated along known column lineage. ShopFlow publishes the simulator's customer tags into lineage metadata. The worker also applies those customer tags to existing ShopFlow databases during rollout. SQL binds a typed `NULL` in place of each sensitive input, so aliases and expressions receive the masked value too. Profile history for a sensitive column preserves its ticks and returns `null` values.

## Run recording and budgets

Use `datapulse_worker.runtime.agent_recorder(settings)` to record an investigation with the worker's application database connection. The SQL and metadata tools still run through the read-only agent connection. Start a run with `start(agent, model, incident_id=...)` and use the returned run ID throughout the investigation.

- `complete(run_id, provider, request)` records the request, response, input and output tokens, cost, and latency.
- `call_tool(run_id, tools, call)` records the tool arguments and guarded result and returns the untrusted tool-result message for the conversation.
- `step(run_id, step_type, inputs)` measures other work such as checking a hypothesis. Set `output` on the yielded result to record its evidence.
- `finish(run_id, outcome, result=...)` closes a run. If the caller chooses to retry a failed operation, the previous attempt remains a recorded error step. Error steps store an error code.

| Setting | Default |
|---|---|
| `DATAPULSE_AGENT_MAX_STEPS` | 20 recorded steps |
| `DATAPULSE_AGENT_MAX_TOKENS` | 200,000 input and output tokens combined |
| `DATAPULSE_AGENT_MAX_COST_USD` | USD 0.50 |

The recorder serializes operations within each run. A result that uses the last available tokens, cost, or step may finish the run. Another step will stop before doing work. Token usage and cost become known after a completion, so a single response may cross either limit. The recorder commits that step and the budget outcome before raising `BudgetExceededError`. If the incident is still investigating, the same transaction escalates it and records a timeline event. Pass `partial_summary` to record the known findings when a step hits a limit.

## Incident triage

Call `datapulse_worker.triage.triage_incident(settings, incident_id)` to classify an incident using `DATAPULSE_LLM_MODEL_FAST`. The agent requests one structured decision and records the completion and justification. A successful retry returns the decision already recorded for the incident.

An `investigate` decision moves the incident to `investigating`. A `dismiss` decision resolves it. A `merge` moves linked anomalies and checks to another incident that is still open, resolves the duplicate, and adds a timeline entry to each incident. The model receives signal summaries and open incident IDs. The worker validates and applies the decision in a database transaction.

## Root cause investigations

Run `datapulse incident investigate INCIDENT_ID --json` to triage and investigate an incident in the CLI. Add `--enqueue` to submit it to the background worker running with `uv run --frozen python -m datapulse_worker.main`.

The RCA graph starts from the candidate root. It replays SQL evidence against the guarded warehouse and matches other evidence to distinct tool outputs recorded during the investigation. Invalid model decisions and hypotheses with insufficient verified evidence escalate the incident. A successful hypothesis is recorded for the remediation workflow.

For failed ShopFlow order amount and daily revenue reconciliations, RCA records a guarded comparison before planning. The comparison traces an amount across raw orders, staging, and captured payments, or checks the mart's count against its inputs. A hypothesis can cite the comparison as independently verified SQL evidence.

## SQL assistant

`datapulse_agents.sql.SqlAgent` converts a natural-language question into a single read-only DuckDB `SELECT` query using `DATAPULSE_LLM_MODEL_REASONING`. It selects only the relevant `raw`, `staging`, and `marts` catalog tables by matching table names, descriptions, tags, and columns, then validates and executes the generated query through `AgentTools.run_sql_readonly` (guardrails and PII masking). If guardrails or warehouse execution reject the query, the agent feeds the rejection reason back to the model and retries once before returning `status="rejected"` with `rejection_reason`. All runs and steps are recorded via `AgentRecorder`.

The retry returns the rejection in a `tool_result` linked to the model's `submit_sql_answer` tool call.
