-- =============================================================================
-- 07_reports.sql
-- Purpose: Report views over the warehouse (the GOLD layer read by the
--          dashboard).
-- Design ref: docs/Architecture_and_Data_Model.md section 8.
-- Prerequisites: 05_warehouse.sql, 06_etl.sql.
--
--   Report 1  dw.rpt_current_stock_by_store   in-store vs reserved per store/product
--   Report 2  dw.rpt_checkout_blocked         bag items blocked at checkout (potential lost sales)
--   Report 3  dw.rpt_daily_sales              units sold per day, store, channel (in-store / online) and category
--             dw.rpt_product_sales            the same, per product (best sellers, units sold per store)
--   Report 4  dw.rpt_open_reservations        click-and-collect order lines not yet collected (incl. transfers)
--   Report 5  dw.rpt_reconciliation           warehouse vs live store system
--             etl.v_data_quality              source records rejected by the ETL (06_etl.sql)
--
-- Reports 1-4 read the warehouse only. Report 5 deliberately compares the
-- warehouse with Source 1.
-- =============================================================================

-- Report 1 ------------------------------------------------------------------
CREATE VIEW dw.rpt_current_stock_by_store AS
SELECT s.store_code,
       s.store_name,
       p.product_code,
       p.product_name,
       p.category,
       coalesce(sum(f.quantity_change), 0)                                       AS in_store_quantity,
       coalesce(sum(f.reserved_change), 0)                                       AS reserved_quantity,
       coalesce(sum(f.quantity_change), 0) + coalesce(sum(f.reserved_change), 0) AS total_on_hand,
       coalesce(sum(f.quantity_change), 0) <= 2                                  AS low_stock,
       max(f.event_ts)                                                           AS last_event_at
  FROM dw.dim_store s
 CROSS JOIN dw.dim_product p
  LEFT JOIN dw.fact_stock_event f
         ON f.store_key = s.store_key AND f.product_key = p.product_key
 WHERE s.channel = 'physical'
 GROUP BY s.store_code, s.store_name, p.product_code, p.product_name, p.category;
COMMENT ON VIEW dw.rpt_current_stock_by_store IS
'Report 1. Current stock per store and product, rebuilt from the full event history. low_stock = 2 or fewer on the shelf.';

-- Report 2 ------------------------------------------------------------------
CREATE VIEW dw.rpt_checkout_blocked AS
SELECT f.order_ref                                 AS basket,
       f.event_ts                                  AS attempted_at,
       p.product_code,
       p.product_name,
       f.units                                     AS quantity_in_bag,
       s.store_name                                AS pickup_store,
       real_total.actual_in_store                  AS actual_combined_at_checkout,
       CASE
           WHEN real_total.actual_in_store < f.units
               THEN 'sold out after it went in the bag'
           ELSE 'enough stock in total but no single store had enough'
       END                                         AS reason
  FROM dw.fact_stock_event f
  JOIN dw.dim_product p ON p.product_key = f.product_key
  JOIN dw.dim_store s   ON s.store_key = f.store_key
  -- Real combined in-store stock at checkout, rebuilt from the event history.
  CROSS JOIN LATERAL (
      SELECT coalesce(sum(e.quantity_change), 0) AS actual_in_store
        FROM dw.fact_stock_event e
       WHERE e.product_key = f.product_key AND e.event_id < f.event_id
  ) real_total
 WHERE f.event_type = 'checkout_blocked';
COMMENT ON VIEW dw.rpt_checkout_blocked IS
'Report 2. Items a customer had in the bag that checkout blocked before payment: the pickup store, the combined stock at that moment and why (sold out after it went in the bag, or no single store had the whole quantity). Potential lost sales: the customer was not charged and may still have bought later.';

