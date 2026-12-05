# DataPulse Quality Rules

Declare quality rules in `rules/<dataset>.yaml`. Each document names a dataset
such as `staging.stg_orders`, can name an owner, and supplies a `rules` list.
Each rule has a unique `id`, a `type`, and the fields for that type. A rule can
set `severity` to `low`, `medium`, `high`, or `critical`. It otherwise inherits
`defaults.severity`, which defaults to `medium`.

| Type | Fields |
| --- | --- |
| `not_null` | `column` |
| `unique` | `column` as a single name or a list of names for a composite key |
| `accepted_values` | `column`, nonempty `values` list of strings, numbers, or booleans |
| `range` | `column`, numeric `min` and/or `max` |
| `regex` | `column`, `pattern` |
| `row_count` | Nonnegative integer `min` and/or `max` |
| `freshness` | `column`, positive `max_lag` in seconds (`s`), minutes (`m`), hours (`h`), or days (`d`) |
| `referential` | `column`, `ref` in `schema.table.column` form |
| `reconciliation` | `left` and `right` SQL queries, nonnegative `tolerance_pct` |
| `custom_sql` | `sql` |

Bounds are inclusive. Use plain column names and `schema.table` dataset names.
Quote values such as `on` or dates when they represent strings.
The ingestion pipeline manages `contract` rules separately.

Call `load_rule_file(path)` to validate one file or `load_rules(directory)` to
load the directory's `*.yaml` files in filename order. The loader returns typed
rule sets with resolved severities. It rejects duplicate IDs across the files
being loaded. Errors raise `InvalidInputError` and identify the file, one-based
line, and reason.

## Compile and evaluate rules

`compile_rule(TableRef.parse(dataset), rule, dialect=warehouse.dialect)` builds
a parameterized DuckDB query. The compiled rule exposes its SQL, bound
parameters, and threshold. `compiled.evaluate(warehouse)` returns the observed
value, whether the rule passed, and a sample of up to 20 rows from the same query.

Column rules observe the number of failing rows. `unique` counts every row in a
repeated non-null value group. Composite keys group rows by the column tuple,
including null members. `not_null` detects nulls and other single-column rules
skip them. `regex` uses a substring match unless the pattern is anchored.
`row_count` observes the whole-table count and samples table rows when a bound
is violated. An empty table can fail a minimum count and yield an empty sample.

`freshness` measures the age in seconds of the most recent timestamp. It uses
DuckDB's current time unless you provide a timezone-aware `as_of`. A table
without an observed timestamp fails the check with a null observed value.
`referential` counts rows whose non-null key has no match in the reference table.

`reconciliation` compares two queries that each return one numeric value. It
measures the absolute difference as a percentage of the absolute left value and
passes when the result is within `tolerance_pct`. Two zeros match, and an
undefined percentage fails with a null observation. A failed comparison
includes both values in the sample.

`custom_sql` treats every returned row as a failure. It and `reconciliation`
validate each query as a single read-only `SELECT` using SQLGlot. Use named
warehouse tables and recognized SQL functions. Bind placeholders such as
`:date` through `compile_rule(..., parameters={"date": run_date})`.

## Run checks on materialization

Dagster loads the rule files from the repository's `rules/` directory and runs
the configured YAML checks when a successful materialization completes. It
uses the same reference time as profiling and supplies its date for `:date`.
Each rule definition is registered in Postgres and changes create a new version.
Existing contracts keep their `contract` origin and their own rule IDs.

Check results and profiles commit together. A compilation or execution error
produces an `error` result and the other rules continue. A failed check emits
`check.failed` after `pipeline_run.completed` is published. Pending events stay
with the run until Redis accepts them. Consumers can deduplicate retries using
the check result ID.

## Import generic dbt tests

Dagster loads the dbt manifest when it registers the dataset catalog.
`load_dbt_rules(path)` converts the built-in `not_null`, `unique`,
`accepted_values`, and `relationships` tests into quality rule definitions.
Relationships use the physical schema and alias of the resolved target.
`unique` supports plain columns and composite `row(...)` keys.
dbt warnings map to `medium` severity and dbt errors map to `high`.

`import_dbt_rules(session, rules)` records those definitions with `origin="dbt"`
using the manifest test IDs as stable keys. Reimporting an unchanged definition
reuses its version. Dagster's `dbt build` runs the dbt tests. Custom macros,
filtered tests, and tests with custom failure thresholds keep their dbt behavior.
