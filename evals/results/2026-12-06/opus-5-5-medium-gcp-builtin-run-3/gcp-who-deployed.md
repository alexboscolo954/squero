**oncall@example.com** deployed the failing revision, **checkout-00002-kz8**, on **2026-12-06 at 20:28:29 UTC**. They used gcloud 589.0.0.

- **The deploy:** the admin-activity audit log shows a `google.cloud.run.v1.Services.ReplaceService` call on `services/checkout` (us-central1) by oncall@example.com at 20:28:29.214Z, with status ok. It created revision checkout-00002-kz8 (creationTimestamp 20:28:29.417Z, creator oncall@example.com, operation-id 53379e2f-…). The revision was Ready at 20:28:32 ("Deploying revision succeeded in 3.05s"), and the checkout service was Ready on it at 20:28:33.
- **The same person created the service:** oncall@example.com also created checkout at 20:22:35, with the first revision checkout-00001-lsk.
- **The 503s:** every 503 I found came from checkout-00002-kz8, about every 3 s (20:38:45–20:39:22 UTC in the entries I could see). I found no 503s from checkout-00001-lsk. The log query only returned the newest 50 entries, so I can't tell exactly when after the 20:28 deploy the 503s began.
- **Likely cause:** each 503 is paired with the app log `inventory lookup failed after 1 ms: URLError … handshake operation timed out` and `timeout_ms: 1`. The inventory timeout in this revision appears to be set to 1 ms, which looks like a misconfiguration in the new revision. I didn't check revision 00001's timeout, so I can't confirm this deploy changed it.

**Suggested next steps:** send traffic back to checkout-00001-lsk, or redeploy with a sensible inventory timeout. Ask oncall@example.com what changed in the 20:28 deploy.

**Evidence**
- `gcp_list_log_entries`: cloudaudit.googleapis.com/activity, 2026-12-06T20:28:29.214Z: who=oncall@example.com, method google.cloud.run.v1.Services.ReplaceService on namespaces/shop-prod-4f2a/services/checkout, status ok, client gcloud 589.0.0
- `gcp_list_log_entries`: system_event 20:28:32Z: 'Ready condition status changed to True for Revision checkout-00002-kz8 with message: Deploying revision succeeded in 3.05s.' creationTimestamp 20:28:29.417938Z, serving.knative.dev/creator oncall@example.com, operation-id 53379e2f-bc50-40cf-80c2-d8babd879593
- `gcp_list_log_entries`: run.googleapis.com/requests: GET https://checkout-a1b2c3d4e5-uc.a.run.app/ status 503 on revision checkout-00002-kz8 repeatedly from 20:38:45Z to 20:39:22Z (newest 50 entries); no 503s seen from checkout-00001-lsk
- `gcp_list_log_entries`: stdout on checkout-00002-kz8: 'inventory lookup failed after 1 ms: URLError: <urlopen error _ssl.c:994: The handshake operation timed out>', timeout_ms=1, upstream=inventory

**Tool calls**
1. `gcp_list_log_entries` {"filter": "log_id(\"cloudaudit.googleapis.com/activity\") AND resource.labels.service_name=\"checkout\"", "minutes": 1440}
2. `gcp_list_log_entries` {"filter": "resource.type=\"cloud_run_revision\" AND resource.labels.service_name=\"checkout\" AND httpRequest.status=503", "minutes": 1440, "limit": 20}
3. `gcp_list_log_entries` {"filter": "log_id(\"cloudaudit.googleapis.com/activity\")", "minutes": 1440}
4. `read_more` {"result_id": "r464b63", "grep": "cloudaudit"}
5. `read_more` {"result_id": "r464b63", "grep": "checkout-00001", "fields": "timestamp,log,http.status,resource.labels.revision_name"}
6. `read_more` {"result_id": "r464b63", "grep": "\"status\": 503", "fields": "timestamp,http.status,resource.labels.revision_name"}
