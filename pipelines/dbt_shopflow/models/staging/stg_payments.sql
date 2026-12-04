with typed as (
    select
        cast(payment_id as varchar) as payment_id,
        cast(order_id as bigint) as order_id,
        cast(amount as decimal(18, 2)) as amount,
        cast(currency as varchar) as currency,
        cast(method as varchar) as method,
        cast(status as varchar) as status,
        cast(created_at as timestamptz) as created_at,
        cast(updated_at as timestamptz) as updated_at,
        _ingested_at,
        _batch_id
    from {{ source('raw', 'payments') }}
)

select * exclude (_ingested_at, _batch_id)
from typed
{{ latest_by('payment_id') }}
