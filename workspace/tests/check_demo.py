"""Self-check of the PetHaven business rules, ETL and reports.

Builds a separate database (pethaven_check, never the demo database), runs a
scripted sequence of business events against the three sources, and checks
each rule. Check names start with the rule id from docs/traceability.md.
Prints PASS/FAIL per check and exits 1 if any check fails.

Usage (from the repository root)
    docker compose exec python python /workspace/tests/check_demo.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import psycopg2  # noqa: E402

import pethaven_db as db  # noqa: E402

results: list[bool] = []
conn = None


def check(name: str, expected, actual) -> None:
    ok = expected == actual
    results.append(ok)
    print(f"{'PASS' if ok else 'FAIL'}  {name}: expected {expected!r}, actual {actual!r}")


def one(sql: str, params=None):
    _, rows = db.query(conn, sql, params)
    return rows[0][0] if rows else None


def run(sql: str, params=None):
    value = one(sql, params)
    conn.commit()
    return value


# --- store-code translation (warehouse store code -> each source's own code) --
# Items need no translation: every system uses the same item number (P001).
def code(system: str, store_code: str) -> str:
    return one("SELECT source_code FROM etl.store_xref WHERE source_system=%s AND store_code=%s", (system, store_code))


def sno(s): return code("STORE", s)
def loc(s): return code("SUPPLY", s)


# --- state helpers -----------------------------------------------------------
def in_store(store: str, item: str) -> int:
    return one("SELECT in_store_quantity FROM store_ops.store_stock WHERE store_no=%s AND item_no=%s", (sno(store), item))


def reserved(store: str, item: str) -> int:
    return one("SELECT reserved_quantity FROM store_ops.store_stock WHERE store_no=%s AND item_no=%s", (sno(store), item))


def online(item: str) -> int:
    return one("SELECT available_quantity FROM online.website_stock WHERE item_no=%s", (item,))


def actual_total(item: str) -> int:
    return one("SELECT sum(in_store_quantity)::int FROM store_ops.store_stock WHERE item_no=%s", (item,))


def new_refs(after_event_id: int) -> list[str]:
    _, rows = db.query(conn, "SELECT source_ref FROM dw.fact_stock_event WHERE event_id > %s ORDER BY event_id",
                       (after_event_id,))
    return [r[0] for r in rows]


def max_event() -> int:
    return one("SELECT coalesce(max(event_id), 0) FROM dw.fact_stock_event")


def events() -> int:
    return one("SELECT count(*)::int FROM dw.fact_stock_event")


def last_event() -> tuple:
    _, rows = db.query(conn, """
        SELECT f.event_type, s.store_code, f.quantity_change, f.reserved_change
          FROM dw.fact_stock_event f JOIN dw.dim_store s USING (store_key)
         ORDER BY f.event_id DESC LIMIT 1""")
    return tuple(rows[0])


def not_matching() -> int:
    return one("SELECT count(*)::int FROM dw.rpt_reconciliation WHERE status <> 'match'")


def sale(store: str, items: dict[str, int]) -> None:
    run("SELECT store_ops.record_sale(%s, %s, %s)", (sno(store), list(items), list(items.values())))


def sell_all(store: str, product: str) -> None:
    qty = in_store(store, product)
    if qty:
        sale(store, {product: qty})


def cp(store: str) -> str:
    return code("ONLINE", store)


def store_of_cp(cp_code: str) -> str:
    return one("SELECT store_code FROM etl.store_xref WHERE source_system='ONLINE' AND source_code=%s", (cp_code,))


def checkout(basket_id: int, pickup: str | None = None) -> tuple[int | None, str, dict]:
    """Check out a bag (optionally at a chosen pickup store);
    return (order_no or None if blocked, pickup store, {product: (result, source store)})."""
    order_no = run("SELECT online.checkout(%s, %s)", (basket_id, cp(pickup) if pickup else None))
    pickup = db.query(conn, """
        SELECT x.store_code FROM online.checkout_attempt a
          JOIN etl.store_xref x ON x.source_system='ONLINE' AND x.source_code=a.pickup_cp_code
         WHERE a.attempt_no=(SELECT max(attempt_no) FROM online.checkout_attempt WHERE basket_id=%s)""",
                      (basket_id,))[1][0][0]
    _, rows = db.query(conn, """
        SELECT i.item_no, i.result, sx.store_code
          FROM online.checkout_attempt_item i
          LEFT JOIN etl.store_xref sx ON sx.source_system='ONLINE' AND sx.source_code=i.source_cp_code
         WHERE i.attempt_no=(SELECT max(attempt_no) FROM online.checkout_attempt WHERE basket_id=%s)""",
                       (basket_id,))
    return order_no, pickup, {p: (r, src) for p, r, src in rows}


def bag(postcode: str, items: dict[str, int]) -> int:
    basket_id = run("SELECT online.create_basket(%s)", (postcode,))
    for product, qty in items.items():
        run("SELECT online.add_to_basket(%s, %s, %s), 1", (basket_id, product, qty))
    return basket_id


def order(postcode: str, items: dict[str, int], pickup: str | None = None) -> tuple[int, int | None, str, dict]:
    """New bag + checkout; return (basket_id, order_no or None, pickup store, item results)."""
    basket_id = bag(postcode, items)
    return (basket_id, *checkout(basket_id, pickup))


def options(basket_id: int) -> list[tuple]:
    """Pickup options in rank order: [(store, items_here, items_transferred), ...]."""
    _, rows = db.query(conn, "SELECT cp_code, items_here, items_transferred FROM online.pickup_options(%s) "
                             "ORDER BY option_rank", (basket_id,))
    return [(store_of_cp(c), h, tr) for c, h, tr in rows]


def store_step(function: str, order_no: int, *extra):
    return run(f"SELECT store_ops.{function}({', '.join(['%s'] * (1 + len(extra)))})", (str(order_no), *extra))


def main() -> int:
    global conn
    print(f"Building {db.CHECK_DATABASE} ...")
    db.build_database(db.CHECK_DATABASE, verbose=False)
    conn = db.connect(db.CHECK_DATABASE)

    print("\n-- Sources and seed")
    check("R1 three sources + etl + dw schemas", 5,
          one("SELECT count(*)::int FROM pg_namespace WHERE nspname IN ('store_ops','supply','online','etl','dw')"))
    check("R1 5 stores", 5, one("SELECT count(*)::int FROM store_ops.store"))
    check("R1 every mapped product stocked at every store", 90, one("SELECT count(*)::int FROM store_ops.store_stock"))
    check("R2 all three systems use the same item number (P001)", 3,
          one("""SELECT (SELECT count(*) FROM store_ops.product WHERE item_no='P001')
                      + (SELECT count(*) FROM supply.item WHERE item_no='P001')
                      + (SELECT count(*) FROM online.product WHERE item_no='P001')"""))
    check("R2 the warehouse product_code is the item number", "P001",
          one("SELECT product_code FROM dw.dim_product WHERE product_code='P001'"))
    check("R2 each source uses its own store code for S01", 3,
          one("SELECT count(DISTINCT source_code)::int FROM etl.store_xref WHERE store_code='S01'"))
    check("R2 barcode check digit enforced", "refused", _refused(
        "INSERT INTO store_ops.product VALUES ('P099','9300601001010','Bad barcode','Toys',1)"))
    check("R12 dim_store = 5 physical stores", 5, one("SELECT count(*)::int FROM dw.dim_store"))
    check("R12 dim_product excludes P019 (not on the product list)", 18, one("SELECT count(*)::int FROM dw.dim_product"))
    check("R11 seed: items available at checkout are skipped with a reason", 9,
          one("SELECT count(*)::int FROM etl.stg_checkout_item WHERE load_status='skipped' AND note IS NOT NULL"))
    check("R13 seed: every fact traces to one loaded staging row", events(),
          one("SELECT count(*)::int FROM etl.v_staging WHERE load_status='loaded'"))
    check("R16 seed: 2 aquarium kits split across stores, blocked at checkout, Bondi",
          ("PetHaven Bondi", 2, 2, "enough stock in total but no single store had enough"),
          tuple(db.query(conn, "SELECT pickup_store, quantity_in_bag, actual_combined_at_checkout, reason "
                               "FROM dw.rpt_checkout_blocked")[1][0]))
    check("R16 seed: blocked bag created no order and held nothing", (0, "open"),
          (one("SELECT count(*)::int FROM online.web_order WHERE basket_id=5"),
           one("SELECT status FROM online.basket WHERE basket_id=5")))
    check("R8 seed dog-bed order: Penrith lacks 2 beds, so collected at and taken from Parramatta", ("S01", "S01"),
          tuple(db.query(conn, """
              SELECT pk.store_code, src.store_code FROM store_ops.reservation r
                JOIN etl.store_xref pk ON pk.source_system='STORE' AND pk.source_code=r.pickup_store_no
                JOIN etl.store_xref src ON src.source_system='STORE' AND src.source_code=r.store_no
               WHERE r.web_order_ref='3'""")[1][0]))
    check("R20 seed: 4 open orders, 1 overdue", (4, 1),
          (one("SELECT count(DISTINCT order_no)::int FROM dw.rpt_open_reservations"),
           one("SELECT count(DISTINCT order_no)::int FROM dw.rpt_open_reservations WHERE overdue")))
    check("R21 seed: 3-item order 5 has 2 lines in transit and is not ready", (2, False),
          (one("SELECT count(*)::int FROM dw.rpt_open_reservations WHERE order_no='5' AND line_status='in transit'"),
           one("SELECT bool_and(order_ready) FROM dw.rpt_open_reservations WHERE order_no='5'")))
    check("R6 website shows the live shelf total (P001)", actual_total("P001"), online("P001"))
    check("R19 warehouse reconciles with store system", 0, not_matching())
    check("R14 no rejected source rows", 0, one("SELECT count(*)::int FROM etl.v_data_quality"))

    print("\n-- In-store sale: one receipt, several items")
    before = {p: in_store("S01", p) for p in ("P003", "P005", "P009")}
    before_online = online("P003")
    n, last = events(), max_event()
    sale("S01", {"P003": 2, "P005": 1, "P009": 1})
    receipt = one("SELECT max(sale_no) FROM store_ops.sale")
    check("R3 shelf stock drops immediately", [before["P003"] - 2, before["P005"] - 1, before["P009"] - 1],
          [in_store("S01", p) for p in ("P003", "P005", "P009")])
    check("R3 one receipt, three lines", 3,
          one("SELECT count(*)::int FROM store_ops.sale_line WHERE sale_no=(SELECT max(sale_no) FROM store_ops.sale)"))
    check("R10 three store_sale facts loaded at once", 3, events() - n)
    check("R27 each sale fact traces to its receipt number",
          [f"STORE:receipt {receipt} line {i}" for i in (1, 2, 3)], new_refs(last))
    check("R3 website number drops at once", before_online - 2, online("P003"))

    print("\n-- Receipt with one item short is refused entirely")
    n, p3 = events(), in_store("S01", "P003")
    check("R3 receipt refused", "refused", _refused(
        "SELECT store_ops.record_sale(%s, %s, %s)", (sno("S01"), ["P003", "P013"], [1, 99])))
    check("R3 nothing deducted, no facts", (p3, n), (in_store("S01", "P003"), events()))

    print("\n-- Supplier delivery in cartons, UTC time")
    before_s02, before_online = in_store("S02", "P001"), online("P001")
    upc = one("SELECT units_per_carton FROM supply.item WHERE item_no='P001'")
    last = max_event()
    run("""SELECT supply.record_supplier_delivery(%s, 'SUP-01', 'PO-CHECK-1', '{P001}', '{2}',
                                         ((current_date - 1) + time '15:30')::timestamp)""", (loc("S02"),))
    check("R27 the supplier delivery traces to supplier ID + supplier order number",
          ["SUPPLY:supplier SUP-01 order PO-CHECK-1 line 1"], new_refs(last))
    check("R27 a supplier order number is unique per supplier", "refused",
          _refused("SELECT supply.record_supplier_delivery(%s, 'SUP-01', 'PO-CHECK-1', '{P001}', '{1}')", (loc("S02"),)))
    check("R9 cartons converted to units on the shelf", before_s02 + 2 * upc, in_store("S02", "P001"))
    check("R9 fact units = cartons x units per carton", 2 * upc,
          one("SELECT units FROM dw.fact_stock_event WHERE event_type='supplier_delivery' ORDER BY event_id DESC LIMIT 1"))
    check("R9 15:30 UTC yesterday is today in Sydney (date_key)", one("SELECT to_char(current_date,'YYYYMMDD')::int"),
          one("SELECT date_key FROM dw.fact_stock_event WHERE event_type='supplier_delivery' ORDER BY event_id DESC LIMIT 1"))
    check("R4 website number rises at once", before_online + 2 * upc, online("P001"))

    print("\n-- Online order held at the closest store")
    shown, last = online("P001"), max_event()
    _, order_no, pickup, lines = order("2150", {"P001": 2})
    check("R27 the order's hold traces to the order ID", ([f"STORE:order {order_no} line 1 held"], str(order_no)),
          (new_refs(last), one("SELECT order_ref FROM dw.fact_stock_event ORDER BY event_id DESC LIMIT 1")))
    check("R8 pickup = closest store, paid and held there", (True, "S01", ("available", "S01")),
          (order_no is not None, pickup, lines["P001"]))
    check("R6 website number lowered immediately", shown - 2, online("P001"))
    check("R6 website number equals the live shelf total", actual_total("P001"), online("P001"))

    print("\n-- Website shows 10, customer buys 7 -> website shows 3")
    for store in ("S01", "S02", "S04", "S05"):
        sell_all(store, "P006")
    sale("S03", {"P006": in_store("S03", "P006") - 10})
    check("R6 website shows 10 as soon as the stores sell", 10, online("P006"))
    bag_a = bag("2067", {"P006": 7})                     # customer A: 7 in the bag, does not check out yet
    check("R6 adding to a bag does not change the website number", 10, online("P006"))
    _, order_no, _, lines = order("2067", {"P006": 7})   # customer B checks out first
    check("R6 order of 7 paid, held at Chatswood", (True, ("available", "S03")), (order_no is not None, lines["P006"]))
    check("R6 website shows 3 at once", 3, online("P006"))
    basket_id = run("SELECT online.create_basket('2067')")
    check("R7 cannot add 7 to the bag (website shows 3)", "refused",
          _refused("SELECT online.add_to_basket(%s, %s, 7)", (basket_id, "P006")))
    a_order, _, a_lines = checkout(bag_a)
    check("R25 first to check out wins: A is blocked, item stays in A's bag",
          (None, ("unavailable", None), "open", 1, 3),
          (a_order, a_lines["P006"], one("SELECT status FROM online.basket WHERE basket_id=%s", (bag_a,)),
           one("SELECT count(*)::int FROM online.basket_item WHERE basket_id=%s", (bag_a,)), online("P006")))
    check("R16 A's blocked item: sold out after it went in the bag", "sold out after it went in the bag",
          one("SELECT reason FROM dw.rpt_checkout_blocked WHERE basket=%s", (f"basket {bag_a}",)))

    print("\n-- Pickup options: only stores holding an item; the customer chooses")
    basket_id = bag("2026", {"P018": 1, "P013": 1})
    opts = options(basket_id)
    check("R24 best option: Newtown has both items, no transfers", ("S04", 2, 0), opts[0])
    check("R24 Bondi (has the bed) offered with 1 transfer", True, ("S02", 1, 1) in opts)
    check("R24 Parramatta (has neither) not offered", False, "S01" in [o[0] for o in opts])
    check("R24 choosing a store that is not offered is refused", "refused",
          _refused("SELECT online.checkout(%s, %s)", (basket_id, cp("S01"))))
    held_s04 = reserved("S04", "P018")
    order_no, pickup, lines = checkout(basket_id, "S02")
    check("R24 customer chose Bondi: bed held there, kit taken from Newtown",
          (True, "S02", ("available", "S02"), ("available", "S04")),
          (order_no is not None, pickup, lines["P013"], lines["P018"]))
    check("R8 kit held at Newtown until sent", held_s04 + 1, reserved("S04", "P018"))
    check("R21 cannot collect before the kit arrives", "refused",
          _refused("SELECT store_ops.collect_order(%s)", (str(order_no),)))
    store_step("dispatch_order_transfers", order_no)
    check("R21 dispatch: leaves Newtown, in transit", (held_s04, ("transfer_out", "S04", 0, -1)),
          (reserved("S04", "P018"), last_event()))
    check("R21 cannot cancel while in transit", "refused",
          _refused("SELECT store_ops.cancel_order(%s, 'x')", (str(order_no),)))
    check("R21 open order shows the kit in transit", "in transit",
          one("SELECT line_status FROM dw.rpt_open_reservations WHERE order_no=%s AND product_code='P018'", (str(order_no),)))
    store_step("receive_order_transfers", order_no)
    check("R21 receive: kit held at Bondi", (1, ("transfer_in", "S02", 0, 1)),
          (reserved("S02", "P018"), last_event()))
    store_step("collect_order", order_no)
    check("R5 whole order collected at Bondi", (0, 0, ("collection", "S02", 0, -1)),
          (reserved("S02", "P018"), reserved("S02", "P013"), last_event()))

    print("\n-- Cancelling after a transfer arrived")
    basket_id = bag("2026", {"P018": 1, "P009": 1})
    order_no, pickup, lines = checkout(basket_id, "S02")
    check("R24 kit taken from Penrith (the only store left with one)", ("S02", ("available", "S05")),
          (pickup, lines["P018"]))
    store_step("dispatch_order_transfers", order_no)
    store_step("receive_order_transfers", order_no)
    shelf_s02 = in_store("S02", "P018")
    store_step("cancel_order", order_no, "Customer cancelled")
    check("R5 cancel after arrival: kit goes on Bondi's shelf", (shelf_s02 + 1, 0),
          (in_store("S02", "P018"), reserved("S02", "P018")))

    print("\n-- Two items in the bag, one not available in any single store")
    p13_total = actual_total("P013")
    shown = {p: online(p) for p in ("P009", "P013")}
    held_before = reserved("S02", "P009")
    basket_id, order_no, pickup, lines = order("2026", {"P009": 1, "P013": 2})
    check("R23 checkout blocked before payment: no order", None, order_no)
    check("R23 the check found the duck at Bondi, 2 beds in no single store",
          (("available", "S02"), ("unavailable", None)), (lines["P009"], lines["P013"]))
    check("R23 nothing held, website unchanged, bag still open",
          (held_before, (shown["P009"], shown["P013"]), "open"),
          (reserved("S02", "P009"), (online("P009"), online("P013")),
           one("SELECT status FROM online.basket WHERE basket_id=%s", (basket_id,))))
    check("R16 blocked item recorded with reason: split across stores",
          (True, "enough stock in total but no single store had enough"),
          (p13_total >= 2, one("SELECT reason FROM dw.rpt_checkout_blocked WHERE basket=%s", (f"basket {basket_id}",))))
    run("SELECT online.remove_from_basket(%s, %s), 1", (basket_id, "P013"))
    order_no, pickup, lines = checkout(basket_id)
    check("R22 after removing the beds: paid, duck collected at Bondi", (True, "S02", ("available", "S02")),
          (order_no is not None, pickup, lines["P009"]))
    check("R6 website lowered only once paid, for the paid item", (shown["P009"] - 1, shown["P013"]),
          (online("P009"), online("P013")))

    print("\n-- Collection and cancellation (local)")
    _, order_no, _, _ = order("2042", {"P009": 2})
    held = reserved("S04", "P009")
    store_step("collect_order", order_no)
    check("R5 collection: reserved down, shelf unchanged", held - 2, reserved("S04", "P009"))
    check("R5 collection fact", ("collection", "S04", 0, -2), last_event())
    _, order_no, _, _ = order("2042", {"P009": 1})
    shelf, shown = in_store("S04", "P009"), online("P009")
    store_step("cancel_order", order_no, "Check cancel")
    check("R5 cancellation: back on the shelf", shelf + 1, in_store("S04", "P009"))
    check("R5 cancellation: the website shows the unit again at once", shown + 1, online("P009"))

    print("\n-- Sold out after it went in the bag -> blocked at checkout, before payment")
    basket_id = bag("2067", {"P017": 1})
    check("R25 the item went in the bag while the stores had it", 1,
          one("SELECT count(*)::int FROM online.basket_item WHERE basket_id=%s", (basket_id,)))
    for store in ("S01", "S02", "S03", "S04", "S05"):
        sell_all(store, "P017")
    check("R6 the website shows the sell-out at once", 0, online("P017"))
    last = max_event()
    order_no, _, _ = checkout(basket_id)
    attempt = one("SELECT max(attempt_no) FROM online.checkout_attempt WHERE basket_id=%s", (basket_id,))
    check("R27 a blocked checkout has no order ID; it traces to the checkout attempt",
          [f"ONLINE:checkout attempt {attempt} item P017"], new_refs(last))
    check("R23 checkout blocked: no order, no payment", None, order_no)
    check("R16 checkout_blocked fact at the pickup store (Chatswood)", "S03",
          one("SELECT s.store_code FROM dw.fact_stock_event f JOIN dw.dim_store s USING (store_key) "
              "WHERE f.order_ref=%s AND f.event_type='checkout_blocked'", (f"basket {basket_id}",)))
    check("R16 report reason", "sold out after it went in the bag",
          one("SELECT reason FROM dw.rpt_checkout_blocked WHERE basket=%s", (f"basket {basket_id}",)))

    print("\n-- More than the website shows cannot go in the bag")
    n = events()
    basket_id = bag("2000", {"P001": 1})
    check("R7 adding more than the website shows is refused", "refused",
          _refused("SELECT online.add_to_basket(%s, %s, %s)", (basket_id, "P018", online("P018") + 1)))
    check("R11 adding to a bag writes no stock event", n, events())

    print("\n-- Data quality: unknown item (not on the warehouse product list)")
    n = events()
    run("SELECT supply.record_supplier_delivery(%s, 'SUP-02', 'PO-CHECK-2', '{P019}', '{2}')", (loc("S01"),))
    run("SELECT store_ops.record_sale(%s, '{P019}', '{1}')", (sno("S01"),))
    check("R14 store system works with the new item", 7,
          one("SELECT in_store_quantity FROM store_ops.store_stock WHERE store_no=%s AND item_no='P019'", (sno("S01"),)))
    check("R14 both rows rejected, not loaded", (2, n),
          (one("SELECT count(*)::int FROM etl.v_data_quality"), events()))
    check("R14 reason: unknown item", True,
          one("SELECT bool_and(reject_reason LIKE 'Unknown item P019%') FROM etl.v_data_quality"))
    check("R19 reconciliation flags the gap", "not in warehouse - unknown item",
          one("SELECT status FROM dw.rpt_reconciliation WHERE item_no='P019'"))
    check("R14 an item not in the store catalogue cannot be added", "refused", _refused("SELECT etl.add_item('P999')"))
    run("SELECT etl.add_item('P019'), 1")
    check("R14 an item cannot be added twice", "refused", _refused("SELECT etl.add_item('P019')"))
    run("SELECT etl.run_etl()")
    check("R14 after adding the item both rows load", (0, n + 2),
          (one("SELECT count(*)::int FROM etl.v_data_quality"), events()))
    check("R12 P019 added to dim_product", 19, one("SELECT count(*)::int FROM dw.dim_product"))

    print("\n-- Overdue click-and-collect orders are cancelled")
    shelf, held = in_store("S01", "P013"), reserved("S01", "P013")
    cancelled = run("SELECT store_ops.cancel_overdue_orders()")
    check("R26 overdue order 3 cancelled, beds back on Parramatta's shelf", (1, shelf + 2, held - 2),
          (cancelled, in_store("S01", "P013"), reserved("S01", "P013")))
    check("R26 reason recorded", "Not collected within 3 days",
          one("SELECT DISTINCT cancel_reason FROM store_ops.reservation WHERE web_order_ref='3'"))
    check("R26 no overdue orders left; in-transit order 5 untouched", (0, 2),
          (one("SELECT count(*)::int FROM dw.rpt_open_reservations WHERE overdue"),
           one("SELECT count(*)::int FROM store_ops.reservation WHERE web_order_ref='5' AND status='in_transit'")))
    # The same job ten days later, tried and rolled back: every ready order would
    # go, but order 5 is still waiting for a transfer, so it is never "not collected".
    ready_orders = one("SELECT count(DISTINCT order_no)::int FROM dw.rpt_open_reservations WHERE order_ready")
    with conn.cursor() as cur:
        cur.execute("SAVEPOINT ten_days_later")
    later = one("SELECT store_ops.cancel_overdue_orders(3, now() + interval '10 days')")
    kept = one("SELECT count(*)::int FROM store_ops.reservation WHERE web_order_ref='5' AND status IN ('held', 'in_transit')")
    with conn.cursor() as cur:
        cur.execute("ROLLBACK TO SAVEPOINT ten_days_later")
    conn.commit()
    check("R26 overdue counts from when the whole order is ready: only ready orders are cancelled, order 5 is kept",
          (ready_orders, 3), (later, kept))

    print("\n-- Final reconciliation")
    check("R6 website number = combined available stock in the warehouse, every product sold online", 0,
          one("""SELECT count(*)::int FROM online.website_stock w
                  JOIN dw.dim_product p ON p.product_code = w.item_no
                  LEFT JOIN (SELECT product_key, sum(quantity_change) AS q FROM dw.fact_stock_event
                              GROUP BY product_key) f ON f.product_key = p.product_key
                 WHERE w.available_quantity <> coalesce(f.q, 0)"""))
    check("R19 warehouse reconciles with store system", 0, not_matching())
    check("R13 every fact traces to one loaded staging row", events(),
          one("SELECT count(*)::int FROM etl.v_staging WHERE load_status='loaded'"))
    check("R18 daily sales report uses dim_date", True,
          one("SELECT count(*) > 0 FROM dw.rpt_daily_sales WHERE full_date = current_date"))
    check("R18 daily sales include both channels", ["in-store", "online"],
          [r[0] for r in db.query(conn, "SELECT DISTINCT channel FROM dw.rpt_daily_sales ORDER BY 1")[1]])

    conn.close()
    passed = sum(results)
    print(f"\nTOTAL: {len(results)} checks - PASS {passed}, FAIL {len(results) - passed}")
    return 0 if passed == len(results) else 1


def _refused(sql: str, params=None) -> str:
    try:
        with conn.cursor() as cur:
            cur.execute(sql, params)
        conn.rollback()
        return "accepted"
    except psycopg2.Error:
        conn.rollback()
        return "refused"


if __name__ == "__main__":
    sys.exit(main())
