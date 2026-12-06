## Checkout returns 503s because of a config change. At 20:28:29Z oncall@example.com deployed revision checkout-00002-kz8, which cut the inventory call timeout from 2000 ms to 1 ms. Every inventory lookup now fails during the TLS handshake and checkout answers 503.

**Root cause** (high confidence, `bad_rollout`): oncall@example.com ran ReplaceService (gcloud) on checkout at 2026-12-06T20:28:29Z, creating revision checkout-00002-kz8. The previous revision, checkout-00001-lsk, logged at startup 'checkout listening, inventory timeout 2000 ms'. The new revision logs timeout_ms=1 on every error: 'inventory lookup failed after 1 ms: URLError: <urlopen error _ssl.c:994: The handshake operation timed out>'. A TLS handshake to inventory can't finish in 1 ms, so every lookup times out and checkout returns 503 in about 7–12 ms. The 2000 ms value worked before and 1 ms looks like a typo or unit mistake, possibly seconds vs ms. I did not open the exact env var or flag in the truncated audit request body, and I did not pull 5xx-rate metrics to show the before/after split.
**Severity:** critical  ·  **Affected:** shop-prod-4f2a/CloudRunService/checkout

**Evidence**
- `gcp_list_log_entries`: Audit activity: oncall@example.com called google.cloud.run.v1.Services.ReplaceService on services/checkout at 2026-12-06T20:28:29Z. Revision checkout-00002-kz8 became Ready at 20:28:32Z.
- `gcp_list_log_entries`: Previous revision checkout-00001-lsk stdout at 20:22:41Z: 'checkout listening, inventory timeout 2000 ms' (timeout_ms=2000).
- `gcp_list_log_entries`: Revision checkout-00002-kz8 logs an ERROR every few seconds from 20:38:45Z to 20:39:22Z: 'inventory lookup failed after 1 ms: URLError: ... The handshake operation timed out', timeout_ms=1, upstream=inventory.
- `gcp_list_log_entries`: Request logs for checkout-00002-kz8: GET / returns status 503 with latency of about 0.007–0.012 s, matching the failed inventory lookups.

**Recommendations**
1. Send 100% of traffic back to the last good revision now: gcloud run services update-traffic checkout --region us-central1 --to-revisions checkout-00001-lsk=100.
2. Check that the 5xx rate drops on run.googleapis.com/request_count, grouped by response_code_class.
3. Fix the inventory timeout setting in the checkout config (env var or flag) back to about 2000 ms. Check for a seconds-vs-milliseconds mix-up, then redeploy.
4. Ask oncall@example.com why the timeout was changed. Add validation or a lower bound for the timeout setting, and use a canary or gradual rollout for checkout.

**Tool calls**
1. `gcp_list_log_entries` {"filter": "severity>=ERROR AND resource.labels.service_name=\"checkout\"", "limit": 20}
2. `gcp_list_log_entries` {"filter": "log_id(\"cloudaudit.googleapis.com/activity\")", "minutes": 240, "limit": 20}
3. `read_more` {"result_id": "r595a53", "grep": "cloudaudit"}
4. `gcp_list_log_entries` {"filter": "resource.labels.revision_name=\"checkout-00001\" OR (log_id(\"run.googleapis.com/stdout\") AND \"timeout_ms\" AND NOT resource.labels.revision_name=\"checkout-00002-kz8\")", "limit": 10}
5. `read_more` {"result_id": "r595a53", "grep": "TIMEOUT"}
6. `read_more` {"result_id": "r595a53", "grep": "00001-"}
