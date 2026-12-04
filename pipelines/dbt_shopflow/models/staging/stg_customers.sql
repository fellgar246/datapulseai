with typed as (
    select
        cast(customer_id as bigint) as customer_id,
        cast(full_name as varchar) as full_name,
        cast(email as varchar) as email,
        cast(phone as varchar) as phone,
        cast(country as varchar) as country,
        cast(city as varchar) as city,
        cast(created_at as timestamptz) as created_at,
        cast(updated_at as timestamptz) as updated_at,
        _ingested_at,
        _batch_id
    from {{ source('raw', 'customers') }}
)

select * exclude (_ingested_at, _batch_id)
from typed
{{ latest_by('customer_id') }}
