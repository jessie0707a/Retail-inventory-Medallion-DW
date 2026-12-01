# PetHaven dashboard: specification

Version 4.0 · 1 December 2026
Status: describes the running dashboard. Version 4.0 (1 December) removed the Website stock page and the refresh tiles, because the website now reads stock live from the store system; a Data quality tile took their place on the Overview, and the use cases were renumbered UC1–UC3. Version 3.0 (15 October) reorganised the data use cases so that each role sees only the information it acts on (section 1). Version 3.1 (16 October) removed most explanatory text from the pages, because titles, column names and labels already say what each part shows; the definitions are in section 2 and in the report. Version 3.2 (16 October) brought the data sources, time ranges, links and check counts in this document into line with the code: lost sales now use the same 7 Sydney calendar days as sales, and the Ready to collect tile filters whole ready orders. How to start and check it is in [dashboard_runbook.md](dashboard_runbook.md).

Version 1.0 (6 October) also had an Integration & Quality page and a business demo panel that wrote to the database. Both were removed on 13 October: the dashboard became read-only, and the end-to-end demonstration moved to the walkthrough script ([demo/video_demo_script.sql](../demo/video_demo_script.sql)). The version 1.0 text is in the Git history.

## 1. Purpose and scope

The dashboard is the business-facing output of the prototype. It answers three data use cases, ordered by impact:

| Use case | User | Impact | Question | Page |
| --- | --- | --- | --- | --- |
| UC1 See the business impact | Owner (final decision-maker) | High | In the last 7 days, how much did we sell in store and online, which products sell best and how fast, and how many sales did we lose at checkout, and why? | Overview, with Potential lost sales as its detail |
| UC2 Spot low stock | Store managers | Medium | Which products is my store running low on? | Store stock |
| UC3 Prepare click & collect orders | Store staff | Low | Which orders must I send, receive or hand over, and which are overdue? | Click & collect orders |

Each role sees only what it acts on. The owner's page (Overview, with its Potential lost sales card) shows the whole business: which products sell, what was lost, whether the data is complete, and which store has a problem, without listing shelves or orders. Shelf detail belongs to the store managers' page, and open orders to the store staff's page.

The dashboard only reads. It never records a sale or runs the ETL. Business events are made through the source systems' own functions (`demo.py`, or SQL in CloudBeaver).

It is a prototype with synthetic data, not an online shop, payment service or production monitoring tool.

### 1.1 Sources

- [Architecture and data model](Architecture_and_Data_Model.md).
- [Report view definitions](../workspace/db/07_reports.sql). The SQL is the authority for fields and calculations.

### 1.2 What the dashboard demonstrates

