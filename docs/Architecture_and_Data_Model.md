# PetHaven inventory prototype: architecture and data model

This document is the solution design behind the prototype in `workspace/`. It covers the architecture, the conceptual and logical data models, the ETL and its medallion layers, the warehouse, the reports, the reasons for the design and its trade-offs, and a short data dictionary ([section 12](#12-data-dictionary)). [Section 11](#11-where-each-part-is-implemented) lists the files that implement each part.

- Rule → SQL → check mapping: [traceability.md](traceability.md)
- Verification results and limitations: [implementation_notes.md](implementation_notes.md)
- End-to-end walkthrough: [video_demo_script.sql](../demo/video_demo_script.sql)

## 1. Problem in one paragraph

PetHaven has five Sydney stores and an online store. Three operational systems run the business: the store system (tills, shelf stock, click-and-collect holds), the supplier delivery system and the online store. They share an item number but differ in everything else: store codes, transaction IDs, units (the supplier side counts cartons) and time zones (the supplier side records UTC). Nobody can see the whole business in one place, and stock sold in one channel must never be sold again in the other. The prototype does two things. **Operationally**, the online store reads stock live from the store system and checks real store stock at checkout **before payment**, so a paid order can always be fulfilled. **Analytically**, every change in every system is captured, conformed and loaded into **one data warehouse** by a near-real-time ETL organised as medallion layers (bronze staging, silver validation and conformance, gold star schema), and a dashboard reports sales, potential lost sales, stock and orders from it. Operational systems talk to each other directly; the warehouse only records and analyses.

## 2. Solution architecture

```mermaid
flowchart LR
    subgraph S1["Source 1 · store_ops<br/>Store system (POS + store stock)"]
        sale[sale / sale_line]
        stock[(store_stock)]
        res[reservation]
    end
    subgraph S2["Source 2 · supply<br/>Supplier delivery system"]
        del[supplier delivery / supplier_delivery_line]
    end
    subgraph S3["Source 3 · online<br/>Online store"]
        web[website_stock<br/>live view]
        ord[basket · checkout · web_order]
    end
    subgraph BRONZE["etl · BRONZE"]
        stg[staging tables<br/>source format + source_ref]
    end
    subgraph SILVER["etl · SILVER"]
        xref[item_list / store_xref<br/>product list · store-code mapping]
        tr[v_transform<br/>check · map · convert · validate]
        dq[v_data_quality<br/>rejected rows]
    end
    subgraph GOLD["dw · GOLD: integrated data warehouse"]
        dims[dim_product · dim_store · dim_date]
        fact[(fact_stock_event)]
        rpt[report views]
    end
    dash[dashboard]

    sale -- deducts --> stock
    del -- receive_goods --> stock
    ord -- reserve_stock --> res
    res -- holds --> stock

    sale -. CDC extract .-> stg
    del -. CDC extract .-> stg
    res -. CDC extract .-> stg
    ord -. CDC extract .-> stg
    stg --> tr
    xref --> tr
    tr -- run_etl --> fact
    tr --> dq
    S1 -- master data --> dims
    stock -- shelf_totals, live --> web
    fact --> rpt --> dash
```

| Layer | Schema | Responsibility | Not responsible for |
| --- | --- | --- | --- |
| Source 1 | `store_ops` | Stores, product catalogue, live shelf and reserved stock, till receipts (receipt number), click-and-collect holds and transfers between stores | History across systems |
| Source 2 | `supply` | Suppliers (supplier ID), supplier delivery locations, items with units per carton, supplier delivery dockets (supplier order number) in cartons (UTC) | Store stock levels (it calls the store's receiving interface) |
| Source 3 | `online` | Web catalogue, live website stock (read from the store system), collection points, customer postcodes, bags, checkout attempts, online orders (order ID) | Real store stock (it asks the store system to hold stock) |
| Bronze + silver | `etl` | Extract (CDC into staging), warehouse product list, store-code mapping, transform, validate, load, run log, data quality | Business decisions; it never changes source data |
| Gold | `dw` | Conformed dimensions, the stock event fact, reports | Operating checkout or tills |
| Serving | `workspace/dashboard` | Read-only web dashboard over the gold report views | Writing anything |

The prototype runs all five schemas in one PostgreSQL 15 database. Each source schema stands for a separate system: no source table has a foreign key into another source, and the systems interact only through the small functions listed in [section 4.4](#44-how-the-systems-talk-to-each-other).

## 3. Conceptual model

```mermaid
erDiagram
    STORE ||--o{ STOCK_POSITION : holds
    PRODUCT ||--o{ STOCK_POSITION : "is held as"
    STORE ||--o{ SALE : records
    SALE ||--|{ SALE_LINE : contains
    PRODUCT ||--o{ SALE_LINE : "sold as"
    STORE ||--o{ SUPPLIER_DELIVERY : receives
    SUPPLIER_DELIVERY ||--|{ SUPPLIER_DELIVERY_LINE : contains
    PRODUCT ||--o{ SUPPLIER_DELIVERY_LINE : "delivered as"
    CUSTOMER_POSTCODE ||--o{ ONLINE_ORDER : places
    STORE ||--o{ ONLINE_ORDER : "is pickup store for"
    ONLINE_ORDER ||--|{ ORDER_LINE : contains
    PRODUCT ||--o{ ORDER_LINE : "ordered as"
    ORDER_LINE |o--o| RESERVATION : "is held by"
    STORE ||--o{ RESERVATION : "supplies stock for"
    STORE ||--o{ STOCK_EVENT : "happens at"
    PRODUCT ||--o{ STOCK_EVENT : changes
    BAG ||--o{ CHECKOUT_ATTEMPT : "checked out by"
    CHECKOUT_ATTEMPT |o--o| ONLINE_ORDER : "creates when paid"
```

| Entity | Meaning |
| --- | --- |
| Store | One of five physical shops. Also a click-and-collect point. |
| Product (item) | One item PetHaven sells (food, treats, toys, accessories, health, aquatics), identified by its **item number** (P001), the same in every system. |
| Stock position | Units of one product at one store: **in store** (on the shelf, free to sell) and **reserved** (held for online orders). |
| Sale / sale line | An in-store till receipt (**receipt number**) and its items. Reduces the shelf immediately. |
| Supplier / supplier delivery / supplier delivery line | A supplier (**supplier ID**) delivering one **supplier order** (supplier order number) to a store: a docket and its items, in cartons. Increases the shelf immediately. |
| Online order / order line | A click-and-collect order (**order ID**) from a customer postcode, with one line per product. Collected at the **pickup store** the customer chose from the stores holding at least one of the items. |
| Reservation | Stock held for one order line, taken from one store. If that store is not the pickup store, the units are **transferred**: held → in transit → arrived → collected (or cancelled). |
| Stock event | Any change to a stock position, from any system. The single history. |
| Bag / checkout attempt | A customer's bag (nothing held) and each press of "checkout", with the real stock check per item. A paid attempt creates an online order; a blocked one creates none. |
| Website number | One combined available quantity per product, shown online: the live shelf total of all five stores. |

Definitions used everywhere:

- **Real combined available** for a product = sum of `in_store` over the five stores. Reserved units are not available.
- **Website number** = real combined available, read live (`online.website_stock`).
- **Blocked at checkout** = a bag item no single store could supply when the customer checked out (before payment): either it sold out after it went in the bag, or the stock was split across stores.

## 4. Source systems (logical model)

All three systems identify a product by the same **item number**, because that is how the business tells one product from another. What differs is how each system identifies its own **transactions**, its store codes, and its units and time conventions, as separate products from separate vendors would. Integrating those differences is the ETL's job.

| Concept | Store system (`store_ops`) | Supplier delivery system (`supply`) | Online store (`online`) | Warehouse (`dw`) |
| --- | --- | --- | --- | --- |
| Product | `item_no` `P001` | `item_no` `P001` | `item_no` `P001` | `product_code` `P001` (= item number) |
| Product attributes | EAN-13 `barcode` (check digit enforced), description, price | GTIN-14 carton barcode, `units_per_carton`, `supplier_id` | web title, web price | name, category, price from the store system |
| Transaction ID | **receipt number** (`sale_no`) | **supplier ID + supplier order number** (`supplier_id`, `supplier_order_no`) | **order ID** (`order_no`) | `source_ref` keeps it (lineage) |
| Store | `store_no` `101` | `location_code` `NSW-PARRA` | `cp_code` `CP-PARRAMATTA` | `store_code` `S01` |
| Quantity | units | **cartons** (× `units_per_carton`) | units | units |
| Time | `timestamptz` (Sydney) | **`timestamp` in UTC**, no zone | `timestamptz` | `timestamptz` + Sydney `date_key` |

### 4.1 Source 1 — store system (`store_ops`)

| Table | Key | Purpose |
| --- | --- | --- |
| `store` | `store_no` | The five stores (number, name, suburb, postcode). |
| `product` | `item_no` | Catalogue: EAN-13 barcode (an attribute, unique), description, category, shelf price. System of record for product attributes. |
| `store_stock` | `store_no, item_no` | **Live stock**: `in_store_quantity`, `reserved_quantity` (both ≥ 0). |
| `sale` | `sale_no` | Till receipt header (`sale_no` = **receipt number**): store, till, time. |
| `sale_line` | `sale_no, line_no` | Receipt items by item number. A BEFORE INSERT trigger deducts the shelf and refuses the line if short, so the whole receipt fails. |
| `reservation` | `reservation_no` | Hold for one online order line: the store the units come from (`store_no`), the `pickup_store_no`, item number, quantity, **order ID** and line, status `held` / `in_transit` / `arrived` / `collected` / `cancelled`, and the time of each step. |

Operations: `record_sale(store_no, item_nos[], quantities[])` (returns the receipt number), `receive_goods(...)`, `reserve_stock(...)`, `dispatch_order_transfers(order)`, `receive_order_transfers(order)`, `collect_order(order)`, `cancel_order(order, reason)`, `cancel_overdue_orders(days)` (housekeeping: cancels orders not collected within 3 days and puts the stock back), `stores_with_stock(...)`, `find_stock(...)`.

### 4.2 Source 2 — supplier delivery system (`supply`)

| Table | Key | Purpose |
| --- | --- | --- |
| `supplier` | `supplier_id` | The five suppliers (`SUP-01` … `SUP-05`). |
| `location` | `location_code` | Supplier delivery destination; `ship_to_store` is the store number printed on the docket. |
| `item` | `item_no` | Item as the supplier side knows it: description, `supplier_id`, GTIN-14 carton barcode and `units_per_carton` (attributes). |
| `supplier_delivery` | `delivery_no` | Docket: location, `supplier_id`, **`supplier_order_no`** (unique per supplier), `delivered_at_utc`. |
| `supplier_delivery_line` | `delivery_no, line_no` | Items (by item number) in cartons. A BEFORE INSERT trigger converts to units and calls the store's `receive_goods`. |

Operation: `record_supplier_delivery(location_code, supplier_id, supplier_order_no, item_nos[], cartons[])`; a NULL supplier order number is numbered by the system.

### 4.3 Source 3 — online store (`online`)

| Table | Key | Purpose |
| --- | --- | --- |
| `product` | `item_no` | Web catalogue: title, web price. |
| `website_stock` (view) | `item_no` | **Website number**: `available_quantity`, the live shelf total from `store_ops.shelf_totals()`. |
| `collection_point` | `cp_code` | Pickup points with latitude/longitude and the store number. |
| `postcode_location` | `postcode` | Approximate centre of 20 Sydney postcodes. |
| `basket` / `basket_item` | `basket_id` / `basket_id, item_no` | The customer's bag: postcode, status `open` / `checked_out`; each item with the live website number when it was added. |
| `checkout_attempt` / `checkout_attempt_item` | `attempt_no` / `attempt_no, item_no` | Each press of "checkout": pickup collection point, outcome `paid` / `blocked`, order created; per item the website number at checkout, `available` / `unavailable`, and the store that would supply it. |
| `web_order` | `order_no` | A **paid** order (`order_no` = **order ID**), one per checked-out bag: customer postcode, **pickup collection point**. |
| `web_order_line` | `order_no, line_no` | One product on the order: item number, quantity, website number shown, the collection point the units come from, store reservation number. |

Operations: `create_basket(postcode)`, `add_to_basket(basket, item_no, qty)`, `remove_from_basket(basket, item_no)`, `pickup_options(basket)`, `checkout(basket, pickup)` (returns the order ID); `place_online_order(postcode, item_nos[], quantities[], time, pickup)` is a shortcut for all of them.

1. **Adding to the bag** is allowed only up to the live website number. Nothing is held, so the stock can still be sold before checkout. Bags never expire; an item that sells out later stays in the bag but blocks checkout.
2. **Pickup options.** The customer is offered every store that has at least one bag item (the whole quantity) on its shelf, ranked by fewest transfers, then distance from the customer (`online.pickup_options`). A store with none of the items is not offered. The customer picks one; if not, the top option is used.
3. **Checkout, before payment.** For each item the store system (`store_ops.find_stock`) finds the first store whose **real** shelf stock covers the whole quantity — the pickup store first, then the others by distance from it — and locks those stock rows, so whoever checks out first gets the stock and the answer cannot change during checkout.
4. **Any item unavailable → checkout blocked.** Nothing is charged or held, no order is created, the attempt records which items were unavailable, and the bag stays open so the customer can remove them and check out again.
5. **Everything available → paid.** The order is created and every item is held at its supplying store (`store_ops.reserve_stock`); items from another store are later **transferred** to the pickup store (section 4.5). Held units leave the shelf, so the live website number drops at once.

### 4.4 How the systems talk to each other

| Business action | Owner | Calls | Effect |
| --- | --- | --- | --- |
| Supplier delivery recorded | Source 2 | `store_ops.receive_goods(store_no, item_no, units, time)` | Shelf + units, immediately |
| Checkout (stock check) | Source 3 | `store_ops.find_stock(item_no, qty, stores in preference order)` per item | Returns the supplying store and locks the rows; changes nothing |
| Checkout (paid) | Source 3 | `store_ops.reserve_stock(store_no, item_no, qty, order_id, line_no, pickup_store_no, time)` per item | At the supplying store: shelf − qty, reserved + qty, immediately |
| Product page / bag | Source 3 | `store_ops.shelf_totals()` (through `online.website_stock`) | Reads the live combined shelf total; changes nothing |

Items are passed by item number, which every system shares. Stores are passed in the *receiving* system's store code (a supplier delivery docket carries the store number; the website sends the store its store number). That store routing is operational data; the warehouse does **not** rely on it to integrate the sources and maps store codes through its own approved store-code mapping (section 5.2).

### 4.5 Click-and-collect lines and transfers between stores

```mermaid
stateDiagram-v2
    [*] --> held: reserve_stock<br/>(supplying store: shelf −q, reserved +q)
    held --> collected: collect_order<br/>(supplying store = pickup store)
    held --> in_transit: dispatch_order_transfers<br/>(supplying store: reserved −q)
    in_transit --> arrived: receive_order_transfers<br/>(pickup store: reserved +q)
    arrived --> collected: collect_order<br/>(pickup store: reserved −q)
    held --> cancelled: cancel_order<br/>(back on the supplying store's shelf)
    arrived --> cancelled: cancel_order<br/>(back on the pickup store's shelf)
    collected --> [*]
    cancelled --> [*]
```

Example (in the sample data, order 5): a Bondi customer orders 2 cat food, 2 dog beds and 4 scratching posts. The pickup options are Chatswood (has all three, no transfers) and Bondi Junction (has the cat food only); the customer chooses Bondi. Bondi holds the cat food. Bondi has 1 bed and 3 posts, so both lines are taken from Chatswood (the nearest store to Bondi with the whole quantity), dispatched, and — while in transit — belong to no store. When they arrive, Bondi holds them; the customer can collect only once **every** line is at Bondi. An order cannot be cancelled while a line is in transit.

## 5. ETL design and medallion layers (`etl` → `dw`)

The ETL follows the extract → stage → transform/validate → load pattern, organised as medallion layers with an audit log:

| Layer | Objects | Content | Rule |
| --- | --- | --- | --- |
| **Bronze** (raw) | `etl.stg_store_sale_line`, `stg_supplier_delivery_line`, `stg_reservation_change`, `stg_checkout_item` | Every source record as captured, unchanged and in source format (cartons, UTC, source store codes), with `source_ref` and `load_status` | Append only; one row per source record (`source_ref` unique) |
| **Silver** (conformed) | `etl.v_transform`, `etl.item_list`, `etl.store_xref`, `etl.v_data_quality` | Each staged row in warehouse terms: item checked against the product list, store code mapped, cartons → units, UTC → Sydney date, event type and signed quantities, surrogate keys | Reject, never guess; rejected rows wait with a reason and are retried |
| **Gold** (business-ready) | `dw.dim_*`, `dw.fact_stock_event`, `dw.rpt_*` | Star schema and report views read by the dashboard | Only validated rows; every fact traces back to its bronze row |

`etl.etl_run` is the audit log: one row per pass, with what triggered it and how many rows it loaded, rejected or skipped. Silver is applied during the load rather than stored as a separate table: at this volume a view keeps the rules in one place and always current.

### 5.1 Extract: change data capture into staging

Row-level AFTER triggers copy each new source record, **unchanged and in source format**, into one staging table per record type. Each staged row gets a unique `source_ref` that names the source system and its **transaction ID**, and `load_status = 'pending'`.

| Source record | Staging table | Captured as | `source_ref` |
| --- | --- | --- | --- |
| `store_ops.sale_line` (+ header) | `stg_store_sale_line` | store number, item number, quantity, sold time | `STORE:receipt 12 line 1` (receipt number) |
| `supply.supplier_delivery_line` (+ docket, item) | `stg_supplier_delivery_line` | supplier ID, supplier order number, location code, item number, **cartons**, units per carton, **UTC** time | `SUPPLY:supplier SUP-01 order PO-1001 line 1` |
| `store_ops.reservation` insert / status change | `stg_reservation_change` | `held` / `in_transit` / `arrived` / `collected` / `cancelled`; the store where that step changed stock; the pickup store; item number, quantity, order ID and line | `STORE:order 5 line 2 held` (order ID) |
| `online.checkout_attempt_item` (+ attempt) | `stg_checkout_item` | basket, item number, quantity, pickup collection point, `available` / `unavailable` | `ONLINE:checkout attempt 9 item P018` (a blocked checkout never gets an order ID) |

### 5.2 Transform: product list and store-code mapping

Items need no mapping: every system uses the same item number, and the warehouse uses it as `product_code`. The warehouse accepts an item only once it is on its **product list**, `etl.item_list` (reference data kept by a data steward, `etl.add_item('P019')`, with `added_by` and `added_at`). A record for any other item is rejected as **Unknown item**, never loaded under a guess.

Store codes still differ per system, so `etl.store_xref` maps each `(source_system, store code)` to the warehouse `store_code` (S01…), with `approved_by` and `approved_at`. A store code is matched **only** through an approved mapping, never by name.

`etl.v_transform` turns every staged row still to process into warehouse terms:

| Step | Rule |
| --- | --- |
| Codes | item number → checked against the product list → `product_key`; source store code → `store_code` (approved mapping) → `store_key` |
| Units | supplier deliveries: `cartons × units_per_carton` |
| Time | supplier deliveries: `delivered_at_utc AT TIME ZONE 'UTC'`; every event gets the **Sydney** business `date_key` |
| Event type | sale line → `store_sale`; supplier delivery line → `supplier_delivery`; reservation held / in_transit / arrived / collected / cancelled → `reservation` / `transfer_out` / `transfer_in` / `collection` / `cancellation`; checkout item unavailable → `checkout_blocked` |
| Pickup store | order events also get `pickup_store_key` (role-playing store dimension) from the pickup store code |
| Signed quantities | from the event type (table in 6.2) |
| Skips | checkout items that were available get a `skip_reason`: no stock moved at checkout, and if the order was paid its stock movements come from the store reservations (loading both would double count) |

### 5.3 Validate: reject, never guess

A row gets a `reject_reason`, and is not loaded, when its item is not on the warehouse product list (`Unknown item P019: not on the warehouse product list`), its store code has no approved mapping, the quantity is not positive, the time is missing, or the date falls outside `dim_date`. Rejected rows stay in staging and are **retried on every ETL pass**, so they load as soon as the steward adds the item (or approves the store mapping). They are visible in `etl.v_data_quality`, on the dashboard's data quality tile and warning banner, and the gap shows up in the reconciliation report.

### 5.4 Load and scheduling

`etl.run_etl()` performs one pass: refresh dimensions (SCD type 1, only rows that changed), insert valid rows into `dw.fact_stock_event` in business-time order, mark each staged row `loaded` (with its `event_id`), `rejected` or `skipped` (with a note), and record counts in `etl.etl_run`.

A statement-level trigger on each source table runs one pass straight after the source statement, inside the same transaction (`trigger_source = 'cdc:<table>'`). This near-real-time micro-batch means the warehouse is never behind the stores. If the load fails, the source change rolls back with it, so the two can never disagree. The same function can be run by hand (`SELECT etl.run_etl();`, or `demo.py etl`), for example after a data steward adds an item. The ETL needs no scheduler.

Idempotency and lineage: `source_ref` is unique in staging and in the fact table, so a source record is loaded at most once. Every fact row carries `source_system`, `source_ref` (with the receipt number, supplier order number or order ID) and `etl_run_id`.

## 6. Data warehouse (`dw`, logical model)

```mermaid
erDiagram
    DIM_DATE ||--o{ FACT_STOCK_EVENT : date_key
    DIM_PRODUCT ||--o{ FACT_STOCK_EVENT : product_key
    DIM_STORE ||--o{ FACT_STOCK_EVENT : store_key
    DIM_STORE ||--o{ FACT_STOCK_EVENT : pickup_store_key

    FACT_STOCK_EVENT {
        bigint event_id PK
        text event_type
        int product_key FK
        int store_key FK
        int date_key FK
        timestamptz event_ts
        int quantity_change
        int reserved_change
        int units
        text order_ref "degenerate dimension"
        int pickup_store_key FK "role-playing store"
        text source_system
        text source_ref UK "lineage"
        int etl_run_id FK
    }
    DIM_PRODUCT {
        int product_key PK
        text product_code UK
        text product_name
        text category
        numeric unit_price
    }
    DIM_STORE {
        int store_key PK
        text store_code UK
        text store_name
        text channel "physical"
        text suburb
        text postcode
    }
    DIM_DATE {
        int date_key PK "YYYYMMDD"
        date full_date
        text day_name
        bool is_weekend
        int week_of_year
        int month_number
        int quarter
        int year
    }
```

### 6.1 Dimensions

| Dimension | Rows | Notes |
| --- | --- | --- |
| `dim_product` | 18 (19 once P019 is added to the product list) | Surrogate key + `product_code`, which **is the item number** (P001, the same in every source). One row per item on the warehouse product list. Attributes from the store catalogue. SCD type 1. |
| `dim_store` | 5 | The five physical stores. Online sales are credited to the pickup store through `pickup_store_key`. |
| `dim_date` | 5,844 | 2020-01-01 to 2035-12-31, `date_key` = `YYYYMMDD` in Sydney time. |

### 6.2 Fact: `fact_stock_event`

**Grain:** one stock-changing event for one product at one physical store. It is a transaction fact table; current stock is the sum of its signed measures, so the table is also the complete audit trail.

| `event_type` | Source | `quantity_change` (shelf) | `reserved_change` | `order_ref` |
| --- | --- | ---: | ---: | --- |
| `store_sale` | till sale line | −units | 0 | – |
| `supplier_delivery` | supplier delivery line | +units | 0 | – |
| `reservation` | line held at the supplying store | −units | +units | order |
| `transfer_out` | held units sent from the supplying store | 0 | −units | order |
| `transfer_in` | units arrive at the pickup store | 0 | +units | order |
| `collection` | collected at the pickup store | 0 | −units | order |
| `cancellation` | cancelled; units back on the shelf where they are | +units | −units | order |
| `checkout_blocked` | bag item no single store could supply at checkout (at the pickup store) | 0 | 0 | basket |

Every order event also carries `pickup_store_key`, a second, role-playing use of `dim_store` (where the customer collects), alongside `store_key` (where the stock changed). Between `transfer_out` and `transfer_in` the units are in no store, so store totals correctly exclude stock in transit.

The sign rules are enforced by the `ck_fact_signs` check constraint, and `ck_fact_order_context` requires `order_ref` and `pickup_store_key` together. `units` is always positive; for `checkout_blocked` it is the quantity in the bag that could not be supplied, and `order_ref` holds `basket <id>`. Indexes: `(product_key, store_key)` for stock totals, `date_key`, `event_type`, and a partial index on `order_ref`.

## 7. Reports
## 8. Reports

All in `dw`, as views, so they are always current:

| # | View | Question answered |
| --- | --- | --- |
| 1 | `rpt_current_stock_by_store` | What is on each shelf and held for collection, per store and product? Low-stock flag (≤ 2). |
| 2 | `rpt_checkout_blocked` | Which bag items did checkout block before payment (potential lost sales)? For which pickup store, how much stock was there in total at that moment, and why (sold out after it went in the bag, or stock split across stores)? |
| 3 | `rpt_daily_sales` | Units sold per day, store, channel and category (roll-up through `dim_date`): in-store till sales at the selling store, and online sales (paid items less cancellations) at the pickup store. |
| 3 | `rpt_product_sales` | The same sales per day, store, product and channel: best sellers for the owner, units sold next to each store's stock for store managers. |
| 4 | `rpt_open_reservations` | Which click-and-collect order lines are still open, where are they coming from, are they waiting to be sent / in transit / ready, is the whole order ready, and which are overdue (> 3 days, cancelled by `store_ops.cancel_overdue_orders`)? |
| 5 | `rpt_reconciliation` + `etl.v_data_quality` | Does the warehouse agree with the store system, and which source records were rejected? |

Reports 1–4 read the warehouse only. Report 5 deliberately compares the warehouse with Source 1.

## 8. Synthetic data

Created by `db/seed/01_reference_data.sql` and `02_business_history.sql`, through the sources' own operations so that every record passes through the ETL.

| Item | Content |
| --- | --- |
| Stores | Parramatta, Bondi Junction, Chatswood, Newtown, Penrith, each with its own store code in all three systems |
| Products | 18 items (P001–P018) in 9 categories, the same item number in every system, with valid EAN-13 barcodes; P019 (cat tunnel) catalogued in the store and supplier systems but deliberately left off the warehouse product list |
| Suppliers | 5 (`SUP-01` … `SUP-05`); supplier orders `PO-1001` … (opening stock) and `PO-1101` …, `PO-1201` … (restocks) |
| Postcodes | 20 Sydney postcodes with coordinates |
| History (7 days) | 90 opening-stock supplier delivery lines (in cartons) on 25 supplier orders, 5 restock supplier deliveries, 36 till sale lines on 28 receipts, 8 bags: 7 paid orders with 9 items (one overdue for collection, one 3-item order collected at the customer's chosen store with 2 items in transit from Chatswood) and 1 checkout blocked before payment because the 2 aquarium kits in the bag were at two different stores; 2 collections, 1 cancellation |
| Result | 155 staged source records → 146 fact rows + 9 skipped checkout items; 0 rejected; 90/90 store/product pairs reconcile |

Times are relative to the build day, so "last 7 days" and "overdue" are always realistic.

## 9. Design rationale

| Decision | Why |
| --- | --- |
| One event fact table instead of balance snapshots | Every report needs the same thing: stock changes over time. One history with signed measures gives current stock (sum), stock at any point (sum to an `event_id`), and a complete audit trail. |
| One item number in every system; different transaction IDs | The item number is how the business tells one product from another, so every system uses it. What really differs is how each system identifies its transactions: receipt number (in-store), order ID (online), supplier ID + supplier order number (supplier). The warehouse keeps that ID in `source_ref`, so every event traces back to its source transaction. Surrogate keys still keep the warehouse's joins independent of source identifiers. |
| Warehouse product list instead of a product mapping | With a shared item number there is nothing to map, but the warehouse should still only accept items a data steward has approved. A record for an item not on the list is rejected as "Unknown item" and loads once the item is added. |
| Store codes still mapped | The three systems still name stores differently (store number, delivery location, collection point), so an approved store-code mapping remains. |
| Reject-and-retry instead of guessing or failing | A guessed item or store corrupts stock silently; failing the business transaction would stop a till. Rejecting into staging keeps the source working, keeps the warehouse correct, and makes the gap visible until a person fixes it. |
| CDC + micro-batch ETL in the same transaction | Every sale, supplier delivery and order should be in the warehouse immediately, so the reports never miss an event. Running the full extract-transform-load inside the source transaction guarantees source and warehouse cannot diverge, with no ETL scheduler to run. |
| Medallion layers (bronze → silver → gold) | Bronze keeps the evidence exactly as the sources sent it, silver holds every conformance rule in one place, and gold is the only layer the business reads. A bad record stops in silver with a reason instead of reaching a report. |
| Staging in source format | Keeps the extracted evidence unchanged (cartons, UTC, source store codes, transaction IDs), so every transformation is visible and re-runnable. |
| Website number read live from the store system, not the warehouse | A data warehouse is for analysis. The number the website shows is operational and the store system already holds it, so the online store reads it there directly — as checkout does — and there is no copy to keep in step. Analytics never sits in the path of trading. |
| One pickup store per order; missing lines transferred in from the nearest store that has them | Click-and-collect means one pickup location for the customer. Taking a missing line from the next-nearest store and transferring it keeps the order together instead of failing it, which is how multi-store retailers fulfil click-and-collect. |
| Check real stock at checkout, before payment | Taking payment and then cancelling is a poor customer experience and costs refunds. Checking and locking real stock inside checkout means a paid order can always be fulfilled; stock that went between bag and checkout shows up as items blocked at checkout. |
| Block the whole checkout and let the customer edit the bag | The customer decides whether to buy the rest; nothing is charged for something that cannot be supplied. |
| Each item from one store | Keeps transfers simple (one shipment per item). |
| Views for reports | Always current, no rebuild job, easy to open in CloudBeaver. Volumes are small. |
| PostgreSQL only | The problem is relational and transactional. The Neo4j and ClickHouse containers in the compose file are not needed. |

## 10. Trade-offs and limitations

| Trade-off | Consequence | What a production system would do |
| --- | --- | --- |
| All five schemas in one database | Sources can call each other's functions and the ETL can run in the source transaction. Real systems would be separate databases. | Message/API integration between systems; log-based CDC (e.g. logical replication) into a separate warehouse database. |
| ETL inside the source transaction | Zero lag and no divergence, but every till sale also pays for an ETL pass. Measured at about 5 ms per pass (under 10 ms for a whole till sale) at this volume. | Asynchronous micro-batches every few seconds from a change log. |
| SCD type 1 dimensions | A price change rewrites history; `rpt_daily_sales` values sales at the current price. | SCD type 2 for product prices, or store the sale price on the fact. |
| Reports as views over the full fact | Simple and always current; cost grows with history. | Periodic snapshot fact for daily stock, partitioning by `date_key`, materialised views. |
| Each order item comes from one store | An item that only several stores together could supply (e.g. 2 beds, 1 at each of two stores) is blocked at checkout, reported with the reason "no single store had enough". | Split an item across several transfers. |
| A bag holds nothing | Stock can be sold between adding to the bag and checkout: a potential lost sale and a frustrated customer, though never a cancelled payment. | A short hold when the item goes in the bag, released if the customer does not check out. |
| The website reads the store system directly | Simple and always right in one database; across real systems it would put load on the store system. | A cached stock service updated by stock events. |
| Only stores holding an item are offered for pickup | A customer cannot choose a store that has none of the items, even if it is closer. | Offer every store and transfer everything in. |
| Overdue orders are cancelled by a job someone runs | `cancel_overdue_orders` is run by hand. | Run it on a schedule. |
| Transfers are instant to record | Dispatch and receive are explicit steps but have no courier, transit time or cost. | Transfer scheduling and transit-time estimates. |
| Store codes differ per system | Every new store needs an approved store-code mapping in three systems. | One store code shared by all systems, like the item number. |
| No returns, transfers between stores, stock adjustments | Not needed for the problem; out of scope. | Additional event types with their own sign rules. |
| Distance by postcode centre | Approximate; ties broken by collection point code. | Geocoded addresses, travel time. |

## 11. Where each part is implemented

| Part | Where |
| --- | --- |
| Solution architecture | Section 2 |
| Conceptual model | Section 3 |
| Logical model | Sections 4 (sources), 5 (ETL), 6 (warehouse) |
| Design rationale | Section 10 |
| Design trade-offs | Section 11 |
| Source databases and schemas | `workspace/db/02_store_ops.sql`, `03_supply.sql`, `04_online.sql` |
| Medallion layers | Bronze + silver: `workspace/db/06_etl.sql`; gold: `05_warehouse.sql`, `07_reports.sql` |
| Integrated data warehouse | `workspace/db/05_warehouse.sql` |
| SQL scripts: create, extract, transform, load, synthetic data | `01_schemas.sql`; `06_etl.sql` (extract → transform → validate → load); `seed/01_reference_data.sql`, `seed/02_business_history.sql` |
| Reports | `workspace/db/07_reports.sql` (5 reports) |
| Dashboard | `workspace/dashboard/` |
| End-to-end testing | `workspace/tests/check_demo.py` (92 checks), `check_dashboard.py` (31), `demo/video_demo_script.sql` |

### File map

```text
workspace/db/01_schemas.sql             5 schemas
workspace/db/02_store_ops.sql           Source 1 tables, sale trigger, store operations
workspace/db/03_supply.sql              Source 2 tables (suppliers, supplier orders), supplier delivery trigger, record_supplier_delivery
workspace/db/04_online.sql              Source 3 tables, live website stock, bag, checkout (stock check before payment), orders
workspace/db/05_warehouse.sql           gold: dimensions, fact, indexes
workspace/db/06_etl.sql                 bronze + silver: product list, store-code mapping, staging, CDC extract, v_transform, run_etl, data quality
workspace/db/07_reports.sql             gold: report views 1-5
workspace/db/seed/01_reference_data.sql master data, product list and approved store-code mapping
workspace/db/seed/02_business_history.sql  7 days of activity through the source systems
workspace/scripts/pethaven_db.py        shared settings and database helpers
workspace/scripts/build.py              rebuild pethaven_demo
workspace/scripts/demo.py               demo commands
workspace/dashboard/                    read-only dashboard (server, queries, static pages)
demo/video_demo_script.sql             end-to-end walkthrough, incl. dashboard (T1-T11)
workspace/tests/check_demo.py           92 behaviour checks on pethaven_check
workspace/tests/check_dashboard.py      31 dashboard API checks
```

## 12. Data dictionary

The identifiers and terms that matter most when reading the schemas, the reports and the dashboard.

| Term | Where | Meaning |
| --- | --- | --- |
| Item number | `store_ops.product.item_no`, `supply.item.item_no`, `online.product.item_no` | Identifies a product, e.g. `P001`. **The same in all three systems.** |
| `product_code` | `dw.dim_product.product_code` | **The item number**, unchanged. Named `product_code` in the warehouse; every report's `product_code` column is the item number. |
| `product_key` | `dw.dim_product.product_key` | Warehouse surrogate key for one item (integer, used only for joins). |
| Barcode | `store_ops.product.barcode` | EAN-13 printed on the pack and scanned at the till. An attribute of the item, not a key between systems. |
| GTIN-14, units per carton | `supply.item.gtin14`, `units_per_carton` | Carton barcode and pack size on the supplier side. Attributes; the ETL uses units per carton to convert cartons to units. |
| Receipt number | `store_ops.sale.sale_no` | In-store transaction ID (one till receipt). |
| Order ID | `online.web_order.order_no`; `store_ops.reservation.web_order_ref`; `dw.fact_stock_event.order_ref` | Online transaction ID (one paid click-and-collect order). |
| Supplier ID | `supply.supplier.supplier_id` | Identifies a supplier, e.g. `SUP-01`. |
| Supplier order number | `supply.supplier_delivery.supplier_order_no` | Supplier transaction ID; unique per supplier. |
| `source_ref` | staging tables, `dw.fact_stock_event` | Lineage: source system + transaction ID, e.g. `STORE:receipt 12 line 1`, `SUPPLY:supplier SUP-01 order PO-1001 line 1`, `STORE:order 5 line 2 held`, `ONLINE:checkout attempt 9 item P018`. Unique. |
| Store number / location code / collection point | `store_ops.store.store_no`, `supply.location.location_code`, `online.collection_point.cp_code` | Each system's own store code (`101`, `NSW-PARRA`, `CP-PARRAMATTA`). Mapped to the warehouse store code through `etl.store_xref`. |
| `store_code` | `dw.dim_store.store_code` | Warehouse store code, `S01` … `S05`. |
| Warehouse product list | `etl.item_list` | Items the warehouse accepts. Others are rejected as "Unknown item". |
| In store / reserved | `store_ops.store_stock` | Units on the shelf and free to sell / held for online orders. |
| Website number | `online.website_stock.available_quantity` | The one combined available quantity per item the website shows: the live shelf total of all five stores. |
| Bronze / silver / gold | `etl.stg_*` / `etl.v_transform` / `dw` | The medallion layers: raw captured records, validated and conformed rows, business-ready star schema and reports. |
