"""Read-only queries behind the dashboard's GET endpoints.

Every function takes an open connection and the request's query parameters
and returns a ``Result``. The report views in db/07_reports.sql are used as
they are; the supplemental queries here only join existing tables (stable
identifiers, event history and lineage) and never recompute a report rule.

Query parameters are always bound (%s). Table names for the trace are taken
from a fixed whitelist, never from the client.
"""

from __future__ import annotations

from dataclasses import dataclass, field


class BadRequest(ValueError):
    """Invalid query parameter (HTTP 400)."""


class NotFound(LookupError):
    """Referenced record does not exist (HTTP 404)."""


@dataclass
class Result:
    data: object
    scope: str | None = None
    provenance: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


DEFAULT_LIMIT = 50
MAX_LIMIT = 200

STORE_CODE = r"^S0[1-9]$"
PRODUCT_CODE = r"^P[0-9]{3}$"


# --- helpers ------------------------------------------------------------------
def rows(conn, sql: str, params=None) -> list[dict]:
    with conn.cursor() as cur:
        cur.execute(sql, params)
        names = [d.name for d in cur.description]
        return [dict(zip(names, r)) for r in cur.fetchall()]


def row(conn, sql: str, params=None) -> dict | None:
    found = rows(conn, sql, params)
    return found[0] if found else None


def value(conn, sql: str, params=None):
    with conn.cursor() as cur:
        cur.execute(sql, params)
        r = cur.fetchone()
        return r[0] if r else None


def _one(params: dict, name: str) -> str | None:
    v = params.get(name)
    if isinstance(v, list):
        v = v[0] if v else None
    v = (v or "").strip()
    return v or None


def text_param(params: dict, name: str, pattern: str | None = None) -> str | None:
    import re
    v = _one(params, name)
    if v is not None and pattern and not re.fullmatch(pattern, v):
        raise BadRequest(f"Invalid value for '{name}'")
    return v


def int_param(params: dict, name: str, default: int | None = None,
              minimum: int = 0, maximum: int | None = None) -> int | None:
    v = _one(params, name)
    if v is None:
        return default
    if not v.isdigit():
        raise BadRequest(f"'{name}' must be a whole number")
    n = int(v)
    if n < minimum or (maximum is not None and n > maximum):
        raise BadRequest(f"'{name}' is out of range")
    return n


