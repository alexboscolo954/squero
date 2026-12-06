## Cloud Run service checkout returns 503s because revision checkout-00002-kz8 sets the inventory call timeout to 1 ms. oncall@example.com deployed it at 20:28:29Z. Every inventory lookup now gives up during the TLS handshake. The previous revision ran with a 2000 ms timeout.

**Root cause** (high confidence, `bad_rollout`): At 2026-12-06T20:28:29Z oncall@example.com ran a gcloud Services.ReplaceService on checkout, which created revision checkout-00002-kz8. The new revision starts up logging "checkout listening, inventory timeout 1 ms". The first revision started at 20:22:41Z logging "inventory timeout 2000 ms". A 1 ms limit is too short for even a TLS handshake to the inventory upstream. Every request logs "inventory lookup failed after 1 ms: URLError: ... The handshake operation timed out" and returns 503 within about 7–12 ms. In the logs I saw, every request since 20:38 failed this way. I couldn't see the exact env var or flag that was changed because the audit request body was cut off in the output, and I didn't check whether the 2000 ms revision ever served traffic successfully.
**Severity:** critical  ·  **Affected:** shop-prod-4f2a/CloudRunService/checkout, shop-prod-4f2a/CloudRunRevision/checkout-00002-kz8

**Evidence**
- `gcp_list_log_entries`: Each request to checkout-00002-kz8 logs ERROR "inventory lookup failed after 1 ms: URLError: <urlopen error _ssl.c:994: The handshake operation timed out>" (timeout_ms=1, upstream=inventory), followed by an HTTP 503 with about 7–12 ms latency. Seen continuously from 20:38:45Z to 20:39:22Z.
- `gcp_list_log_entries`: Audit activity log at 2026-12-06T20:28:29Z: oncall@example.com ran google.cloud.run.v1.Services.ReplaceService on services/checkout with gcloud 589.0.0, status ok. System events show revision checkout-00002-kz8 Ready at 20:28:32Z.
- `gcp_list_log_entries`: Startup logs show the change: 20:22:41Z "checkout listening, inventory timeout 2000 ms" (first revision), then 20:28:32Z and 20:28:33Z "checkout listening, inventory timeout 1 ms" (new revision).

**Recommendations**
1. Send all traffic back to the previous revision now: run `gcloud run services update-traffic checkout --to-revisions=<previous revision>=100 --region us-central1`. Find its exact name with `gcloud run revisions list --service checkout`; its name was not in the logs I saw. Before you do, check that this revision actually served traffic successfully with the 2000 ms timeout, because I didn't confirm that.
2. Or deploy a fixed revision that sets the inventory timeout back to 2000 ms (or another tested value). First find which env var or flag was set to 1 in checkout-00002-kz8 with `gcloud run revisions describe checkout-00002-kz8`.
3. After the change, check that the 5xx rate on run.googleapis.com/request_count falls and that the 'inventory lookup failed' logs stop.
4. Ask oncall@example.com why the timeout was changed. Add validation (for example a minimum timeout) and a canary or gradual traffic split for checkout deploys.

**Tool calls**
1. `gcp_list_log_entries` {"filter": "severity>=ERROR AND resource.labels.service_name=\"checkout\"", "limit": 20}
2. `gcp_list_log_entries` {"filter": "log_id(\"cloudaudit.googleapis.com/activity\")", "minutes": 240, "limit": 20}
3. `read_more` {"result_id": "rce4955", "grep": "cloudaudit"}
4. `read_more` {"result_id": "r217b4d", "grep": "00001"}
5. `read_more` {"result_id": "rce4955", "grep": "TIMEOUT", "fields": "timestamp,log,audit.request,audit.response,json"}
6. `gcp_list_log_entries` {"filter": "resource.labels.revision_name=\"checkout-00001\" OR (resource.labels.service_name=\"checkout\" AND \"inventory\" AND severity<ERROR)", "limit": 20}
