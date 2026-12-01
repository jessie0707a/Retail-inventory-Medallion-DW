# PetHaven dashboard: start, use, verify

The dashboard is a local web app over the existing prototype database. It is the serving layer on top of the gold report views, built around three data use cases, and its menu is grouped by role: the owner's **Overview** (with potential lost sales and data quality), the store managers' **Store stock**, and the store staff's **Click & collect orders**. It is read-only: business events are made with `demo.py` or the source systems' SQL functions. Its specification is [Dashboard_Implementation_Spec.md](Dashboard_Implementation_Spec.md).

It is a localhost prototype: a standard-library Python HTTP server plus static HTML, CSS and JavaScript. It is not production hosting.

## 1. Start

Prerequisites: the containers are running (`docker compose up -d`) and `pethaven_demo` is built (`docker compose exec python python /workspace/scripts/build.py`). The dashboard never builds or rebuilds a database.

From the repository root:

```bash
docker compose -f docker-compose.yml -f workspace/dashboard/compose.dashboard.yml up -d dashboard
```

Open <http://localhost:8080>. The port is published on this computer only (`127.0.0.1`).

The overlay adds one service, `dashboard` (container `student-dashboard`), built from the project's `python/Dockerfile`. The root `docker-compose.yml`, `python/Dockerfile` and `python/requirements.txt` are unchanged, and the `python` container stays free for `build.py`, `demo.py` and the checks.

| Task | Command |
| --- | --- |
| Logs | `docker logs -f student-dashboard` |
| Restart after editing Python files | `docker restart student-dashboard` (static files need only a browser refresh) |
| Stop | `docker compose -f docker-compose.yml -f workspace/dashboard/compose.dashboard.yml stop dashboard` |
| Use the check database instead | set `DASHBOARD_DB: pethaven_check` in the overlay and recreate the service |

**If the page says "Database or server unavailable"** while the containers are running, they were probably started from a different folder, so they run as a different Compose project with its own network. Either stop that copy and start this repository's containers (README, Step 2), or attach the dashboard to the running copy's network:

```bash
docker network connect <other-folder>_default student-dashboard
```

Use `docker network ls` to find the network name (`<folder name>_default`).

Without Docker, from the repository root with Python 3.11 and `psycopg2-binary` installed:

```bash
PGHOST=localhost python workspace/dashboard/server.py --port 8080
```

## 2. What each page shows

| Page | Data use case (user, impact) | Business question | Main data |
| --- | --- | --- | --- |
| Overview (start page) | UC1 See the business impact (owner, high); Reports 3, 2 and 5 | How much did we sell in the last 7 days, which products sell best, what did blocked checkouts cost, is every record in the warehouse, and which store has a problem? Sales, potential lost sales, out of stock and data quality tiles; Needs attention; Best sellers; the Potential lost sales card with each blocked item and its source checkout record | `/api/overview` over `dw.rpt_daily_sales`, `rpt_product_sales`, `rpt_checkout_blocked`, `rpt_current_stock_by_store`, `rpt_open_reservations`, `rpt_reconciliation`, `etl.v_data_quality`; `/api/checkout/*` over `dw.rpt_checkout_blocked` + `online.checkout_attempt*` |
| Store stock | UC2 Spot low stock (store managers, medium); Report 1 | Which products is my store running low on, and how fast do they sell? Which events explain a number? | `dw.rpt_current_stock_by_store`, `dw.fact_stock_event` (event history), units sold per product in the last 7 days (stock and sales chart) |
| Click & collect orders | UC3 Prepare click & collect orders (store staff, low); Report 4 | Which orders must my store send, receive or hand over, and which are overdue? | `dw.rpt_open_reservations` |

**Reload** only reads the reports again. It never runs the ETL. Filters and selections are kept in the URL, so a reload or a shared link shows the same view.

## 3. Demonstration

The end-to-end walkthrough [demo/video_demo_script.sql](../demo/video_demo_script.sql) shows each data use case (UC1-UC3) first as a report query, then on the dashboard page that answers it (lines marked `DASHBOARD`).

To make your own business events while the dashboard is open, use `demo.py` (README, "In the terminal") and press **Reload**.

## 4. Verification (1 December 2026)

All runs used the isolated `pethaven_check` database; the dashboard checks never touch `pethaven_demo`.

| Check | Command | Result |
| --- | --- | --- |
| Business rules | `docker compose exec python python /workspace/tests/check_demo.py` | 92 / 92 PASS |
| Dashboard API | `docker compose exec python python /workspace/tests/check_dashboard.py` | 31 / 31 PASS |
| Overlay start-up | the command in section 1 | Container `student-dashboard` up on 127.0.0.1:8080; with the database on another network it showed the 503 "database unavailable" state until it was attached with `docker network connect` |

`check_dashboard.py` builds `pethaven_check`, starts the server in-process, makes business events with the source systems' own SQL functions (as `demo.py` does) and checks:

- stock, blocked items, reservations and overview tiles (including data quality) against their report views;
- that `/stock` ignores date parameters;
- parameter validation (400), missing records and unknown endpoints (404), and that any write request is refused (405);
- that a sale changes warehouse stock at once, that its event carries the receipt number, and that a supplier delivery's cartons are converted to units;
- that an item that sold out after it went in the bag is blocked, appears in Report 2 with its attempt and reason, and that its source record shows no order and an open bag;
- that the shared "data may be incomplete" warning appears when P019 is rejected and clears once it is added to the product list and the ETL runs;
- the Sydney business date and the history date filter;
- the 503 response when the database cannot be reached.

Browser checks (7 October) were done at 1440 × 900, 1280 px, 768 px and 375 px. At 375 px nothing wider than the screen exists outside the tab strip, which scrolls within its own container. Text colours were checked for contrast: the spec's `--text-muted` (#777168) measured 4.3:1 on the page background, so it was darkened to #6F695F (4.9:1). On 13 October the Demo actions panel and the Data & integration page were removed; the remaining pages were reloaded with no console errors. On 1 December the Website stock page was removed; the Overview, Store stock and Click & collect pages were reloaded in a headless browser with no script errors.

## 5. Limitations

- The checks are sequential. They do not prove isolation under concurrent checkouts; that relies on the existing row locks in `store_ops.find_stock` / `online.checkout` and would need independent sessions to demonstrate.
- Large lists are paged only where they can grow (event history). Report tables are small in this prototype and are filtered in the browser.
- No authentication: the server is read-only and published on 127.0.0.1 only.
- Not built (out of scope): CSV export and a visual concurrent-checkout demonstration.
- The combined stock shown for a blocked item in Report 2 is rebuilt from warehouse history; the source checkout record keeps the number the checkout saw.
