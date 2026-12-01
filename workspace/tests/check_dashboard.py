"""API checks for the PetHaven dashboard.

Builds the separate check database (pethaven_check, never the demo database),
starts the dashboard server in this process on a free local port, and checks
its read-only endpoints against the report views. Business events are made
with the source systems' own SQL functions, as scripts/demo.py does.
Prints PASS/FAIL per check and exits 1 if any check fails.

Usage (from the repository root)
    docker compose exec python python /workspace/tests/check_dashboard.py
"""

from __future__ import annotations

import json
import os
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "dashboard"))

import pethaven_db as db  # noqa: E402
import server  # noqa: E402

results: list[bool] = []
BASE = ""


def check(name: str, expected, actual) -> None:
    ok = expected == actual
    results.append(ok)
    print(f"{'PASS' if ok else 'FAIL'}  {name}: expected {expected!r}, actual {actual!r}")


def request(method: str, path: str, body=None, headers=None):
    data = json.dumps(body).encode() if body is not None else None
    h = {"Content-Type": "application/json"} if body is not None else {}
    h.update(headers or {})
    req = urllib.request.Request(BASE + path, data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def get(path):
    return request("GET", path)


def post(path, body=None):
    return request("POST", path, body if body is not None else {})


def sql(query, params=None):
    conn = db.connect(db.CHECK_DATABASE)
    try:
        return db.query(conn, query, params)[1]
    finally:
        conn.close()


def write(query, params=None):
    """Run one business function in the check database and commit it."""
    conn = db.connect(db.CHECK_DATABASE)
    try:
        result = db.query(conn, query, params)[1]
        conn.commit()
        return result
    finally:
        conn.close()


def main() -> int:
    global BASE
    print(f"Building {db.CHECK_DATABASE} ...")
    db.build_database(db.CHECK_DATABASE, verbose=False)
    httpd = server.make_server("127.0.0.1", 0, db.CHECK_DATABASE)
    BASE = f"http://127.0.0.1:{httpd.server_address[1]}/api"
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    # --- 1. read endpoints match their views --------------------------------------
    s, r = get("/health")
    check("D1 health reports the check database", (200, "pethaven_check"), (s, r["data"]["database"]))

    s, r = get("/stock")
    view = sql("SELECT count(*), sum(in_store_quantity), sum(reserved_quantity) FROM dw.rpt_current_stock_by_store")[0]
    rows = r["data"]["rows"]
    check("D1 stock equals dw.rpt_current_stock_by_store (rows, available, reserved)",
          tuple(view), (len(rows), sum(x["available"] for x in rows), sum(x["reserved"] for x in rows)))
    per_store = {}
    for x in rows:
        per_store[x["store_name"]] = per_store.get(x["store_name"], 0) + x["sold_7_days"]
    check("D1 units sold per store (7 days) add up to Report 3, dw.rpt_daily_sales",
          {n: int(u) for n, u in sql("""SELECT store_name, sum(units_sold) FROM dw.rpt_daily_sales
                                          WHERE full_date > current_date - 7 GROUP BY store_name""") if u},
          {n: u for n, u in per_store.items() if u})
    check("D1 Report 3 per product (dw.rpt_product_sales) adds up to Report 3 by category (units, value)",
          tuple(float(x) for x in sql("""SELECT sum(units_sold), sum(sales_value_at_current_price) FROM dw.rpt_daily_sales""")[0]),
          tuple(float(x) for x in sql("""SELECT sum(units_sold), sum(sales_value_at_current_price) FROM dw.rpt_product_sales""")[0]))
    s2, r2 = get("/stock?from=2020-01-01&to=2020-01-02")
    check("D6 current stock ignores history date parameters", rows, r2["data"]["rows"])

    s, r = get("/checkout/blocked")
    check("D1 blocked items equal dw.rpt_checkout_blocked row count",
          sql("SELECT count(*) FROM dw.rpt_checkout_blocked")[0][0], len(r["data"]["rows"]))
    check("D4 every blocked item has a stable event and attempt id", True,
          all(x["event_id"] and x["attempt_no"] for x in r["data"]["rows"]))

    s, r = get("/reservations")
    check("D1 open reservations equal dw.rpt_open_reservations row count",
          sql("SELECT count(*) FROM dw.rpt_open_reservations")[0][0], len(r["data"]["rows"]))

    s, o = get("/overview")
    ov = o["data"]
    check("D8 overview: data quality equals dw.rpt_reconciliation and etl.v_data_quality",
          (sql("SELECT count(*) FROM dw.rpt_reconciliation")[0][0],
           sql("SELECT count(*) FROM dw.rpt_reconciliation WHERE status = 'match'")[0][0],
           sql("SELECT count(*) FROM etl.v_data_quality")[0][0]),
          (ov["quality"]["compared_pairs"], ov["quality"]["matching_pairs"], ov["quality"]["rejected_rows"]))
    sales = {ch: (int(u), float(v)) for ch, u, v in sql("""
        SELECT channel, sum(units_sold), sum(sales_value_at_current_price)
          FROM dw.rpt_daily_sales WHERE full_date > current_date - 7 GROUP BY channel""")}
    check("D8 overview: 7-day sales equal dw.rpt_daily_sales (units, value per channel)",
          sales, {ch: (x["units"], float(x["value"])) for ch, x in ov["sales_7_days"].items() if x["units"]})
    best = ov["best_sellers"]
    check("D8 overview: best sellers add up to the units sold in their channels", True,
          len(best) <= 8 and all(b["units"] == b["in_store"] + b["online"] for b in best)
          and [b["units"] for b in best] == sorted((b["units"] for b in best), reverse=True))
    empty = dict(sql("""SELECT product_code, count(*) FILTER (WHERE in_store_quantity = 0)
                          FROM dw.rpt_current_stock_by_store GROUP BY product_code"""))
    check("D8 overview: best sellers mark how many stores have each one out of stock (Report 1)",
          ({b["product_code"]: empty.get(b["product_code"], 0) for b in best},
           sql("SELECT count(*) FROM dw.dim_store WHERE channel = 'physical'")[0][0]),
          ({b["product_code"]: b["out_of_stock_stores"] for b in best}, ov["store_count"]))
    lost_units, lost_value = sql("""
        SELECT coalesce(sum(b.quantity_in_bag), 0), coalesce(sum(b.quantity_in_bag * p.unit_price), 0)
          FROM dw.rpt_checkout_blocked b JOIN dw.dim_product p USING (product_code)
         WHERE b.attempted_at::date > current_date - 7""")[0]
    online = ov["sales_7_days"]["online"]["units"]
    check("D8 overview: lost sales and share of online demand follow dw.rpt_checkout_blocked",
          (int(lost_units), float(lost_value),
           round(lost_units / (online + lost_units), 4) if online + lost_units else None),
          (ov["lost_sales"]["units"], float(ov["lost_sales"]["value"]), ov["lost_sales"]["share_of_online_demand"]))
    check("D8 overview: stores needing attention match their reports (out of stock, overdue orders)",
          {r[0]: (r[1], r[2]) for r in sql("""
              SELECT s.store_code,
                     (SELECT count(*) FROM dw.rpt_current_stock_by_store c
                       WHERE c.store_code = s.store_code AND c.in_store_quantity = 0),
                     (SELECT count(DISTINCT r.order_no) FROM dw.rpt_open_reservations r
                       WHERE r.pickup_store = s.store_name AND r.overdue)
                FROM dw.dim_store s WHERE s.channel = 'physical'""") if r[1] or r[2]},
          {x["store_code"]: (x["out_of_stock"], x["overdue_orders"]) for x in ov["stores"]
           if x["out_of_stock"] or x["overdue_orders"]})

    # --- 2. validation and refusals ------------------------------------------------
    check("D2 bad product code is refused", 400, get("/stock/events?product=P001;drop")[0])
    check("D2 missing attempt is 404", 404, get("/checkout/attempts/999999")[0])
    check("D2 unknown endpoint is 404", 404, get("/nope")[0])
    check("D2 the dashboard is read-only (POST is 405)", 405, post("/stock")[0])

    # --- 3. sale and supplier delivery reach the reports ----------------------------
    def s01_p001():
        return next(x for x in get("/stock")[1]["data"]["rows"] if x["store_code"] == "S01" and x["product_code"] == "P001")
    before = s01_p001()
    sale_no = write("SELECT store_ops.record_sale('101', ARRAY['P001'], ARRAY[1])")[0][0]
    after = s01_p001()
    check("D3 sale lowers warehouse available at S01 by 1 at once", before["available"] - 1, after["available"])
    s, e = get("/stock/events?product=P001&store=S01&limit=1")
    check("D5 the newest S01 event traces to its receipt number", f"STORE:receipt {sale_no} line 1",
          e["data"]["rows"][0]["source_ref"])

    write("SELECT supply.record_supplier_delivery('NSW-CHATS', 'SUP-01', 'PO-DASH-0', ARRAY['P001'], ARRAY[5])")
    ev, units, sydney_date = sql("""
        SELECT event_id::text, units, (event_ts AT TIME ZONE 'Australia/Sydney')::date::text
          FROM dw.fact_stock_event WHERE source_ref = 'SUPPLY:supplier SUP-01 order PO-DASH-0 line 1'""")[0]
    check("D3 supplier delivery converts 5 cartons to 20 units", 20, units)
    s, e = get(f"/stock/events?product=P001&store=S03&from={sydney_date}&to={sydney_date}")
    check("D6 history date filter includes the event on its Sydney date", True, ev in [x["event_id"] for x in e["data"]["rows"]])

    # --- 4. blocked checkout: report and source record --------------------------------
    # The customer adds the last aquarium kits to the bag; the stores sell them
    # before the customer checks out.
    orders_before = sql("SELECT count(*) FROM online.web_order")[0][0]
    bag = write("SELECT online.create_basket('2026')")[0][0]
    write("SELECT online.add_to_basket(%s, 'P018', 1), 1", (bag,))
    for store_no, qty in sql("""SELECT store_no, in_store_quantity FROM store_ops.store_stock
                                 WHERE item_no = 'P018' AND in_store_quantity > 0 ORDER BY store_no"""):
        write("SELECT store_ops.record_sale(%s, ARRAY['P018'], ARRAY[%s])", (store_no, qty))
    check("D4 checkout is blocked (no order)", None, write("SELECT online.checkout(%s, NULL)", (bag,))[0][0])
    first_attempt = str(sql("SELECT max(attempt_no) FROM online.checkout_attempt WHERE basket_id = %s", (bag,))[0][0])
    check("D4 blocked checkout creates no order", orders_before, sql("SELECT count(*) FROM online.web_order")[0][0])
    blocked = [x for x in get("/checkout/blocked")[1]["data"]["rows"] if x["attempt_no"] == first_attempt]
    check("D4 blocked item appears in Report 2 with its attempt and reason", (1, "P018", "sold_out", 0),
          (len(blocked), blocked[0]["product_code"] if blocked else None,
           blocked[0]["reason_code"] if blocked else None, blocked[0]["combined_available_then"] if blocked else None))
    s, a = get(f"/checkout/attempts/{first_attempt}")
    check("D4 source attempt shows no order and an open bag", ("blocked", None, "open"),
          (a["data"]["attempt"]["outcome"], a["data"]["attempt"]["order_no"], a["data"]["attempt"]["basket_status"]))
    write("SELECT online.remove_from_basket(%s, 'P018'), 1", (bag,))
    write("SELECT online.add_to_basket(%s, 'P001', 1), 1", (bag,))
    write("SELECT online.checkout(%s, NULL)", (bag,))
    s, o = get("/reservations")
    check("D4 the paid retry's lines are in the open reservations",
          sql("SELECT count(*) FROM dw.rpt_open_reservations")[0][0], len(o["data"]["rows"]))

    # --- 5. unknown item: the shared data warning --------------------------------------
    write("SELECT supply.record_supplier_delivery('NSW-PARRA', 'SUP-02', 'PO-DASH-1', ARRAY['P019'], ARRAY[2])")
    write("SELECT store_ops.record_sale('101', ARRAY['P019'], ARRAY[1])")
    q = get("/status")[1]["data"]["quality"]
    check("D5 status warns that the warehouse may be incomplete", (True, 2, 1),
          (q["incomplete"], q["rejected_rows"], q["mismatched_pairs"]))
    check("D8 overview carries the same warning", True, get("/overview")[1]["data"]["quality"]["incomplete"])
    write("SELECT etl.add_item('P019'), 1")
    write("SELECT etl.run_etl('manual')")
    q = get("/status")[1]["data"]["quality"]
    check("D5 the warning clears once the item is added and the ETL runs", (False, 0, 0),
          (q["incomplete"], q["rejected_rows"], q["mismatched_pairs"]))

    # --- 6. disconnected state ------------------------------------------------------
    saved = os.environ.get("PGPORT")
    os.environ["PGPORT"] = "1"
    s, r = get("/status")
    if saved is None:
        os.environ.pop("PGPORT")
    else:
        os.environ["PGPORT"] = saved
    check("D6 unreachable database is a 503 with guidance", (503, "database_unavailable"), (s, r["error"]["code"]))

    httpd.shutdown()
    passed = sum(results)
    print(f"\nTOTAL: {len(results)} checks - PASS {passed}, FAIL {len(results) - passed}")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
