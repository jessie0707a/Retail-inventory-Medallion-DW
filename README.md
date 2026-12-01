# PetHaven Data Solution

**ETL · Data Warehouse · Medallion Architecture · Dimensional Modelling · Dashboard**

An end-to-end data platform prototype for PetHaven, a pet retailer with five Sydney stores and an online store. Three operational systems (store tills, supplier deliveries, online shop) each record stock in their own way: different store codes, different transaction IDs, cartons versus units, UTC versus Sydney time. This project integrates them into **one PostgreSQL data warehouse** through a **near-real-time CDC ETL** organised as **bronze → silver → gold medallion layers**, models the result as a **star schema**, and serves it through a **read-only web dashboard** for the owner, store managers and store staff.

![Dashboard overview](docs/images/dashboard-overview.png)

## Highlights

| Area | What this project demonstrates |
| --- | --- |
| **ETL** | Change-data-capture triggers on every source table; extract → transform → validate → load inside the source transaction (zero lag, source and warehouse can never diverge); idempotent loads keyed on `source_ref`; reject-and-retry instead of guessing; an audit row for every pass |
| **Medallion architecture** | Bronze staging keeps each record exactly as the source sent it; silver conforms codes, units and time zones and quarantines bad rows with a reason; gold holds only validated, business-ready data |
| **Data warehouse** | One transaction fact table as the single history of every stock movement, conformed dimensions, report views, and reconciliation of the warehouse against the live source system |
| **Data modelling** | Conceptual → logical → physical models; explicit grain; surrogate keys; SCD type 1; role-playing and degenerate dimensions; sign rules enforced by a check constraint |
| **Dashboard** | Python + vanilla JS web app over the gold layer, one page per user role, every number traceable back to its source document |
| **Quality** | 92 behaviour checks, 31 dashboard API checks, and an end-to-end SQL walkthrough that ends in an automatic PASS/FAIL summary |

**Stack:** PostgreSQL 15 (PL/pgSQL, triggers, views) · Python 3.11 (standard library HTTP server, psycopg2) · HTML/CSS/JavaScript modules · Docker Compose · CloudBeaver

## Architecture

```mermaid
flowchart LR
    subgraph SRC["Operational sources"]
        S1["store_ops<br/>tills · shelf stock · C&C holds"]
        S2["supply<br/>supplier deliveries (cartons, UTC)"]
        S3["online<br/>bag · checkout · orders"]
    end
    subgraph BRONZE["BRONZE · etl.stg_*"]
        B["raw records in source format<br/>+ source_ref lineage"]
    end
    subgraph SILVER["SILVER · etl.v_transform"]
        V["product-list check · store-code mapping<br/>cartons→units · UTC→Sydney<br/>reject with reason"]
    end
    subgraph GOLD["GOLD · dw"]
        F[("fact_stock_event")]
        D["dim_product · dim_store · dim_date"]
        R["5 report views"]
    end
    DASH["Dashboard<br/>localhost:8080"]

    S1 & S2 & S3 -- "CDC triggers" --> B --> V -- "run_etl()" --> F
    D --- F --> R --> DASH
    S1 -. "live stock" .-> S3
```

## ETL pipeline

Every insert or status change in a source table fires two triggers in the same transaction:

1. **Extract** — a row-level trigger copies the record, unchanged, into a staging table with a unique `source_ref` such as `SUPPLY:supplier SUP-01 order PO-1001 line 1`.
2. **Transform and validate** — `etl.v_transform` checks the item against the warehouse product list, maps the source's store code (`101`, `NSW-PARRA`, `CP-PARRAMATTA`) to the warehouse code (`S01`), converts cartons to units and UTC to the Sydney business date, derives the event type and signed quantities, and looks up surrogate keys. A row that fails gets a `reject_reason` (for example `Unknown item P019`) and is never guessed.
3. **Load** — `etl.run_etl()` refreshes the dimensions, inserts valid rows into the fact table in business-time order, marks every staging row `loaded`, `rejected` or `skipped`, and writes one audit row to `etl.etl_run`.

Rejected rows stay in staging and are retried on every pass, so they load as soon as a data steward fixes the reference data. Because `source_ref` is unique in staging and in the fact table, a source record can never be loaded twice.

Code: [`workspace/db/06_etl.sql`](workspace/db/06_etl.sql)

## Medallion layers