-- Report 3 ------------------------------------------------------------------
CREATE VIEW dw.rpt_daily_sales AS
-- In-store: till sale lines, at the store that sold them.
-- Online:   paid order items (reservation) minus cancelled ones, at the
--           store where the customer collects (pickup store).
WITH sales AS (
    SELECT f.date_key, f.store_key, f.product_key, 'in-store'::text AS channel, f.units
      FROM dw.fact_stock_event f
     WHERE f.event_type = 'store_sale'
    UNION ALL
    SELECT f.date_key, f.pickup_store_key, f.product_key, 'online',
           CASE f.event_type WHEN 'reservation' THEN f.units ELSE -f.units END
      FROM dw.fact_stock_event f
     WHERE f.event_type IN ('reservation', 'cancellation')
)
SELECT d.full_date,
       d.day_name,
       d.is_weekend,
       s.store_name,
       x.channel,
       p.category,
       sum(x.units)                     AS units_sold,
       sum(x.units * p.unit_price)      AS sales_value_at_current_price
  FROM sales x
  JOIN dw.dim_date d    ON d.date_key = x.date_key
  JOIN dw.dim_store s   ON s.store_key = x.store_key
  JOIN dw.dim_product p ON p.product_key = x.product_key
 GROUP BY d.full_date, d.day_name, d.is_weekend, s.store_name, x.channel, p.category;
COMMENT ON VIEW dw.rpt_daily_sales IS
'Report 3. Units sold per day, store, channel and category (star-schema roll-up through dim_date). In-store = till sales; online = paid click-and-collect items less cancellations, credited to the pickup store. Value uses the current shelf price (dim_product is SCD type 1).';

-- The same sales rule per product, for best sellers (owner) and units sold
-- per store next to its stock (store managers).
CREATE VIEW dw.rpt_product_sales AS
WITH sales AS (
    SELECT f.date_key, f.store_key, f.product_key, 'in-store'::text AS channel, f.units
      FROM dw.fact_stock_event f
     WHERE f.event_type = 'store_sale'
    UNION ALL
    SELECT f.date_key, f.pickup_store_key, f.product_key, 'online',
           CASE f.event_type WHEN 'reservation' THEN f.units ELSE -f.units END
      FROM dw.fact_stock_event f
     WHERE f.event_type IN ('reservation', 'cancellation')
)
SELECT d.full_date,
       s.store_code,
       s.store_name,
       p.product_code,
       p.product_name,
       p.category,
       x.channel,
       sum(x.units)                     AS units_sold,
       sum(x.units * p.unit_price)      AS sales_value_at_current_price
  FROM sales x
  JOIN dw.dim_date d    ON d.date_key = x.date_key
  JOIN dw.dim_store s   ON s.store_key = x.store_key
  JOIN dw.dim_product p ON p.product_key = x.product_key
 GROUP BY d.full_date, s.store_code, s.store_name, p.product_code, p.product_name, p.category, x.channel;
COMMENT ON VIEW dw.rpt_product_sales IS
'Report 3 (per product). Units sold per day, store, product and channel, with the same rule as dw.rpt_daily_sales: in-store = till sales; online = paid click-and-collect items less cancellations, at the pickup store. Value at the current shelf price.';

