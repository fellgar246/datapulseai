select
    customers.customer_id,
    orders.currency,
    count(*) as order_count,
    case when count(orders.amount) = count(*) then sum(orders.amount) end as lifetime_value
from {{ ref('stg_customers') }} as customers
inner join {{ ref('stg_orders') }} as orders on customers.customer_id = orders.customer_id
where orders.status = 'placed'
group by customers.customer_id, orders.currency
