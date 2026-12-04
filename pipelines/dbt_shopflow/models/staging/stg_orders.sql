with typed as (
    select
        cast(order_id as bigint) as order_id,
        cast(customer_id as bigint) as customer_id,
        cast(product_id as bigint) as product_id,
        cast(quantity as integer) as quantity,
        cast(amount as decimal(18, 2)) as amount,
        cast(currency as varchar) as currency,
        cast(country as varchar) as country,
        cast(channel as varchar) as channel,
        cast(status as varchar) as status,
        cast(created_at as timestamptz) as created_at,
        cast(updated_at as timestamptz) as updated_at,
        _ingested_at,
        _batch_id
    from {{ source('raw', 'orders') }}
)

select * exclude (_ingested_at, _batch_id)
from typed
{{ latest_by('order_id') }}
