## GET /product/{sku} on storefront takes 2.5–3.3s because its call to inventory GET /stock/{sku} is waiting on a Postgres row lock. Inventory runs `SELECT qty FROM stock WHERE sku = $1 FOR UPDATE` on inventory-db.shop.svc, and that query sits on wait_event Lock:tuple for about 3.2s. Catalog and pricing respond in about 20ms.

**Root cause** (medium confidence, `dependency_failure`): Row-lock contention in the inventory Postgres database (inventory-db.shop.svc). In trace 32ad0c67a9d2bac6803c6d8bf0359457 the storefront span takes 3279ms. Of that, 3232ms is inventory GET /stock/{sku}, and nearly all of it (3226ms) is the 'SELECT stock' span: `SELECT qty FROM stock WHERE sku = $1 FOR UPDATE` with db.wait_event=Lock:tuple. Other transactions hold locks on the same stock rows, so this read waits behind them. The other calls are fast: pricing /quote 21ms, catalog /items 14ms. All 20 slow storefront traces have the same shape (storefront, inventory x2, pricing, catalog), and the logs show only HTTP 200s. So requests are slow, not failing. I opened only one trace in full, and I could not see which transaction holds the lock or whether a recent inventory change added the FOR UPDATE read. I did not check rollout history or Prometheus.
**Severity:** medium  ·  **Affected:** shop/Deployment/storefront, shop/Deployment/inventory, shop/StatefulSet/inventory-db

**Evidence**
- `grafana_search_tempo_traces`: 20 storefront GET /product/{sku} traces over 2s (2498–3332ms) between 16:04:44 and 16:05:12Z. Every one spans catalog:1, inventory:2, pricing:1, storefront:1. (http://localhost:13000/explore?schemaVersion=1&panes=%7B%22a%22%3A%7B%22datasource%22%3A%22tempo%22%2C%22queries%22%3A%5B%7B%22refId%22%3A%22A%22%2C%22datasource%22%3A%7B%22type%22%3A%22tempo%22%2C%22uid%22%3A%22tempo%22%7D%2C%22queryType%22%3A%22traceql%22%2C%22query%22%3A%22%7Bresource.service.name%3D%5C%22storefront%5C%22+%26%26+duration+%3E+2s%7D%22%7D%5D%2C%22range%22%3A%7B%22from%22%3A%221796569780000%22%2C%22to%22%3A%221796573380000%22%7D%7D%7D)
- `grafana_get_tempo_trace`: Trace 32ad0c67a9d2bac6803c6d8bf0359457: the 3279ms root is almost all inventory 'SELECT stock' at 3226ms (db.query.text 'SELECT qty FROM stock WHERE sku = $1 FOR UPDATE', db.wait_event 'Lock:tuple', server.address inventory-db.shop.svc). Pricing took 21ms and catalog 14ms.
- `grafana_query_loki_patterns`: The only log pattern for storefront and for inventory is 'GET <_> 200 <_> <_>' (710 lines each). No errors were logged, so the impact is latency only.

**Recommendations**
1. On inventory-db, find who holds the locks: query pg_stat_activity together with pg_locks for sessions on the stock table that are 'idle in transaction' or long-running. Kill only clearly stuck ones (pg_terminate_backend), after DBA approval.
2. Check whether a recent inventory deploy or batch job (for example a stock sync or reservation job) started holding row locks on stock for a long time. Roll it back or pause it if so.
3. Change the product-page stock read to a plain SELECT without FOR UPDATE, since it only displays the count. Or give it a short lock_timeout or use NOWAIT/SKIP LOCKED so storefront cannot be blocked by writers.
4. Confirm in Prometheus/Tempo that p99 for GET /product/{sku} drops below 2s once the contention is cleared.

**Tool calls**
1. `grafana_list_datasources` {}
2. `grafana_search_tempo_traces` {"datasource_uid": "tempo", "query": "{resource.service.name=\"storefront\" && duration > 2s}"}
3. `grafana_query_loki_patterns` {"datasource_uid": "loki", "logql": "{service_name=\"storefront\"}"}
4. `grafana_get_tempo_trace` {"datasource_uid": "tempo", "trace_id": "32ad0c67a9d2bac6803c6d8bf0359457"}
5. `grafana_query_loki_patterns` {"datasource_uid": "loki", "logql": "{service_name=\"inventory\"}"}
6. `grafana_generate_deeplink` {"datasource_uid": "tempo", "query": "32ad0c67a9d2bac6803c6d8bf0359457"}
7. `grafana_generate_deeplink` {"datasource_uid": "tempo", "query": "{resource.service.name=\"storefront\" && duration > 2s}"}