-- Report 4 ------------------------------------------------------------------
CREATE VIEW dw.rpt_open_reservations AS
WITH line AS (
    -- One row per order line (order + product), from its reservation events.
    SELECT f.order_ref,
           f.product_key,
           max(f.pickup_store_key)                                                 AS pickup_store_key,
           (array_agg(f.store_key ORDER BY f.event_id)
                FILTER (WHERE f.event_type = 'reservation'))[1]                    AS source_store_key,
           max(f.units)                                                            AS units,
           min(f.event_ts) FILTER (WHERE f.event_type = 'reservation')             AS reserved_at,
           max(f.event_ts) FILTER (WHERE f.event_type = 'transfer_in')             AS arrived_at,
           (array_agg(f.event_type ORDER BY f.event_id DESC))[1]                   AS last_event
      FROM dw.fact_stock_event f
     WHERE f.event_type IN ('reservation', 'transfer_out', 'transfer_in', 'collection', 'cancellation')
     GROUP BY f.order_ref, f.product_key
), open_line AS (
    SELECT l.*,
           CASE
               WHEN l.last_event = 'transfer_out' THEN 'in transit'
               WHEN l.last_event = 'transfer_in'  THEN 'ready for collection'
               WHEN l.source_store_key = l.pickup_store_key THEN 'ready for collection'
               ELSE 'waiting to be sent'
           END AS line_status
      FROM line l
     WHERE l.last_event NOT IN ('collection', 'cancellation')
), open_order AS (
    -- The whole order is ready when every open line is; it became ready when
    -- its last line did (held at the pickup store, or arrived by transfer).
    SELECT o.*,
           bool_and(o.line_status = 'ready for collection')
               OVER (PARTITION BY o.order_ref)                                     AS order_ready,
           max(CASE WHEN o.source_store_key = o.pickup_store_key THEN o.reserved_at
                    ELSE o.arrived_at END)
               OVER (PARTITION BY o.order_ref)                                     AS last_ready_at
      FROM open_line o
)
SELECT o.order_ref                                       AS order_no,
       pk.store_name                                     AS pickup_store,
       p.product_code,
       p.product_name,
       o.units,
       src.store_name                                    AS taken_from,
       o.source_store_key <> o.pickup_store_key          AS is_transfer,
       o.line_status,
       o.order_ready,
       CASE WHEN o.order_ready THEN o.last_ready_at END  AS order_ready_at,
       o.reserved_at,
       date_trunc('minute', now() - o.reserved_at)       AS waiting_for,
       -- The customer's 3 days start when the whole order is ready to collect,
       -- so a late transfer never makes an order overdue.
       o.order_ready AND now() - o.last_ready_at > interval '3 days' AS overdue
  FROM open_order o
  JOIN dw.dim_store pk  ON pk.store_key = o.pickup_store_key
  JOIN dw.dim_store src ON src.store_key = o.source_store_key
  JOIN dw.dim_product p ON p.product_key = o.product_key;
COMMENT ON VIEW dw.rpt_open_reservations IS
'Report 4. Click-and-collect order lines not yet collected or cancelled: pickup store, store the stock was taken from, transfer status (waiting to be sent / in transit / ready for collection), whether the whole order is ready and since when, and overdue = the whole order has been ready for more than 3 days without being collected (the same rule as store_ops.cancel_overdue_orders).';

-- Report 5 ------------------------------------------------------------------
CREATE VIEW dw.rpt_reconciliation AS
WITH warehouse AS (
    SELECT product_key, store_key,
           sum(quantity_change) AS in_store, sum(reserved_change) AS reserved
      FROM dw.fact_stock_event
     GROUP BY product_key, store_key
)
SELECT ss.store_no,
       ss.item_no,
       sx.store_code,
       il.item_no                 AS product_code,
       ss.in_store_quantity       AS source_in_store,
       w.in_store                 AS warehouse_in_store,
       ss.reserved_quantity       AS source_reserved,
       w.reserved                 AS warehouse_reserved,
       CASE
           WHEN il.item_no IS NULL   THEN 'not in warehouse - unknown item'
           WHEN sx.store_code IS NULL THEN 'not in warehouse - unmapped store code'
           WHEN coalesce(w.in_store, 0) <> ss.in_store_quantity
             OR coalesce(w.reserved, 0) <> ss.reserved_quantity  THEN 'quantity differs'
           ELSE 'match'
       END                        AS status
  FROM store_ops.store_stock ss
  LEFT JOIN etl.store_xref   sx ON sx.source_system = 'STORE' AND sx.source_code = ss.store_no
  LEFT JOIN etl.item_list    il ON il.item_no = ss.item_no
  LEFT JOIN dw.dim_store     ds ON ds.store_code = sx.store_code
  LEFT JOIN dw.dim_product   dp ON dp.product_code = il.item_no
  LEFT JOIN warehouse         w ON w.store_key = ds.store_key AND w.product_key = dp.product_key;
COMMENT ON VIEW dw.rpt_reconciliation IS
'Report 5. Live store stock (Source 1) against the warehouse total, per store and product. Anything other than match means the warehouse is missing or disagrees with source data.';
