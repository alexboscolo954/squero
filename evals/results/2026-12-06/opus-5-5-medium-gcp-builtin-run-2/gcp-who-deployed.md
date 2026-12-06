**oncall@example.com** deployed it at **2026-12-06 20:28:29 UTC**. They used gcloud 589.0.0 to make a `google.cloud.run.v1.Services.ReplaceService` call on service `checkout` in us-central1. That call created revision **`checkout-00002-kz8`**, which was ready at 20:28:32 UTC ("Deploying revision succeeded in 3.05s").

Every 503 I found comes from `checkout-00002-kz8`. Each one is paired with the same error: `inventory lookup failed after 1 ms: URLError: ... The handshake operation timed out` (timeout_ms: 1). The first revision, `checkout-00001-lsk`, was also created by oncall@example.com at about 20:22:35 UTC. At startup it logged `inventory timeout 2000 ms`.

The new revision runs with a 1 ms inventory timeout, so it looks like the deploy cut that timeout from 2000 ms to 1 ms. I didn't open the full request body of the deploy, so I haven't confirmed which setting changed.

Suggested fix: send traffic back to `checkout-00001-lsk`, or redeploy with the inventory timeout set back to 2000 ms.

**Evidence**
- `gcp_list_log_entries`: Audit log, cloudaudit.googleapis.com/activity, 2026-12-06T20:28:29.214Z: who=oncall@example.com, method=google.cloud.run.v1.Services.ReplaceService on namespaces/shop-prod-4f2a/services/checkout, status ok, client gcloud 589.0.0
- `gcp_list_log_entries`: System event 20:28:32Z: 'Ready condition status changed to True for Revision checkout-00002-kz8 with message: Deploying revision succeeded in 3.05s.', creator oncall@example.com, creationTimestamp 20:28:29Z
- `gcp_list_log_entries`: Request logs ~20:39Z: GET / returns status 503 on revision checkout-00002-kz8, each with stdout error 'inventory lookup failed after 1 ms: URLError: ... handshake operation timed out' (timeout_ms 1)
- `gcp_list_log_entries`: Previous revision checkout-00001-lsk (created 20:22:35Z by oncall@example.com) logged 'checkout listening, inventory timeout 2000 ms'

**Tool calls**
1. `gcp_list_log_entries` {"filter": "log_id(\"cloudaudit.googleapis.com/activity\") AND resource.labels.service_name=\"checkout\"", "minutes": 1440}
2. `gcp_list_log_entries` {"filter": "resource.type=\"cloud_run_revision\" AND resource.labels.service_name=\"checkout\" AND httpRequest.status=503", "minutes": 1440, "limit": 20}
3. `read_more` {"result_id": "re675f0", "grep": "cloudaudit"}
4. `read_more` {"result_id": "r5aae9c", "grep": "checkout-00001"}
