select
    products.product_id,
    orders.currency,
    count(*) as order_count,
    sum(orders.quantity) as units_sold,
    case when count(orders.amount) = count(*) then sum(orders.amount) end as revenue
from {{ ref('stg_products') }} as products
inner join {{ ref('stg_orders') }} as orders on products.product_id = orders.product_id
where orders.status = 'placed'
group by products.product_id, orders.currency
