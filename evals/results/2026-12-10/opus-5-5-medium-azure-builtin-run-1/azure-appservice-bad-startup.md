## shop-web is failing every request with 5xx because its startup command was changed to `node missing.js` and that file doesn't exist. Node crashes on start with MODULE_NOT_FOUND. The change was a site config write by oncall@example.com at 02:20:45Z, and 2xx dropped to zero right after.

**Root cause** (high confidence, `bad_config`): At 2026-12-10T02:20:45Z, oncall@example.com wrote the shop-web site config (Microsoft.Web/sites/config/web). After that, the container's startup script runs `node missing.js`. Node fails with "Error: Cannot find module '/home/site/wwwroot/missing.js'" (code MODULE_NOT_FOUND), so the app never starts. Before the change the app served 40–82 requests per 5 minutes with 0 5xx. The 02:19 bucket still had 51 2xx and 17 5xx. From 02:24 every request returns 5xx (64/64, 48/48, 14/14). The activity log names the operation, not the new value, so the link between the write and the startup command comes from timing plus the startup log.
**Severity:** critical  ·  **Affected:** shop-prod-rg/Microsoft.Web/sites/shop-web

**Evidence**
- `azure_monitor_activitylog_list`: Microsoft.Web/sites/config/write on shop-web/config/web, Succeeded at 2026-12-10T02:20:45Z by oncall@example.com. It is the last change before the 5xx, after the app was created at 01:57 and a site write at 02:06.
- `azure_monitor_workspace_log_query`: shop-logs AppServiceConsoleLogs at 02:37:36: startup.sh runs `node missing.js`, then "Error: Cannot find module '/home/site/wwwroot/missing.js'", code MODULE_NOT_FOUND, Node.js v22.
- `azure_monitor_metrics_query`: Http2xx went 40, 82, 51 then 0 from 02:24. Http5xx went 0, 0, 17 then 64/64, 48/48, 14/14 requests from 02:24.
- `azure_resource_get`: shop-web is Running, linuxFxVersion NODE|22-lts, Basic SKU, 1 worker, lastModifiedTimeUtc 2026-12-10T02:20:45.6. The platform shows it healthy, so the failure is in the app's startup.

**Recommendations**
1. Put the startup command (siteConfig.appCommandLine) back to its previous working value, or clear it so the Node default/package.json start is used. Ask oncall@example.com what the 02:20:45 change was meant to do.
2. Restart shop-web if it doesn't restart on its own. Then check AppServiceConsoleLogs for a clean start and confirm Http5xx goes back to 0 and Http2xx recovers.
3. If a new entry point was intended, make sure that file is deployed to /home/site/wwwroot before pointing the startup command at it.
4. Optionally, enable Always On or a health check and put config changes on shop-web through review or a slot swap so a bad startup command can't reach production directly.

**Tool calls**
1. `azure_group_resource_list` {"resource_group": "shop-prod-rg"}
2. `azure_monitor_activitylog_list` {"resource_group": "shop-prod-rg", "minutes": 360}
3. `azure_resource_get` {"resource": "/subscriptions/00000000-0000-0000-0000-00000000a001/resourceGroups/shop-prod-rg/providers/Microsoft.Web/sites/shop-web"}
4. `azure_monitor_metrics_query` {"resource": "/subscriptions/00000000-0000-0000-0000-00000000a001/resourceGroups/shop-prod-rg/providers/Microsoft.Web/sites/shop-web", "metrics": ["Requests", "Http5xx", "Http2xx"], "minutes": 120}
5. `azure_monitor_workspace_list` {}
6. `azure_monitor_workspace_log_query` {"workspace": "00000000-0000-0000-0000-00000000a007", "query": "AppServiceConsoleLogs | where TimeGenerated > datetime(2026-12-10T02:15:00Z) | project TimeGenerated, ResultDescription | order by TimeGenerated asc", "minutes": 120, "limit": 60}
