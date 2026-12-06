## GET /product/{sku} on storefront is slow (about 2.5–3.3s) because almost all of the time goes to inventory's `SELECT ... FOR UPDATE` on inventory-db, which waits on a Postgres row lock (Lock:tuple). Catalog and pricing are fast, and no request errors.

**Root cause** (medium confidence, `dependency_failure`): Row-lock contention in the inventory Postgres database (inventory-db.shop.svc). In trace 32ad0c67a9d2bac6803c6d8bf0359457, the storefront request takes 3279ms. Of that, inventory GET /stock/{sku} takes 3232ms, and almost all of it is one DB span: `SELECT qty FROM stock WHERE sku = $1 FOR UPDATE`, 3226ms, db.wait_event=Lock:tuple. Catalog took 14ms and pricing 21ms. So a read-only product page takes an exclusive row lock (FOR UPDATE) on the stock row, and it waits behind other transactions that hold or queue for that same lock. I could not see what holds the lock: Loki only has generic access lines, and my search for other slow inventory DB spans was not filtered (it returned the same storefront traces). Every slow trace in the last hour (about 16:04:44–16:05:12) has the same shape. I had no deploy or rollout data, so I can't tell whether a recent change brought in the FOR UPDATE or the lock holder.
**Severity:** high  ·  **Affected:** shop/Deployment/storefront, shop/Deployment/inventory, shop/StatefulSet/inventory-db

**Evidence**
- `grafana_search_tempo_traces`: Query {resource.service.name="storefront" && duration > 2s}: 20 GET /product/{sku} traces from 16:04:44 to 16:05:12, 2498–3332ms each. Every one goes through catalog, pricing and inventory (2 spans). (http://localhost:13000/explore?schemaVersion=1&panes=%7B%22a%22%3A%7B%22datasource%22%3A%22tempo%22%2C%22queries%22%3A%5B%7B%22refId%22%3A%22A%22%2C%22datasource%22%3A%7B%22type%22%3A%22tempo%22%2C%22uid%22%3A%22tempo%22%7D%2C%22queryType%22%3A%22traceql%22%2C%22query%22%3A%22%7Bresource.service.name%3D%5C%22storefront%5C%22+%26%26+duration+%3E+2s%7D%22%7D%5D%2C%22range%22%3A%7B%22from%22%3A%221796569780000%22%2C%22to%22%3A%221796573380000%22%7D%7D%7D)
- `grafana_get_tempo_trace`: Trace 32ad0c67a9d2bac6803c6d8bf0359457: root 3279ms. Inventory GET /stock/{sku} 3232ms → SELECT stock 3226ms ('SELECT qty FROM stock WHERE sku = $1 FOR UPDATE', db.wait_event=Lock:tuple, server inventory-db.shop.svc). Pricing 21ms, catalog 14ms, no errors. (No link: asking for this trace's link returned the search link instead, so it is attached above.)
- `grafana_query_loki_patterns`: storefront and inventory logs each show only one pattern, 'GET <_> 200 <_> <_>' (710 lines). No errors: requests succeed but are slow.

**Recommendations**
1. On inventory-db, find the session holding the lock: run pg_stat_activity together with pg_locks (or pg_blocking_pids()), look for long-running or idle-in-transaction sessions on the stock table, and see which sku rows they lock.
2. If a stuck or runaway transaction (a batch job, migration or bulk stock update) holds the lock, stop it or cancel it with pg_cancel_backend / pg_terminate_backend, after approval.
3. Change the inventory read path for GET /stock/{sku} to a plain SELECT, not SELECT ... FOR UPDATE. A product-page read should not take a row lock. Keep FOR UPDATE only in the reserve/checkout path.
4. As a safeguard, set a lock_timeout or statement_timeout on inventory's read queries, and give storefront a timeout or fallback for the stock call so product pages degrade instead of hanging.
5. Check recent inventory deploys or jobs around 16:04 to see whether a change brought in the FOR UPDATE or the lock-holding workload. If it did, roll it back.

**Tool calls**
1. `grafana_list_datasources` {}
2. `grafana_search_tempo_traces` {"datasource_uid": "tempo", "query": "{resource.service.name=\"storefront\" && duration > 2s}"}
3. `grafana_query_loki_patterns` {"datasource_uid": "loki", "logql": "{service_name=\"storefront\"}"}
4. `grafana_get_tempo_trace` {"datasource_uid": "tempo", "trace_id": "32ad0c67a9d2bac6803c6d8bf0359457"}
5. `grafana_query_loki_patterns` {"datasource_uid": "loki", "logql": "{service_name=\"inventory\"}"}
6. `grafana_search_tempo_traces` {"datasource_uid": "tempo", "query": "{span.db.system=\"postgresql\" && span.db.namespace=\"inventory\" && duration > 1s && name != \"SELECT stock\"}"}
7. `grafana_generate_deeplink` {"datasource_uid": "tempo", "query": "32ad0c67a9d2bac6803c6d8bf0359457"}
8. `grafana_generate_deeplink` {"datasource_uid": "tempo", "query": "{resource.service.name=\"storefront\" && duration > 2s}"}
9. `grafana_generate_deeplink` {"datasource_uid": "tempo", "query": "32ad0c67a9d2bac6803c6d8bf0359457"}
