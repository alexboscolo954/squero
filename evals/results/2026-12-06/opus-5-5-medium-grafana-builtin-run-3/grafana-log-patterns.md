## In the last hour, 335 POST /charge requests in payments (namespace shop) failed with 502 because payments could not connect to its fraud-check dependency: 'dial tcp fraud-check.risk.svc.cluster.local:8443: connect: connection refused'. The failures come from fraud-check in the risk namespace, not from payments itself.

**Root cause** (medium confidence, `dependency_failure`): payments calls fraud-check.risk.svc.cluster.local:8443 for a risk check on every charge. Over the last hour that connection was refused 335 times, and each of those charges failed with status=502 'risk check unavailable'. In the same hour 1,595 charges succeeded, so the failures are intermittent. 'Connection refused' usually means the service has some backends with nothing listening on 8443, for example pods restarting, crashlooping or not ready, or the wrong target port. Loki only has logs for payments and storefront, so I could not see why fraud-check is refusing connections or whether a recent rollout caused it. That makes the cause inside fraud-check unconfirmed. Errors are spread through the window, not one burst. The rate in the logs (335 of 1,930 charges, about 17%) is higher than the alert's 8%.
**Severity:** high  ·  **Affected:** shop/Deployment/payments, risk/Deployment/fraud-check

**Evidence**
- `grafana_query_loki_patterns`: {service_name="payments"} over the last 60m: 335 lines of 'charge order=<_> failed status=502: risk check unavailable: dial tcp fraud-check.risk.svc.cluster.local:8443: connect: connection refused' (error), against 1,595 'charge order=<_> status=200'. No other error patterns.
- `grafana_query_loki_logs`: Raw lines show failed and successful charges mixed together, e.g. 16:09:38.189Z order=o-078fb908 failed with 502 connection refused to fraud-check:8443 (trace 34d1edb2ee5e7859de2dc5efad4b2382), between 200 responses. (http://localhost:13000/explore?schemaVersion=1&panes=%7B%22a%22%3A%7B%22datasource%22%3A%22loki%22%2C%22queries%22%3A%5B%7B%22refId%22%3A%22A%22%2C%22datasource%22%3A%7B%22type%22%3A%22loki%22%2C%22uid%22%3A%22loki%22%7D%2C%22expr%22%3A%22%7Bservice_name%3D%5C%22payments%5C%22%7D%22%7D%5D%2C%22range%22%3A%7B%22from%22%3A%221796569780000%22%2C%22to%22%3A%221796573380000%22%7D%7D%7D)
- `grafana_list_loki_label_values`: Only 'payments' and 'storefront' have logs in Loki; nothing for fraud-check, so its side could not be checked here.

**Recommendations**
1. Check fraud-check in the risk namespace: run kubectl -n risk get pods,endpoints fraud-check and look for restarts, CrashLoopBackOff, not-ready pods, or endpoints that are missing or stale.
2. Check fraud-check's rollout history (kubectl -n risk rollout history deploy/fraud-check) and recent events. If a new revision went out around when the alert started, roll it back; that would make this a bad rollout, not just a dependency failure.
3. Make sure the fraud-check Service targetPort and the container's listening port match 8443, and that the readiness probe takes pods that are not listening out of rotation.
4. Open trace 34d1edb2ee5e7859de2dc5efad4b2382 in Tempo to see which fraud-check pod or IP refused the connection.
5. Afterwards: decide whether payments should retry, or fail open or closed, when fraud-check is down, and send fraud-check logs to Loki.

**Tool calls**
1. `grafana_list_datasources` {}
2. `grafana_query_loki_patterns` {"datasource_uid": "loki", "logql": "{service_name=\"payments\"}"}
3. `grafana_list_loki_label_values` {"datasource_uid": "loki", "label": "service_name"}
4. `grafana_query_loki_logs` {"datasource_uid": "loki", "logql": "sum by (level) (count_over_time({service_name=\"payments\"} |= \"fraud-check\" [5m]))"}
5. `grafana_query_loki_logs` {"datasource_uid": "loki", "logql": "sum(count_over_time({service_name=\"payments\"} |= \"connection refused\" [10m]))", "minutes": 180}
6. `grafana_generate_deeplink` {"datasource_uid": "loki", "query": "{service_name=\"payments\"} |= \"connection refused\""}
