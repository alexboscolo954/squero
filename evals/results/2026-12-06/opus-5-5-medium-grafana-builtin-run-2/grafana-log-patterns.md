## About 1 in 6 POST /charge requests in shop/payments fail with a 502 because the fraud-check risk service refuses connections (dial tcp fraud-check.risk.svc.cluster.local:8443: connection refused). Payments itself is healthy, and most charges still succeed. I couldn't check fraud-check directly because it has no logs in Loki.

**Root cause** (medium confidence, `dependency_failure`): The fraud-check service (fraud-check.risk.svc.cluster.local:8443) in the risk namespace is refusing TCP connections from payments. When payments can't run the risk check, it fails the charge with status 502. Over the last hour Loki grouped 335 charge lines into the 'charge order=<_> failed status=502: risk check unavailable: dial tcp fraud-check.risk.svc.cluster.local:8443: connect: connection refused' pattern, against 1595 in the status=200 pattern. That is about 17% of charges, and the errors are mixed in with successful charges. 'Connection refused' rather than a timeout means nothing is listening on that port behind the service: the pods are down or restarting, there are no endpoints, or the port is wrong. This is an inference. Loki only has logs from payments and storefront, so I had nothing from fraud-check to confirm its state or any rollout. I also didn't see a payments rollout. The rest of payments' log patterns (slow serializer, pool stats, feature flag) are normal background, not the failure.
**Severity:** high  ·  **Affected:** shop/Deployment/payments, risk/Service/fraud-check

**Evidence**
- `grafana_query_loki_patterns`: Over the last 60 minutes of {service_name="payments"}, Loki grouped 335 error lines into the 'charge order=<_> failed status=502: risk check unavailable: dial tcp fraud-check.risk.svc.cluster.local:8443: connect: connection refused' pattern, against 1595 in the 'charge order=<_> status=200' pattern. No other error pattern appeared. (http://localhost:13000/explore?schemaVersion=1&panes=%7B%22a%22%3A%7B%22datasource%22%3A%22loki%22%2C%22queries%22%3A%5B%7B%22refId%22%3A%22A%22%2C%22datasource%22%3A%7B%22type%22%3A%22loki%22%2C%22uid%22%3A%22loki%22%7D%2C%22expr%22%3A%22%7Bservice_name%3D%5C%22payments%5C%22%7D%22%7D%5D%2C%22range%22%3A%7B%22from%22%3A%221796569780000%22%2C%22to%22%3A%221796573380000%22%7D%7D%7D)
- `grafana_query_loki_logs`: Raw payments logs (namespace shop) show the failure still happening at 2026-12-06T16:09:38Z: 'charge order=o-078fb908 failed status=502: risk check unavailable ... connection refused' (trace_id 34d1edb2ee5e7859de2dc5efad4b2382), between successful status=200 charges. My filtered and count queries came back as these same unfiltered lines, so I don't have an error count over time.
- `grafana_list_loki_label_values`: Only 'payments' and 'storefront' appear as service_name in Loki. fraud-check has no logs there, so I couldn't check its own health from Loki.

**Recommendations**
1. Check the fraud-check workload in the risk namespace: run kubectl -n risk get pods,endpoints svc/fraud-check and look for CrashLoopBackOff, 0 ready pods, missing endpoints, or a targetPort that doesn't match 8443.
2. Check fraud-check's rollout history (kubectl -n risk rollout history deploy/fraud-check) and recent events. If a new revision went out shortly before the alert, roll it back. That would make this a bad rollout rather than a plain dependency failure.
3. Open trace 34d1edb2ee5e7859de2dc5efad4b2382 in Tempo to confirm where the failing request goes.
4. If fraud-check needs time to recover, page the risk team. Consider a degraded mode for payments (queue for review, or fail-open within policy) instead of returning 502 to customers.
5. Once fraud-check is fixed, confirm the 502 pattern drops to zero in payments logs and the alert clears.

**Tool calls**
1. `grafana_list_datasources` {}
2. `grafana_query_loki_patterns` {"datasource_uid": "loki", "logql": "{service_name=\"payments\"}"}
3. `grafana_list_loki_label_values` {"datasource_uid": "loki", "label": "service_name"}
4. `grafana_query_loki_logs` {"datasource_uid": "loki", "logql": "sum by (level) (count_over_time({service_name=\"payments\"} |= \"fraud-check\" [5m]))"}
5. `grafana_query_loki_logs` {"datasource_uid": "loki", "logql": "sum(count_over_time({service_name=\"payments\"} |= \"connection refused\" [5m]))"}
6. `grafana_query_loki_logs` {"datasource_uid": "loki", "logql": "{service_name=\"payments\"} |= \"fraud-check\" != \"connection refused\"", "limit": 10}
7. `grafana_generate_deeplink` {"datasource_uid": "loki", "query": "{service_name=\"payments\"} |= \"connection refused\""}