def date_param(params: dict, name: str) -> str | None:
    return text_param(params, name, r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")


def choice_param(params: dict, name: str, allowed: set[str]) -> str | None:
    v = _one(params, name)
    if v is not None and v not in allowed:
        raise BadRequest(f"Invalid value for '{name}'")
    return v


def page_params(params: dict) -> tuple[int, int]:
    limit = int_param(params, "limit", DEFAULT_LIMIT, 1, MAX_LIMIT)
    offset = int_param(params, "offset", 0, 0)
    return limit, offset


def paged(items: list[dict], total: int, limit: int, offset: int) -> dict:
    return {"rows": items, "total": total, "limit": limit, "offset": offset}


# --- shared status --------------------------------------------------------------
def quality_summary(conn) -> dict:
    """Counts behind the shared 'data may be incomplete' warning."""
    r = row(conn, """
        SELECT (SELECT count(*) FROM etl.v_data_quality)                         AS rejected_rows,
               (SELECT count(*) FROM dw.rpt_reconciliation)                      AS compared_pairs,
               (SELECT count(*) FROM dw.rpt_reconciliation WHERE status = 'match') AS matching_pairs""")
    r["mismatched_pairs"] = r["compared_pairs"] - r["matching_pairs"]
    r["incomplete"] = bool(r["rejected_rows"] or r["mismatched_pairs"])
    return r


def status(conn, params) -> Result:
    return Result({"quality": quality_summary(conn)},
                  provenance=["etl.v_data_quality", "dw.rpt_reconciliation"])


def health(conn, params) -> Result:
    r = row(conn, "SELECT current_database() AS database, now() AS server_time, version() AS version")
    r["database_available"] = True
    return Result(r)


# --- Overview: what the owner needs to act on -----------------------------------------
def overview(conn, params) -> Result:
    """Headline numbers and attention lists, all from the existing report views."""
    sales = {r["channel"]: r for r in rows(conn, """
        SELECT channel, sum(units_sold)::integer AS units, sum(sales_value_at_current_price) AS value
          FROM dw.rpt_daily_sales WHERE full_date > current_date - 7
         GROUP BY channel""")}
    # Best sellers: Report 3 per product (in-store = till sales; online = paid
    # order items less cancellations).
    best = rows(conn, """
        SELECT s.product_code, s.product_name,
               coalesce(sum(s.units_sold) FILTER (WHERE s.channel = 'in-store'), 0)::integer AS in_store,
               coalesce(sum(s.units_sold) FILTER (WHERE s.channel = 'online'), 0)::integer AS online,
               sum(s.units_sold)::integer AS units,
               sum(s.sales_value_at_current_price) AS value,
               -- A best seller with an empty shelf is the owner's concern; the shelves are not.
               (SELECT count(*) FROM dw.rpt_current_stock_by_store c
                 WHERE c.product_code = s.product_code AND c.in_store_quantity = 0)::integer AS out_of_stock_stores
          FROM dw.rpt_product_sales s
         WHERE s.full_date > current_date - 7
         GROUP BY s.product_code, s.product_name
        HAVING sum(s.units_sold) > 0
         ORDER BY units DESC, value DESC, s.product_code LIMIT 8""")
    # Same 7 Sydney calendar days as sales (the connection runs in Sydney time),
    # so the share of online demand compares like with like.
    lost = row(conn, """
        SELECT count(*) AS items, coalesce(sum(b.quantity_in_bag), 0)::integer AS units,
               coalesce(sum(b.quantity_in_bag * p.unit_price), 0) AS value
          FROM dw.rpt_checkout_blocked b JOIN dw.dim_product p USING (product_code)
         WHERE b.attempted_at::date > current_date - 7""")
    online_units = sales.get("online", {}).get("units") or 0
    demand = online_units + lost["units"]
    lost["share_of_online_demand"] = round(lost["units"] / demand, 4) if demand else None
    # Which store has a problem: lost sales, empty shelves, overdue orders.
    stores = rows(conn, """
        SELECT s.store_code, s.store_name,
               (SELECT count(*) FROM dw.rpt_checkout_blocked b
                 WHERE b.pickup_store = s.store_name AND b.attempted_at::date > current_date - 7) AS blocked,
               (SELECT count(*) FROM dw.rpt_current_stock_by_store c
                 WHERE c.store_code = s.store_code AND c.in_store_quantity = 0)                  AS out_of_stock,
               (SELECT count(DISTINCT r.order_no) FROM dw.rpt_open_reservations r
                 WHERE r.pickup_store = s.store_name AND r.overdue)                               AS overdue_orders
          FROM dw.dim_store s
         WHERE s.channel = 'physical'
         ORDER BY s.store_code""")
    out_of_stock = row(conn, """
        SELECT count(*) AS shelves, count(DISTINCT store_code) AS stores
          FROM dw.rpt_current_stock_by_store WHERE in_store_quantity = 0""")
    return Result({"out_of_stock": out_of_stock,
                   "sales_7_days": {ch: {"units": sales.get(ch, {}).get("units") or 0,
                                         "value": sales.get(ch, {}).get("value") or 0}
                                    for ch in ("in-store", "online")},
                   "best_sellers": best, "store_count": len(stores), "lost_sales": lost,
                   "stores": [s for s in stores if s["blocked"] or s["out_of_stock"] or s["overdue_orders"]],
                   "quality": quality_summary(conn)},
                  scope="All five stores; sales and potential lost sales over the last 7 days",
                  provenance=["dw.rpt_daily_sales",
                              "dw.rpt_product_sales", "dw.rpt_checkout_blocked", "dw.rpt_current_stock_by_store",
                              "dw.rpt_open_reservations"])


# --- Store stock (Report 1) --------------------------------------------------
def stock(conn, params) -> Result:
    # Units sold in the last 7 days: Report 3 per product (in-store = till sales at
    # that store; online = paid order items less cancellations, at the pickup store).
    data = rows(conn, """
        WITH sold AS (
            SELECT store_code, product_code, sum(units_sold) AS units
              FROM dw.rpt_product_sales
             WHERE full_date > current_date - 7
             GROUP BY store_code, product_code)
        SELECT c.store_code, c.store_name, c.product_code, c.product_name, c.category,
               c.in_store_quantity AS available, c.reserved_quantity AS reserved,
               c.total_on_hand AS on_hand, c.low_stock, c.last_event_at,
               coalesce(sold.units, 0)::integer AS sold_7_days
          FROM dw.rpt_current_stock_by_store c
          LEFT JOIN sold USING (store_code, product_code)
         ORDER BY c.store_code, c.product_code""")
    return Result({"rows": data}, scope="Current balance per physical store and product; units sold over the last 7 days",
                  provenance=["dw.rpt_current_stock_by_store", "dw.rpt_product_sales"])


EVENT_LABELS = {
    "store_sale": "In-store sale", "supplier_delivery": "Supplier delivery", "reservation": "Held for online order",
    "transfer_out": "Sent to pickup store", "transfer_in": "Arrived at pickup store",
    "collection": "Collected by customer", "cancellation": "Order cancelled",
    "checkout_blocked": "Checkout blocked",
}


def stock_events(conn, params) -> Result:
    store = text_param(params, "store", STORE_CODE)
    product = text_param(params, "product", PRODUCT_CODE)
    date_from, date_to = date_param(params, "from"), date_param(params, "to")
    event_type = choice_param(params, "type", set(EVENT_LABELS))
    limit, offset = page_params(params)
    where = """
         WHERE (%(store)s::text IS NULL OR s.store_code = %(store)s)
           AND (%(product)s::text IS NULL OR p.product_code = %(product)s)
           AND (%(from)s::date IS NULL OR d.full_date >= %(from)s::date)
           AND (%(to)s::date IS NULL OR d.full_date <= %(to)s::date)
           AND (%(type)s::text IS NULL OR f.event_type = %(type)s)"""
    args = {"store": store, "product": product, "from": date_from, "to": date_to,
            "type": event_type, "limit": limit, "offset": offset}
    joins = """
          FROM dw.fact_stock_event f
          JOIN dw.dim_store s   ON s.store_key = f.store_key
          JOIN dw.dim_product p ON p.product_key = f.product_key
          JOIN dw.dim_date d    ON d.date_key = f.date_key
          LEFT JOIN dw.dim_store pk ON pk.store_key = f.pickup_store_key"""
    total = value(conn, "SELECT count(*)" + joins + where, args)
    # For a readable description: the supplier's name (read from the supplier
    # system, which the warehouse has no dimension for), the source document
    # number from source_ref, and the store a transfer came from.
    data = rows(conn, """
        SELECT f.event_id::text AS event_id, f.event_ts, d.full_date AS business_date, f.event_type,
               s.store_code, s.store_name, p.product_code, p.product_name,
               f.quantity_change AS available_change, f.reserved_change, f.units,
               f.order_ref, pk.store_code AS pickup_store_code, pk.store_name AS pickup_store_name,
               sup.supplier_name,
               coalesce(substring(f.source_ref FROM 'order (PO-[0-9]+)'),
                        'Receipt ' || substring(f.source_ref FROM 'receipt ([0-9]+)')) AS document,
               src.store_name AS from_store_name,
               f.source_system, f.source_ref, f.etl_run_id, f.loaded_at""" + joins + """
          LEFT JOIN supply.supplier sup ON sup.supplier_id = substring(f.source_ref FROM 'supplier (SUP-[0-9]+)')
          LEFT JOIN LATERAL (
                SELECT ts.store_name FROM dw.fact_stock_event t JOIN dw.dim_store ts ON ts.store_key = t.store_key
                 WHERE f.event_type = 'transfer_in' AND t.event_type = 'transfer_out'
                   AND t.order_ref = f.order_ref AND t.product_key = f.product_key
                 ORDER BY t.event_ts DESC LIMIT 1) src ON true""" + where + """
         ORDER BY f.event_ts DESC, f.event_id DESC
         LIMIT %(limit)s OFFSET %(offset)s""", args)
    for r in data:
        r["event_label"] = EVENT_LABELS.get(r["event_type"], r["event_type"])
    return Result(paged(data, total, limit, offset),
                  scope="Warehouse stock events" + (" (date filter applies to event history only)"
                                                    if date_from or date_to else ""),
                  provenance=["dw.fact_stock_event", "dw.dim_store", "dw.dim_product", "dw.dim_date",
                              "supply.supplier (supplier names, read from the supplier system)"])


# --- Potential lost sales (Report 2) ------------------------------------------------------
REASON_LABELS = {
    "sold_out": "Sold out after it went in the bag",
    "split": "No single store could supply the quantity",
}


def checkout_blocked(conn, params) -> Result:
    # The view has no unique key; join it back to its fact row (one blocked
    # event per attempt and product) and to the staging row for the attempt.
    data = rows(conn, """
        SELECT f.event_id::text AS event_id, f.source_ref, sc.attempt_no::text AS attempt_no,
               sc.stg_id::text AS stg_id, b.basket, sc.basket_id::text AS basket_id,
               b.attempted_at, b.product_code, b.product_name, b.quantity_in_bag AS requested,
               b.quantity_in_bag * p.unit_price AS value,
               b.actual_combined_at_checkout AS combined_available_then,
               ps.store_code AS pickup_store_code, b.pickup_store, b.reason AS report_reason,
               CASE WHEN starts_with(b.reason, 'sold out') THEN 'sold_out' ELSE 'split' END AS reason_code
          FROM dw.rpt_checkout_blocked b
          JOIN dw.dim_product p ON p.product_code = b.product_code
          JOIN dw.fact_stock_event f
            ON f.event_type = 'checkout_blocked' AND f.order_ref = b.basket
           AND f.event_ts = b.attempted_at AND f.product_key = p.product_key
          JOIN dw.dim_store ps ON ps.store_key = f.store_key
          LEFT JOIN etl.stg_checkout_item sc ON sc.event_id = f.event_id
         ORDER BY b.attempted_at DESC, f.event_id DESC""")
    for r in data:
        r["reason"] = REASON_LABELS[r["reason_code"]]
    return Result({"rows": data}, scope="All recorded blocked items (prototype history)",
                  provenance=["dw.rpt_checkout_blocked", "dw.fact_stock_event", "etl.stg_checkout_item"])


def checkout_attempt(conn, params, attempt_no: str) -> Result:
    if not attempt_no.isdigit():
        raise BadRequest("Attempt number must be a whole number")
    attempt = row(conn, """
        SELECT a.attempt_no::text AS attempt_no, a.basket_id::text AS basket_id, a.pickup_cp_code,
               cp.cp_name AS pickup_cp_name, x.store_code AS pickup_store_code,
               a.attempted_at, a.outcome, a.order_no::text AS order_no, b.status AS basket_status
          FROM online.checkout_attempt a
          JOIN online.basket b ON b.basket_id = a.basket_id
          JOIN online.collection_point cp ON cp.cp_code = a.pickup_cp_code
          LEFT JOIN etl.store_xref x ON x.source_system = 'ONLINE' AND x.source_code = a.pickup_cp_code
         WHERE a.attempt_no = %s""", (int(attempt_no),))
    if attempt is None:
        raise NotFound(f"Checkout attempt {attempt_no} does not exist")
    items = rows(conn, """
        SELECT i.item_no, p.title, i.item_no AS product_code, i.quantity, i.website_qty_shown, i.result,
               i.source_cp_code, cp.cp_name AS source_cp_name,
               s.stg_id::text AS stg_id, s.load_status, s.note, s.event_id::text AS event_id
          FROM online.checkout_attempt_item i
          JOIN online.product p ON p.item_no = i.item_no
          LEFT JOIN online.collection_point cp ON cp.cp_code = i.source_cp_code
          LEFT JOIN etl.stg_checkout_item s ON s.attempt_no = i.attempt_no AND s.item_no = i.item_no
         WHERE i.attempt_no = %s
         ORDER BY i.item_no""", (int(attempt_no),))
    # Values the report reconstructs for this attempt's blocked items.
    reconstructed = {r["event_id"]: r for r in checkout_blocked(conn, {}).data["rows"]
                     if r["attempt_no"] == attempt_no}
    for it in items:
        rec = reconstructed.get(it["event_id"])
        it["report_combined_available"] = rec["combined_available_then"] if rec else None
    other_attempts = rows(conn, """
        SELECT attempt_no::text AS attempt_no, attempted_at, outcome, order_no::text AS order_no
          FROM online.checkout_attempt WHERE basket_id = %s ORDER BY attempt_no""",
                          (int(attempt["basket_id"]),))
    return Result({"attempt": attempt, "items": items, "basket_attempts": other_attempts},
                  scope="Source checkout record (online store)",
                  provenance=["online.checkout_attempt", "online.checkout_attempt_item",
                              "etl.stg_checkout_item", "dw.rpt_checkout_blocked"])


def reservations(conn, params) -> Result:
    data = rows(conn, """
        SELECT r.order_no, r.pickup_store, pk.store_code AS pickup_store_code,
               r.product_code, r.product_name, r.units, r.taken_from, src.store_code AS source_store_code,
               r.is_transfer, r.line_status, r.order_ready, r.order_ready_at, r.reserved_at, r.waiting_for, r.overdue
          FROM dw.rpt_open_reservations r
          JOIN dw.dim_store pk  ON pk.store_name = r.pickup_store
          JOIN dw.dim_store src ON src.store_name = r.taken_from
         ORDER BY r.reserved_at, r.order_no::bigint, r.product_code""")
    stores = rows(conn, """
        SELECT store_code, store_name FROM dw.dim_store WHERE channel = 'physical' ORDER BY store_code""")
    return Result({"rows": data, "stores": stores}, scope="Click-and-collect order lines not yet collected or cancelled",
                  provenance=["dw.rpt_open_reservations", "dw.dim_store"])
