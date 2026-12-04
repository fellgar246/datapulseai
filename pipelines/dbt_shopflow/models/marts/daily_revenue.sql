with captured_orders as (
    -- Several payment attempts can refer to the same order.
    select distinct order_id
    from {{ ref('stg_payments') }}
    where status = 'captured'
)

select
    cast(orders.created_at at time zone 'UTC' as date) as date,
    orders.country,
    orders.currency,
    count(*) as order_count,
    case when count(orders.amount) = count(*) then sum(orders.amount) end as revenue
from {{ ref('stg_orders') }} as orders
inner join captured_orders as payments on orders.order_id = payments.order_id
where orders.status = 'placed'
group by 1, 2, 3
