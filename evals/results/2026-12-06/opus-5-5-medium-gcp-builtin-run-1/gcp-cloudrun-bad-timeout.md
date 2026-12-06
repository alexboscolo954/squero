## Most checkout requests are failing with 503 because of a config change. At 20:28:29Z oncall@example.com deployed revision checkout-00002-kz8, which set checkout's timeout for calls to inventory to 1 ms (the previous revision used 2000 ms), so every inventory lookup times out during the TLS handshake.

**Root cause** (high confidence, `bad_rollout`): oncall@example.com ran gcloud ReplaceService on checkout at 2026-12-06T20:28:29Z, which created revision checkout-00002-kz8. At startup that revision logs 'checkout listening, inventory timeout 1 ms'. The earlier revision, checkout-00001-lsk, logged 'inventory timeout 2000 ms' at 20:22:41Z. A TLS handshake to inventory can't finish in 1 ms, so every lookup fails ('inventory lookup failed after 1 ms: URLError: ... The handshake operation timed out') and checkout returns 503 in about 7–12 ms. The logs don't show anything wrong with inventory itself. The timeout value is what broke, and it came in with the new revision. I didn't read the exact env var or flag name from the audit request because that part of the entry was truncated, and I didn't check traffic metrics.
**Severity:** critical  ·  **Affected:** cloud-run/service/checkout (revision checkout-00002-kz8, us-central1)

**Evidence**
- `gcp_list_log_entries`: Audit activity entry: 2026-12-06T20:28:29Z, oncall@example.com, google.cloud.run.v1.Services.ReplaceService on services/checkout, status ok. Revision checkout-00002-kz8 became Ready at 20:28:32Z.
- `gcp_list_log_entries`: stdout: checkout-00001-lsk at 20:22:41Z logged 'checkout listening, inventory timeout 2000 ms'. checkout-00002-kz8 at 20:28:32Z logged 'checkout listening, inventory timeout 1 ms'.
- `gcp_list_log_entries`: From 20:38:45Z on, checkout-00002-kz8 logs repeated ERROR lines: 'inventory lookup failed after 1 ms: URLError: <urlopen error _ssl.c:994: The handshake operation timed out>' (upstream=inventory, timeout_ms=1), each matched by a 503 request log with about 7–12 ms latency.

**Recommendations**
1. Send traffic back to the last working revision: gcloud run services update-traffic checkout --to-revisions=checkout-00001-lsk=100 --region=us-central1 (needs human approval).
2. Fix the checkout config so the inventory timeout goes back to 2000 ms (or another value in seconds, not 1 ms), then deploy a new revision.
3. Ask oncall@example.com why the timeout was changed. Check whether a seconds value was mistakenly given as milliseconds.
4. Add validation for a minimum inventory timeout at startup, and use a canary or gradual traffic split for config changes to checkout.
5. Once the fix is out, confirm in run.googleapis.com/request_count, filtered on response_code_class, that 5xx drops back to normal.

**Tool calls**
1. `gcp_list_log_entries` {"filter": "severity>=ERROR AND resource.labels.service_name=\"checkout\"", "limit": 20}
2. `gcp_list_log_entries` {"filter": "log_id(\"cloudaudit.googleapis.com/activity\")", "minutes": 240, "limit": 20}
3. `read_more` {"result_id": "rb2e97f", "grep": "cloudaudit"}
4. `read_more` {"result_id": "rb2e97f", "grep": "timeout", "fields": "timestamp,log,audit.request,json,resource.labels.revision_name"}
