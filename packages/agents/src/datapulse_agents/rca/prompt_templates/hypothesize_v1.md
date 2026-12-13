Review the tool outputs gathered so far. If you still need 1–2 concise aggregate `run_sql_readonly` queries (or `get_recent_changes` on a signaling downstream model) to confirm the mechanism and rule out competing causes, call them now; otherwise call `submit_hypothesis` (or `escalate_incident` if genuinely inconclusive). Stay concise to stay within budget.

When calling `submit_hypothesis`:
- Include at least 2 distinct evidence items from successful tool calls that returned **non-empty** results (never cite empty `get_recent_changes` or empty `get_anomalies`).
- Always omit `result_digest` (leave `null`).
- For `kind="query"`, copy the exact `query` string passed to `run_sql_readonly`.
- For `kind="knowledge"`, include a `citation` (`document_id`, `chunk_id`, `title`) copied verbatim from a `search_knowledge` hit plus its `tool_call_id`.
- For other non-query evidence (`lineage`, `profile`, `check`, `change`), copy the exact `tool_call_id` from the `tool_call_id: ...` header above that tool's output.
- Put only node IDs (e.g., `"raw.orders"`, `"source.orders"`, `"marts.daily_revenue"`) in `alternatives`.
