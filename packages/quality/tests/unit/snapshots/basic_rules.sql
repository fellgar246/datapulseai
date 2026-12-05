-- not_null
WITH "rule_rows" AS (
  SELECT
    *
  FROM QUERY_TABLE('"' || REPLACE(CURRENT_DATABASE(), '"', '""') || '".' || $relation) AS "rule_source"
  WHERE
    "order_id" IS NULL
), "rule_totals" AS (
  SELECT
    COUNT(*) AS "observed_value"
  FROM "rule_rows"
)
SELECT
  "rule_totals"."observed_value",
  NOT "rule_totals"."observed_value" > 0 AS "passed",
  "rule_totals"."observed_value" > 0 AS "has_sample",
  "rule_sample".*
FROM "rule_totals"
LEFT JOIN (
  SELECT
    *
  FROM "rule_rows"
  LIMIT 20
) AS "rule_sample"
  ON "rule_totals"."observed_value" > 0;

-- unique
WITH "rule_rows" AS (
  SELECT
    *
  FROM QUERY_TABLE('"' || REPLACE(CURRENT_DATABASE(), '"', '""') || '".' || $relation) AS "rule_source"
  WHERE
    NOT "order_id" IS NULL
  QUALIFY
    COUNT(*) OVER (PARTITION BY "order_id") > 1
), "rule_totals" AS (
  SELECT
    COUNT(*) AS "observed_value"
  FROM "rule_rows"
)
SELECT
  "rule_totals"."observed_value",
  NOT "rule_totals"."observed_value" > 0 AS "passed",
  "rule_totals"."observed_value" > 0 AS "has_sample",
  "rule_sample".*
FROM "rule_totals"
LEFT JOIN (
  SELECT
    *
  FROM "rule_rows"
  LIMIT 20
) AS "rule_sample"
  ON "rule_totals"."observed_value" > 0;

-- accepted_values
WITH "rule_rows" AS (
  SELECT
    *
  FROM QUERY_TABLE('"' || REPLACE(CURRENT_DATABASE(), '"', '""') || '".' || $relation) AS "rule_source"
  WHERE
    NOT "channel" IN ($value_0, $value_1)
), "rule_totals" AS (
  SELECT
    COUNT(*) AS "observed_value"
  FROM "rule_rows"
)
SELECT
  "rule_totals"."observed_value",
  NOT "rule_totals"."observed_value" > 0 AS "passed",
  "rule_totals"."observed_value" > 0 AS "has_sample",
  "rule_sample".*
FROM "rule_totals"
LEFT JOIN (
  SELECT
    *
  FROM "rule_rows"
  LIMIT 20
) AS "rule_sample"
  ON "rule_totals"."observed_value" > 0;

-- range
WITH "rule_rows" AS (
  SELECT
    *
  FROM QUERY_TABLE('"' || REPLACE(CURRENT_DATABASE(), '"', '""') || '".' || $relation) AS "rule_source"
  WHERE
    "amount" < $min OR "amount" > $max
), "rule_totals" AS (
  SELECT
    COUNT(*) AS "observed_value"
  FROM "rule_rows"
)
SELECT
  "rule_totals"."observed_value",
  NOT "rule_totals"."observed_value" > 0 AS "passed",
  "rule_totals"."observed_value" > 0 AS "has_sample",
  "rule_sample".*
FROM "rule_totals"
LEFT JOIN (
  SELECT
    *
  FROM "rule_rows"
  LIMIT 20
) AS "rule_sample"
  ON "rule_totals"."observed_value" > 0;

-- regex
WITH "rule_rows" AS (
  SELECT
    *
  FROM QUERY_TABLE('"' || REPLACE(CURRENT_DATABASE(), '"', '""') || '".' || $relation) AS "rule_source"
  WHERE
    NOT REGEXP_MATCHES("currency", $pattern)
), "rule_totals" AS (
  SELECT
    COUNT(*) AS "observed_value"
  FROM "rule_rows"
)
SELECT
  "rule_totals"."observed_value",
  NOT "rule_totals"."observed_value" > 0 AS "passed",
  "rule_totals"."observed_value" > 0 AS "has_sample",
  "rule_sample".*
FROM "rule_totals"
LEFT JOIN (
  SELECT
    *
  FROM "rule_rows"
  LIMIT 20
) AS "rule_sample"
  ON "rule_totals"."observed_value" > 0;

-- row_count
WITH "rule_rows" AS (
  SELECT
    *
  FROM QUERY_TABLE('"' || REPLACE(CURRENT_DATABASE(), '"', '""') || '".' || $relation) AS "rule_source"
), "rule_totals" AS (
  SELECT
    COUNT(*) AS "observed_value"
  FROM "rule_rows"
)
SELECT
  "rule_totals"."observed_value",
  NOT (
    "rule_totals"."observed_value" < $min OR "rule_totals"."observed_value" > $max
  ) AS "passed",
  "rule_totals"."observed_value" > 0 AS "has_sample",
  "rule_sample".*
FROM "rule_totals"
LEFT JOIN (
  SELECT
    *
  FROM "rule_rows"
  LIMIT 20
) AS "rule_sample"
  ON "rule_totals"."observed_value" < $min OR "rule_totals"."observed_value" > $max;
