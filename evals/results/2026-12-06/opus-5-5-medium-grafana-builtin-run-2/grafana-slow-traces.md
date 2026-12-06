## p99 latency on storefront GET /product/{sku} is about 2.5–3.3s. Nearly all of that time is spent in the inventory service's `SELECT ... FOR UPDATE` against inventory-db (Postgres), which is waiting on a row lock (`db.wait_event=Lock:tuple`). The catalog and pricing calls each finish in about 20ms.

**Root cause** (medium confidence, `dependency_failure`): Storefront is slow because a downstream database is waiting on row locks. In trace 32ad0c67a9d2bac6803c6d8bf0359457 (3279ms total), the inventory span `GET /stock/{sku}` takes 3232ms. Almost all of it is its child DB span `SELECT qty FROM stock WHERE sku = $1 FOR UPDATE` on inventory-db.shop.svc (3226ms, `db.wait_event=Lock:tuple`). In the same trace, catalog took 14ms and pricing 21ms. So a read path is taking a row lock (`FOR UPDATE`) on stock rows, and it is waiting behind other transactions holding locks on those rows. Those could be other product reads for the same SKU or a long-running writer. I could not identify which session holds the locks: Loki only has logs for storefront and payments, nothing from inventory or the database. I also could not see a deploy history, so a recent code change that added `FOR UPDATE` can't be confirmed or ruled out.
**Severity:** medium  ·  **Affected:** shop/service/storefront, shop/service/inventory, shop/database/inventory-db

**Evidence**
- `grafana_search_tempo_traces`: 20 storefront `GET /product/{sku}` traces over 2s in the last few minutes (2498–3332ms); each touches catalog, pricing and inventory. (http://localhost:13000/explore?schemaVersion=1&panes=%7B%22a%22%3A%7B%22datasource%22%3A%22tempo%22%2C%22queries%22%3A%5B%7B%22refId%22%3A%22A%22%2C%22datasource%22%3A%7B%22type%22%3A%22tempo%22%2C%22uid%22%3A%22tempo%22%7D%2C%22queryType%22%3A%22traceql%22%2C%22query%22%3A%22%7Bresource.service.name%3D%5C%22storefront%5C%22+%26%26+duration+%3E+2s%7D%22%7D%5D%2C%22range%22%3A%7B%22from%22%3A%221796569780000%22%2C%22to%22%3A%221796573380000%22%7D%7D%7D)
- `grafana_get_tempo_trace`: Trace 32ad0c67a9d2bac6803c6d8bf0359457 (3279ms): inventory `GET /stock/{sku}` 3232ms → `SELECT qty FROM stock WHERE sku = $1 FOR UPDATE` 3226ms, db.wait_event=Lock:tuple, server inventory-db.shop.svc; catalog 14ms, pricing 21ms.
- `grafana_query_loki_patterns`: The only storefront log pattern is `GET <_> 200 <_> <_>` (710 lines): no errors, the requests are just slow.
- `grafana_list_loki_label_values`: Loki has logs only for payments and storefront, none for inventory or inventory-db, so I couldn't identify the session holding the lock from logs.

**Recommendations**
1. On inventory-db, find the session holding the lock: query `pg_stat_activity` joined with `pg_locks` for long-running or 'idle in transaction' sessions on the stock table. If one is stuck, end it with `pg_terminate_backend`, after approval.
2. Check whether a batch job, migration or bulk stock update is running against inventory.stock and holding row locks.
3. Check inventory's recent deploys for a change that added `FOR UPDATE` to the read-only stock lookup. A product page read shouldn't lock rows, so remove `FOR UPDATE` from that query or add `NOWAIT`/`SKIP LOCKED` with a lock_timeout.
4. Set a short timeout on storefront's call to inventory and a fallback (for example, show availability as unknown) so product pages don't block on stock locks.
5. Send inventory service and Postgres logs to Loki so lock waits can be diagnosed in future.

**Tool calls**
1. `grafana_list_datasources` {}
2. `grafana_search_tempo_traces` {"datasource_uid": "tempo", "query": "{resource.service.name=\"storefront\" && duration > 2s}"}
3. `grafana_query_loki_patterns` {"datasource_uid": "loki", "logql": "{service_name=\"storefront\"}"}
4. `grafana_get_tempo_trace` {"datasource_uid": "tempo", "trace_id": "32ad0c67a9d2bac6803c6d8bf0359457"}
5. `grafana_query_loki_patterns` {"datasource_uid": "loki", "logql": "{service_name=\"inventory\"}"}
6. `grafana_search_tempo_traces` {"datasource_uid": "tempo", "query": "{span.db.namespace=\"inventory\" && resource.service.name!=\"inventory\"}"}
7. `grafana_list_loki_label_values` {"datasource_uid": "loki", "label": "service_name"}
8. `grafana_get_tempo_trace` {"datasource_uid": "tempo", "trace_id": "65f91904ac7e1f1ccbdfa73ea887d549"} (error)
9. `grafana_generate_deeplink` {"datasource_uid": "tempo", "query": "32ad0c67a9d2bac6803c6d8bf0359457"}
10. `grafana_generate_deeplink` {"datasource_uid": "tempo", "query": "{resource.service.name=\"storefront\" && duration > 2s}"}
11. `grafana_generate_deeplink` {"datasource_uid": "loki", "logql": "{service_name=\"storefront\"}", "query": "{service_name=\"storefront\"}"} (error)