| Layer | Objects | Content | Rule |
| --- | --- | --- | --- |
| **Bronze** | `etl.stg_store_sale_line`, `stg_supplier_delivery_line`, `stg_reservation_change`, `stg_checkout_item` | Records as captured, in source format, with lineage and load status | Append only, one row per source record |
| **Silver** | `etl.v_transform`, `etl.item_list`, `etl.store_xref`, `etl.v_data_quality` | Conformed rows in warehouse terms; rejected rows with their reason | Reject, never guess; retried on every pass |
| **Gold** | `dw.dim_*`, `dw.fact_stock_event`, `dw.rpt_*` | Star schema and report views | Only validated rows; every fact traces back to bronze |

## Data warehouse and data modelling

```mermaid
erDiagram
    DIM_DATE ||--o{ FACT_STOCK_EVENT : date_key
    DIM_PRODUCT ||--o{ FACT_STOCK_EVENT : product_key
    DIM_STORE ||--o{ FACT_STOCK_EVENT : "store_key (where stock changed)"
    DIM_STORE ||--o{ FACT_STOCK_EVENT : "pickup_store_key (role-playing)"
    FACT_STOCK_EVENT {
        bigint event_id PK
        text event_type
        int quantity_change "signed, shelf"
        int reserved_change "signed, held"
        int units
        text order_ref "degenerate dimension"
        text source_ref UK "lineage"
        int etl_run_id FK "audit"
    }
```

- **Grain:** one stock-changing event for one product at one physical store. Eight event types (sale, supplier delivery, reservation, transfer out/in, collection, cancellation, blocked checkout), each with a fixed effect on shelf and reserved stock enforced by the `ck_fact_signs` check constraint.
- **Why a transaction fact:** current stock is the sum of signed measures, stock at any point in time is the sum up to that event, and the table is a complete audit trail. Every report reads the same history.
- **Dimensions:** conformed `dim_product` and `dim_store` with surrogate keys (SCD type 1); `dim_date` covering 2020–2035 with `date_key = YYYYMMDD` on the Sydney calendar. `pickup_store_key` reuses `dim_store` as a role-playing dimension, and `order_ref` is a degenerate dimension.
- **Reports (gold views):** 1 current stock by store, 2 checkouts blocked before payment (potential lost sales), 3 daily and per-product sales by channel, 4 open click & collect orders with transfer status and overdue flag, 5 reconciliation of the warehouse against the live store system plus rejected source rows.

The full design (conceptual, logical and physical models, rationale, trade-offs and data dictionary) is in [docs/Architecture_and_Data_Model.md](docs/Architecture_and_Data_Model.md).

## Dashboard

A read-only web app over the gold report views, one page per role:

| Page | User | Answers |
| --- | --- | --- |
| **Overview** | Owner | Sales by channel, potential lost sales and their share of online demand, out-of-stock shelves, data quality, best sellers, and which store needs attention |
| **Store stock** | Store managers | Stock left against units sold per product, low-stock filter, and a drawer with every stock movement behind a number, down to the supplier order or till receipt |
| **Click & collect orders** | Store staff | Orders to send, in transit, ready to collect and overdue, per pickup store |

![Store stock page](docs/images/dashboard-store-stock.png)

Backend: [`workspace/dashboard/server.py`](workspace/dashboard/server.py) and [`queries.py`](workspace/dashboard/queries.py) (parameterised, read-only SQL over the report views). Frontend: [`workspace/dashboard/static/`](workspace/dashboard/static/). Specification: [docs/Dashboard_Implementation_Spec.md](docs/Dashboard_Implementation_Spec.md).

## The business scenario

The online store reads stock live from the store system, and checkout checks and locks real store stock **before payment**, so a paid order can always be fulfilled. A customer can choose any store holding at least one item for pickup; items held elsewhere are transferred (dispatch → in transit → receive). A checkout is blocked, with nothing charged, when an item sold out after it went in the bag or no single store has the whole quantity, and the warehouse records it as a potential lost sale. The sample data is a week of trading created through the source systems' own functions, so all 155 source records pass through the ETL: 146 facts loaded, 9 skipped, 0 rejected, 90 of 90 store-product pairs reconciled.

## Run it

You need **Docker Desktop** and **Git**. Run every command from the repository root.

```bash
git clone https://github.com/jessie0707a/Retail-inventory-Medallion-DW.git
cd Retail-inventory-Medallion-DW
docker compose up -d                                              # PostgreSQL, Python, CloudBeaver
docker compose exec python python /workspace/scripts/build.py      # build pethaven_demo with a week of sample data
docker compose -f docker-compose.yml -f workspace/dashboard/compose.dashboard.yml up -d dashboard
```

