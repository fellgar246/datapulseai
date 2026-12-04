{% macro latest_by(primary_key) -%}
    qualify {{ primary_key }} is null or row_number() over (
        partition by {{ primary_key }}
        order by updated_at desc nulls last, _ingested_at desc, _batch_id desc
    ) = 1
{%- endmacro %}
