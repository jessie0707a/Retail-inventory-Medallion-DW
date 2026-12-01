# Implementation status

Current verification results, what is built, and what is deliberately not implemented. The design is in [Architecture_and_Data_Model.md](Architecture_and_Data_Model.md); the rule → SQL → check mapping is in [traceability.md](traceability.md).

## Verification results (1 December 2026)

Run in the Docker environment (PostgreSQL 15) from the repository root:

```bash
docker compose exec python python /workspace/scripts/build.py
docker compose exec python python /workspace/tests/check_demo.py
docker compose exec python python /workspace/tests/check_dashboard.py
```

| Measure | Result |
| --- | --- |
| Build (`build.py`) | All 9 SQL files applied without error |
| Behaviour checks (`check_demo.py`) | 92 / 92 PASS, exit code 0 |
| Dashboard API checks (`check_dashboard.py`) | 31 / 31 PASS |
| End-to-end walkthrough (`demo/video_demo_script.sql`) | Runs top to bottom on a fresh build with no errors and ends with 11 PASS checks (T1-T11) |
| Seed result | 155 source records staged → 146 fact rows loaded, 9 skipped, 0 rejected; 7 paid orders, 1 checkout blocked before payment |
| Reconciliation after seed and at the end of every check run | 90 / 90 store-product pairs match |
| ETL pass duration (CDC, one till sale) | about 5 ms average, under 10 ms for a whole sale |

## What is implemented

| Component | Objects |
| --- | --- |
| 3 source systems | `store_ops` (6 tables, 12 functions incl. checkout stock check, transfers and overdue cancellation, EAN-13 validation), `supply` (5 tables incl. suppliers and supplier orders, 1 function), `online` (9 tables incl. bag and checkout attempts, the live `website_stock` view, 8 functions incl. pickup options and checkout). All three key products on the same item number. |
| ETL (bronze + silver) | `etl` warehouse product list (`item_list`, `add_item`), store-code mapping (`store_xref`), staging (4), run log, CDC extract triggers (5), `v_transform`, `run_etl`, `load_dimensions`, `v_staging`, `v_data_quality`, look-ups (`v_item_list`, `v_store_codes`) |
| Data warehouse (gold) | `dim_product`, `dim_store`, `dim_date`, `fact_stock_event` (+4 indexes) |
| Reports | 6 views: stock by store, items blocked at checkout, daily sales (both channels), sales per product, open reservations, reconciliation |
| Dashboard | Read-only web app: Overview (sales, potential lost sales, out of stock, data quality, best sellers), Store stock, Click & collect orders |
| Tooling | `build.py`, `demo.py` (15 commands), `video_demo_script.sql`, `check_demo.py`, `check_dashboard.py` |

## Not implemented (out of scope)

| Item | Why | Effect |
| --- | --- | --- |
| Returns, stock adjustments | Out of scope | New event types would be needed; the fact design supports them |
| Splitting one item across stores | Each item comes from one store | An item only several stores together could supply is blocked at checkout (reason "no single store had enough"); the customer can remove it and buy the rest |
| Holding stock when adding to the bag | A bag holds nothing, so the shelf stays free to sell | Stock can sell between bag and checkout; the item is then blocked at checkout (Report 2) |
| Payment processing | Out of scope | "Paid" means the checkout succeeded; no card handling is modelled |
| Pickup at a store holding none of the items | Only stores holding at least one item are offered | Everything would have to be transferred; not offered |
| Scheduled overdue cancellation | `cancel_overdue_orders` is run on demand | Overdue orders stay held until someone runs it |
| Transit time and courier | Dispatch and receive are recorded steps only | No supplier delivery estimate for transferred lines |
| One store code in every system | Each system keeps its own store codes, as separate products from different vendors would | Store codes are mapped through `etl.store_xref`; every new store needs an approved mapping |
| Online order status after placement | The store system owns the transfer/collection/cancellation lifecycle | `web_order.status` stays the outcome at placement; current state is in `store_ops.reservation` and `dw.rpt_open_reservations` |
| SCD type 2 history for prices | Prices are not part of the problem | `rpt_daily_sales` values sales at the current price |
| Separate databases per system / asynchronous CDC | The prototype is one PostgreSQL instance | Documented as a trade-off (Arch 10) |

## Design changes

### 6 October

- **One item number in every system.** `store_ops.product`, `supply.item` and `online.product` all key on the item number (P001); the separate supplier SKU and web SKU, and the online store's `pos_barcode` link, were removed. The barcode, GTIN-14 and units per carton are attributes. `etl.product_xref` was replaced by the warehouse product list (`etl.item_list`): the data-quality demonstration now rejects an "Unknown item" (P019) until it is added with `etl.add_item` / `demo.py add-item`. The store-code mapping (`etl.store_xref`) stays.
- **Transaction IDs per system.** Receipt number (in-store), order ID (online), supplier ID + supplier order number (supplier; new `supply.supplier` table and `supplier_order_no`). Every warehouse event's `source_ref` carries the right one.
- **Wording:** in-store, online and supplier.

## Removed from the previous (v5) design

The earlier prototype (git history up to commit `ac499ca`) modelled a distribution centre, transfers, an overnight import, a midnight snapshot, a 5 am website copy, nine test scenarios and a Supabase backup option. It was replaced on 29 Sep with this smaller design focused on the in-store / online stock mismatch problem. The `.env.example` file and `supabase_backup.md` were removed with it.