| Capability | Where on the dashboard | Techniques |
| --- | --- | --- |
| Reports per data use case | Overview and Potential lost sales (Report 3, Report 2), Store stock (Report 1, with units sold per product by Report 3's rule), Click & collect orders (Report 4) | Fact and dimension joins |
| Integrated warehouse in use | Every page reads the gold `dw` report views; event history reads `dw.fact_stock_event` | Star schema; lineage through `source_ref` back to bronze |
| Data quality | Data quality tile on the Overview (Report 5), and a shared banner when the ETL rejected records or the warehouse disagrees with the store system | Silver-layer validation and reconciliation |
| End-to-end test | Walkthrough script, sections 5 and 7 | Operational events followed by analysis |

## 2. Business meaning that must stay correct

| Term | Meaning on screen |
| --- | --- |
| Available | `in_store_quantity`: shelf stock free to sell. Reserved units have already left the shelf, so never subtract them again. |
| Reserved | Units held at a store for a click & collect order. Units in transit between stores are in no store. |
| On hand | Available + reserved at one store. |
| Website shows | `online.website_stock.available_quantity`: the live shelf total of all five stores, read from the store system. |
| Low stock | 2 or fewer units on one store's shelf. A fixed prototype rule, not a reorder point. |
| Blocked item | One item in one checkout attempt that no single store could supply. Found before payment, so nothing was charged. It is a potential lost sale, not a confirmed one. |
| Paid | A successful checkout. No card payment is modelled. |
| Overdue | A click & collect order whose items have all been at the pickup store for more than 3 days without being collected. The 3 days start when the last item is ready, so a late transfer never makes an order overdue. |

Further rules:

1. Adding to the bag uses the live website number and holds nothing.
2. Each order item must come from one store; different items can come from different stores.
3. There are two reasons for a blocked item: it sold out after it went in the bag, or there was enough stock in total but no single store had the whole quantity.
4. Current stock has no date filter. Date filters apply only to history: events, checkout attempts, sales.
5. Show Sydney time (`Australia/Sydney`, with daylight saving).

## 3. Visual direction

The two reference images set the style and colours, not the content.

- [Reference 01: layout](dashboard-reference/reference-01-layout.png): sidebar, white cards, thin borders, clear tables, generous spacing.
- [Reference 02: palette](dashboard-reference/reference-02-palette.png): warm grey surfaces, muted terracotta, calm type.

![Reference 01: dashboard layout](dashboard-reference/reference-01-layout.png)

![Reference 02: warm grey and orange palette](dashboard-reference/reference-02-palette.png)

### 3.1 Colour tokens

```css
:root {
  --page-bg: #F3F2EF;
  --sidebar-bg: #FAF9F7;
  --surface: #FFFFFF;
  --surface-subtle: #F7F5F2;
  --border: #E4E0DA;
  --text: #242320;
  --text-secondary: #66615A;
  --text-muted: #6F695F;
  --accent: #C7773E;
  --accent-hover: #AD6030;
  --accent-soft: #F7E8DA;
  --accent-text: #84441F;
  --primary-action: #282622;
  --primary-action-text: #FFFFFF;
  --success: #35634C;
  --success-bg: #EAF2EC;
  --warning: #805817;
  --warning-bg: #FAF0D9;
  --danger: #A13E36;
  --danger-bg: #F8EAE7;
  --focus: #84441F;
}
```

`--text-muted` was darkened from the original #777168 to #6F695F to reach 4.9:1 contrast on the page background.

- Terracotta marks the active page and selected data. Not every number is orange.
- Error, warning and success use text as well as colour.
- No gradients, glass effects, neon colours or heavy shadows.

### 3.2 Type, spacing and screen sizes

- Font `Inter, "Segoe UI", system-ui, sans-serif`, with no external font request.
- Page title 28 to 30 px; section title 16 to 18 px; body and tables 14 px. Tabular numbers, right-aligned in tables.
- Sidebar 224 to 240 px; card radius 14 px; inputs and buttons 8 px.
- At 768 px and below the sidebar becomes a drawer and content is one column. At 375 px nothing is wider than the screen except wide tables, which scroll inside their own box.

## 4. Layout and shared behaviour

Navigation, in this order: **Overview**, **Store stock**, **Click & collect orders**. The sidebar groups them by role: Owner, Store managers, Store staff. Potential lost sales is a card on the Overview, not a page of its own. Sidebar brand **PetHaven**, subtitle **Inventory data solution**.

Top bar: page name, the time the reports were read ("Updated 1:24 am"), and a **Reload** button. Reload only reads the reports again; it never runs the ETL.

Little explanatory text. Pages have no subtitle, and a card has no subtitle or footnote when its title, column names and labels already say what it shows. Products and stores are shown by name; product and store codes are not shown, although the product search still accepts a code. Definitions belong in section 2 and in the report, not on screen.

When the ETL has rejected records or the warehouse disagrees with the store system, a yellow banner appears on every page: "Some records are missing from the reports", with the counts. It clears once the records load.

Filters and selections are kept in the URL, so a reload or a shared link shows the same view. Filters belong to the section they affect; there is no global date or store picker.

## 5. Overview (UC1, owner)

The version 2.0 Overview stays; only the parts that belong to other roles are replaced. Sales, best sellers, potential lost sales and the blocked checkouts in Needs attention cover the last 7 days, counted as Sydney calendar days (today and the six days before); the labels do not repeat "(7 days)". Out of stock, data quality and overdue orders are current. The Potential lost sales card lists all history (section 7.1).

Data: `dw.rpt_daily_sales` per channel and `dw.rpt_product_sales` per product (best sellers), `dw.rpt_checkout_blocked` with each item's value at `dim_product.unit_price`, `dw.rpt_current_stock_by_store` and `dw.rpt_open_reservations` for the store summary, and `dw.rpt_reconciliation` with `etl.v_data_quality` for data quality.

### 5.1 Headline tiles

Four tiles in one row; the first three link to their detail:

| Tile | Shows | Links to |
| --- | --- | --- |
| Sales | Sales value; in-store and online value underneath | Store stock |
| Potential lost sales | Lost value; share of online demand lost underneath | Potential lost sales card |
| Out of stock | Empty shelves, and in how many stores | Store stock, low stock only |
| Data quality | "All loaded", or how many issues; store-product pairs that reconcile (and rows rejected by the ETL) underneath | – |

The Click & collect tile is removed; open orders are the store staff's page (UC3). The Units sold tile was removed in version 3.1: Best sellers shows units per product.

**Share of online demand lost** = units blocked at checkout ÷ (units sold online + units blocked at checkout). Blocks only happen online, so the denominator is online demand, not all sales. Example from the sample data: 2 ÷ (16 + 2) = 11%. Sales value and lost value use the current shelf price.

### 5.2 Best sellers

Takes the place of "Out of stock and running low".

- The top 8 products by units sold, ranked by units.
- One horizontal bar per product, split into in-store and online in two colours, with a legend.
- Units sold and sales value at the end of each bar.
- A best seller with an empty shelf is marked in red under its name: "out of stock in 3 of 5 stores" (from `dw.rpt_current_stock_by_store`, 0 available), linking to Store stock filtered to that product. This is the only stock detail on the owner's page: a best seller that cannot be bought is a decision for the owner, while an empty shelf of a slow seller is store work. Low stock (1 to 2 units) is not marked.
- A link to Store stock, where every product's stock and 7-day sales are shown.

Example from the sample data: Aquarium Starter Kit 40L (P018, 4th best seller) is out of stock in 3 of 5 stores; Cat Scratching Post 80cm and Orthopaedic Dog Bed Large in 1 each.

### Layout

Below the tiles, two equal columns that end on one line: **Needs attention** with **Potential lost sales** under it on the left, **Best sellers** on the right. One column on narrow screens. A selected checkout (section 7.1) opens full width below.

### 5.3 Needs attention

Lets the owner see at a glance which store has a problem, without listing shelves or orders. The detail stays on the store managers' and store staff's pages.

- **System**: records missing from the reports (shown only when the ETL rejected records or the warehouse disagrees with the store system).
- **Stores**: one line per store that has a problem, counting only:
  - checkouts blocked for that pickup store (a lost sale);
  - products out of stock on that store's shelf (0 available);
  - click & collect orders overdue at that store (ready for more than 3 days and not collected).

  Each count links to the page that shows it, filtered to the store: Potential lost sales, Store stock, or Click & collect orders.
- Low stock (1 to 2 units) and orders in transit are not listed: they are normal store work, shown on Store stock and Click & collect orders.
- When nothing needs attention it says "All stores are running normally".

Example from the sample data: Parramatta (2 products out of stock, 1 order overdue), Bondi (1 checkout blocked, 1 product out of stock), Chatswood (2 products out of stock).

### 5.4 Removed

"Out of stock and running low" (replaced by Best sellers, which mark only the best sellers that are out of stock) and "Latest potential lost sales" (the Potential lost sales tile and Needs attention already link to the detail). There is no profit figure (no cost prices), no returns figure (returns are not recorded), and no daily trend of sales and lost sales (a possible extension; the sample data has blocked checkouts on one day only).

## 6. Store stock (UC2, store managers)

Data: `dw.rpt_current_stock_by_store`, `dw.rpt_product_sales` for units sold in the last 7 days, and `dw.fact_stock_event` for the event history.

One view, no tabs. A manager looks at one store, so the store filter comes first; all stores stay available for comparison.

- Filters: store, category, product, **Low stock only**. They apply to the table. The chart follows all of them except the product search, so it stays a list to pick a product from.
- **Stock left and units sold** (with the store's name in front when one store is selected): a horizontal bar chart, one product per row, so the manager sees which products sell and which are running out in one place. The top bar is the stock (available and reserved, stacked); the bar under it is the units sold in the last 7 days. Products with the least available stock come first, and among equal stock the one that sold more. When the sold bar is longer than the stock bar, the product sold more last week than is left. The 10 with least stock are shown, with "Show all". With all stores selected the numbers are added up across stores. Selecting a product puts its name in the product search and switches the table to **By product**, so the table shows that product at each store; selecting it again clears the search.
- Units sold follow Report 3's rule per product: in-store till sales at that store, plus online order items less cancellations at the pickup store.

  Example from the sample data, Bondi: Aquarium Starter Kit 40L 0 available and 1 sold; Orthopaedic Dog Bed Large 1 available and 2 sold; Cat Scratching Post 80cm 3 available and 4 sold.

- One store selected: a single table titled with the store's name, one row per product in product-code order. Columns: Product, Category, Available, Reserved, On hand, Stock status, Last event.
- All stores: a **View** switch picks how the table is grouped. **By store** (default) gives one block per store, with how many of its products are low or out of stock, and one row per product (Product, Category, Available, Reserved, On hand, Stock status). **By product** gives one block per product with its category and total available across stores, one row per store (Store, Available, Reserved, On hand, Stock status).
- Status labels: Out of stock (0), Low stock (1 to 2), Available.
- Selecting a row in the table opens a **stock movements** drawer on the right for that product at that store. Its header gives the product, the store and the current balance ("Chatswood · 73 on shelf · 0 held"). Below, every warehouse stock event for that product and store, newest first, 20 at a time with "Show more", one line each:
  - when, and what happened in plain words: "Delivery from Pawfect Foods", "Sold in store", "Held for online order 5", "Sent to Bondi for online order 5", "Received from Chatswood for online order 5", "Collected by customer, order 2", "Order 4 cancelled, back on shelf", "Checkout blocked, 3 units wanted";
  - the source document underneath where there is one: the supplier order number ("PO-3001") or the till receipt ("Receipt 8"), so a manager can find the paperwork; internal codes such as `SUP-01` or line numbers are not shown;
  - the change on the right: "+20", "−2", "−4 shelf, +4 held", or "nothing moved" for a blocked checkout, which is a recorded outcome, not stock used.

  The drawer closes with ✕, Escape or a click outside it.

The **Sales** tab of version 2.0 (units sold per day by store, channel and category) is removed. It could not say which product sold, and a daily total does not tell a manager what to reorder; the chart above does.

## 7. Potential lost sales (UC1 detail, owner) and Click & collect orders (UC3, store staff)

These were two tabs of one page in version 2.0. They serve different roles, so they were separated: Potential lost sales is now a card on the Overview, and Click & collect orders is its own page.

### 7.1 Potential lost sales (`dw.rpt_checkout_blocked`)

The detail behind the Overview's lost-sales tile.

A card on the Overview, kept short for the owner:

- Three columns: **Product** (with the units wanted, the pickup store and when underneath), **Why** (with the stores' combined stock at that moment underneath), and **Value**.
- Reason labels: "Sold out after it went in the bag" and "No single store had enough".
- Newest first, the latest 5 shown, with "Show all" when there are more. All history, so the blocked checkout in the sample data is visible. No subtitle or footer: the Overview tile already gives the total.
- No filter bar. A store's "checkout blocked" link in Needs attention shows only that pickup store's items, with "Pickup at Bondi only." under the title and an **All stores** button to go back.
- Selecting a row opens the **Source checkout record** from the online store: outcome, bag, pickup store, and for each item the quantity requested, the combined stock the checkout saw ("In stock when checked"), the result and the supplying collection point.

### 7.2 Click & collect orders (`dw.rpt_open_reservations`)

For the staff at one store's click & collect counter.

- **My store** filter: lines this store must send (it is the source store) and orders collected here (it is the pickup store).
- Count tiles in working order: Overdue, To send, In transit, Ready to collect. Overdue and Ready to collect count whole orders; To send and In transit count item lines, because one order can take items from several stores. Each value carries its unit ("1 order", "2 items"). "Ready" comes from the report's `order_ready` and is not recalculated from the visible rows. Selecting a tile filters the tables: Overdue and Ready to collect keep whole orders with all their lines, while To send and In transit keep the matching item lines (the same as the Status filter).
- One table per pickup store, orders sorted by urgency, overdue first. Columns: Order, Ordered (when the customer paid and the items were held), Product, Units, Source store, Status (Waiting to be sent, In transit, Ready for collection). Order and Ordered are shown once per order, beside all its lines.
- Status belongs to each item line. Overdue is the only status of the whole order, so an overdue order has a red **Overdue** tag under its number; other orders have no tag.
- With a store selected, a second table lists the lines it must send for orders collected at other stores, with Pickup store in place of Source store.
- Orders are identified by order number; no customer names are stored.

## 8. API

All endpoints are `GET` and return JSON. Any other method returns 405 ("The dashboard is read-only").

| Endpoint | Returns |
| --- | --- |
| `/api/health` | Database available, database name, server time |
| `/api/status` | The data quality summary for the banner |
| `/api/overview` | Overview tiles and lists |
| `/api/stock` | Current stock per store and product, with units sold in the last 7 days |
| `/api/stock/events` | Stock events for one product at one store, paged, with the supplier name, the source document number and, for a transfer, the store it came from |
| `/api/checkout/blocked` | Blocked items with stable event and attempt identifiers |
| `/api/checkout/attempts/{id}` | One source checkout attempt and its items |
| `/api/reservations` | Open click & collect order lines |

Responses use one envelope: `data`, plus `meta` with the read time, time zone, database, scope, the views read, and warnings. Big integer IDs are sent as strings. Bad parameters return 400, missing records 404, and an unreachable database 503 with a readable message and no stack trace.

## 9. Data rules for the code

- One database connection per request, closed after it. Read-only transactions.
- One report deliberately mixes sources: `rpt_reconciliation` compares the live store system with the warehouse. The source checkout record reads the online store directly, and the stock movements drawer reads supplier names from the supplier system (`supply.supplier`), which has no warehouse dimension. Label these honestly.
- Only whitelisted sort columns and filters reach SQL; parameters are always bound.

## 10. Files and setup

```text
workspace/dashboard/
  server.py              local HTTP server, routing, error handling
  queries.py             read-only queries over the report views
  serialization.py       timestamps, IDs, intervals, JSON
  static/                index.html, styles.css, app.js, api.js, components/ui.js, pages/*.js
  compose.dashboard.yml  optional overlay that runs the dashboard on 127.0.0.1:8080
workspace/tests/check_dashboard.py   API checks on pethaven_check
```

The overlay adds one service, `dashboard`, built from the project's `python/Dockerfile`. `docker-compose.yml`, `python/Dockerfile` and `python/requirements.txt` are unchanged, and the `python` container stays free for `build.py`, `demo.py` and the checks. The server never builds or rebuilds a database.

Static files are served only from `static/`; there are no directory listings and no credentials in the browser code.

## 11. Empty and error states

| Situation | What the page shows |
| --- | --- |
| Every record loaded and reconciled | "All loaded" on the Data quality tile |
| No blocked items | "No checkout has been blocked", or for one pickup store "No blocked items for this pickup store" and All stores |
| No open orders | "No open orders"; for a selected store, "No open orders are collected at this store." |
| Database unavailable | An error panel with Retry; no zero-filled tables or mock data |

Tables, headings and form labels are semantic HTML. Everything works by keyboard, nothing depends on hover, and colour is never the only signal.

## 12. Checks

`check_dashboard.py` builds `pethaven_check`, starts the server in-process, makes business events with the source systems' own SQL functions and checks (31 checks, all PASS on 1 December 2026):

- stock, blocked items, reservations and overview tiles (including data quality) against their report views;
- that current stock ignores date parameters;
- 400 for bad parameters, 404 for missing records and endpoints, 405 for any write request;
- that a sale changes warehouse stock at once, carries its receipt number, and that cartons become units;
- that an item that sold out after it went in the bag is blocked, appears with its attempt and reason, and its source record shows no order and an open bag;
- that the data quality banner appears when P019 is rejected and clears once it is added and loaded;
- Sydney business dates and the history date filter;
- the 503 response when the database cannot be reached.

The business rules underneath are covered by `check_demo.py` (92 checks), all PASS in the same run. Browser checks were done at 1440, 1280, 768 and 375 px wide.
