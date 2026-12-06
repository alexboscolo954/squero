## Payments (shop namespace) is returning 502s on POST /charge because it can't connect to its fraud-check dependency: fraud-check.risk.svc.cluster.local:8443 is refusing connections. In the last hour 335 charges failed this way and 1,595 succeeded, so the failures come and go rather than being a full outage.

**Root cause** (medium confidence, `dependency_failure`): Payments calls the risk/fraud-check service before each charge. Some of those calls fail with 'dial tcp fraud-check.risk.svc.cluster.local:8443: connect: connection refused', and payments turns each one into a 502 for the charge. That is the only error pattern in payments' logs over the last hour (335 lines). The other warnings (slow serializer around 60-80ms, pool stats) are not linked to the failures. 'Connection refused' means a fraud-check address was reached but nothing was listening on 8443. Likely causes are fraud-check pods restarting or not ready, a rollout under way, or a wrong service or targetPort. The failures being intermittent suggests some fraud-check endpoints are bad while others still work. I couldn't confirm which: fraud-check doesn't send logs to Loki (only payments and storefront do), and I had no cluster tools to look at the risk namespace. My metric (count_over_time) queries came back as raw log lines, so I also couldn't measure when the errors started.
**Severity:** high  ·  **Affected:** shop/Deployment/payments, risk/Service/fraud-check

**Evidence**
- `grafana_query_loki_patterns`: Payments log patterns for the last 60 minutes: 'charge order=<_> failed status=502: risk check unavailable: dial tcp fraud-check.risk.svc.cluster.local:8443: connect: connection refused' x335 (error) vs 'charge order=<_> status=200' x1595. These are the only error-level lines.
- `grafana_query_loki_logs`: Raw lines show successful charges (status=200, latency 31-140ms) mixed with 502 failures, e.g. order o-078fb908 at 16:09:38Z, trace_id 34d1edb2ee5e7859de2dc5efad4b2382, so the failures are intermittent. (http://localhost:13000/explore?schemaVersion=1&panes=%7B%22a%22%3A%7B%22datasource%22%3A%22loki%22%2C%22queries%22%3A%5B%7B%22refId%22%3A%22A%22%2C%22datasource%22%3A%7B%22type%22%3A%22loki%22%2C%22uid%22%3A%22loki%22%7D%2C%22expr%22%3A%22%7Bservice_name%3D%5C%22payments%5C%22%7D%22%7D%5D%2C%22range%22%3A%7B%22from%22%3A%221796569780000%22%2C%22to%22%3A%221796573380000%22%7D%7D%7D)
- `grafana_list_loki_label_values`: Only 'payments' and 'storefront' appear as service_name in Loki, so there are no fraud-check logs to check from Grafana.

**Recommendations**
1. In the risk namespace, run `kubectl get pods,endpoints -n risk -l app=fraud-check` (adjust the label if needed) and `kubectl describe svc fraud-check -n risk`. Look for restarting or NotReady pods, endpoints missing or not ready, and a targetPort that doesn't match port 8443 on the container.
2. Run `kubectl rollout history deploy/fraud-check -n risk` and read recent events. If a new revision started just before the errors began, roll it back. That would also make this a bad rollout rather than a plain dependency failure.
3. If one pod is bad (crashing, or not listening on 8443), find out why from `kubectl logs --previous` before restarting or replacing it.
4. Open trace 34d1edb2ee5e7859de2dc5efad4b2382 in Tempo to confirm where the failed call went.
5. Ask the payments owners whether risk-check failures should be retried (there is a smart-retry feature flag) or should fail open/closed, rather than going straight back to callers as 502s.
6. Send fraud-check logs to Loki so the next incident can be triaged from Grafana.

**Tool calls**
1. `grafana_list_datasources` {}
2. `grafana_query_loki_patterns` {"datasource_uid": "loki", "logql": "{service_name=\"payments\"}"}
3. `grafana_list_loki_label_values` {"datasource_uid": "loki", "label": "service_name"}
4. `grafana_query_loki_logs` {"datasource_uid": "loki", "logql": "sum(count_over_time({service_name=\"payments\"} |= \"fraud-check\" [5m]))"}
5. `grafana_query_loki_logs` {"datasource_uid": "loki", "logql": "sum by (detected_level) (count_over_time({service_name=\"payments\"} |= \"charge order\" [10m]))", "minutes": 120}
6. `grafana_generate_deeplink` {"datasource_uid": "loki", "query": "{service_name=\"payments\"} |= \"fraud-check\""}