Open the dashboard at <http://localhost:8080>. The first `docker compose up` downloads images and can take several minutes; give PostgreSQL 20–30 seconds before `build.py`. The build is safe to rerun and only ever drops `pethaven_demo` and `pethaven_check`.

**Explore in SQL:** open CloudBeaver at <http://localhost:8978> (host `postgres`, port `5432`, database `pethaven_demo`, user/password `student`/`student`) and run [demo/video_demo_script.sql](demo/video_demo_script.sql) one statement at a time. It sends one event through each source, shows each layer from bronze to gold, the reports and the dashboard, runs a data-validation test, and ends with an automatic PASS/FAIL summary (T1–T11).

**Make your own events:** `docker compose exec python python /workspace/scripts/demo.py <command>`

| Command | What it does |
| --- | --- |
| `sale S01 P003 2 P005 1` | In-store till sale (one receipt, any number of items) |
| `supplier-delivery S03 P001 5` | Supplier delivery in cartons |
| `order 2026 P009 1 P018 1 [--pickup S02]` | Online bag from a customer postcode: pickup options, then checkout |
| `remove 10 P013` / `checkout 10` | After a blocked checkout: edit the bag and check out again |
| `dispatch 6` / `receive 6` / `collect 6` / `cancel 6` | Click & collect order steps |
| `cancel-overdue` | Cancel orders not collected within 3 days of being ready |
| `etl` | Run one ETL pass by hand and show the latest runs |
| `add-item P019` | Data steward adds an item to the product list; its rejected rows load on the next pass |
| `report stock [S01]` / `blocked` / `sales` / `reservations` / `reconciliation` / `all` | Reports 1–5 |

**Run the checks** (each builds a separate `pethaven_check` database):

```bash
docker compose exec python python /workspace/tests/check_demo.py       # TOTAL: 92 checks - PASS 92
docker compose exec python python /workspace/tests/check_dashboard.py  # TOTAL: 31 checks - PASS 31
```

Every business rule is mapped to its SQL and its checks in [docs/traceability.md](docs/traceability.md).

### Troubleshooting

| Message | Cause and fix |
| --- | --- |
| `Cannot connect to the Docker daemon` | Docker Desktop is not running. Start it and retry. |
| `Connection refused` from `build.py` | PostgreSQL is still starting. Wait 20–30 seconds and retry. |
| `container name "/student-postgres" is already in use` | Another copy of this project is running. Run `docker compose down` (without `-v`) in that copy's folder. |
| Dashboard says "Database or server unavailable" | The dashboard and PostgreSQL are on different Docker networks. Connect them: `docker network connect $(docker inspect -f '{{range $k,$v := .NetworkSettings.Networks}}{{$k}}{{end}}' student-postgres) student-dashboard`. More in [docs/dashboard_runbook.md](docs/dashboard_runbook.md). |
| `port is already allocated` | Another program uses 5432, 8978 or 8080. Stop it and retry. |
| Git Bash rewrites `/workspace` | Use PowerShell, or prefix the command with `MSYS_NO_PATHCONV=1`. |

## Repository layout

```text
workspace/
  db/01_schemas.sql                 five schemas and the medallion layers
  db/02_store_ops.sql               source 1: store system (tills, stock, click & collect)
  db/03_supply.sql                  source 2: supplier deliveries
  db/04_online.sql                  source 3: online store (live stock, bag, checkout)
  db/05_warehouse.sql               gold: star schema
  db/06_etl.sql                     bronze + silver: CDC extract, transform, validate, load
  db/07_reports.sql                 gold: report views
  db/seed/                          reference data and a week of trading
  scripts/                          build.py, demo.py, shared helpers
  dashboard/                        server, queries, static pages, Compose overlay
  tests/                            check_demo.py, check_dashboard.py
demo/video_demo_script.sql          end-to-end SQL walkthrough (T1-T11)
docs/                               architecture and data model, traceability, dashboard spec and runbook,
                                    implementation notes, plain-language guide
docker-compose.yml, python/         Docker environment
```

## Documentation

- [Architecture and data model](docs/Architecture_and_Data_Model.md): conceptual, logical and physical models, ETL and medallion design, rationale, trade-offs, data dictionary
- [Traceability](docs/traceability.md): business rule → SQL → check
- [Dashboard specification](docs/Dashboard_Implementation_Spec.md) and [runbook](docs/dashboard_runbook.md)
- [Implementation notes](docs/implementation_notes.md): verification results and limitations
- [How PetHaven works](docs/How_PetHaven_Works.html): a plain-language guide
