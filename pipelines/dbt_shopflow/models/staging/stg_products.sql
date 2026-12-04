with typed as (
    select
        cast(product_id as bigint) as product_id,
        cast(sku as varchar) as sku,
        cast(name as varchar) as name,
        cast(category as varchar) as category,
        cast(price as decimal(18, 2)) as price,
        cast(is_active as boolean) as is_active,
        cast(created_at as timestamptz) as created_at,
        cast(updated_at as timestamptz) as updated_at,
        _ingested_at,
        _batch_id
    from {{ source('raw', 'products') }}
)

select * exclude (_ingested_at, _batch_id)
from typed
{{ latest_by('product_id') }}
