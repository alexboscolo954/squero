## shop-web has been returning only 5xx since about 02:20 UTC. At 02:20:45 oncall@example.com wrote to the site's web config, and the app now starts with `node missing.js`. That file doesn't exist in /home/site/wwwroot, so Node crashes on startup with MODULE_NOT_FOUND and the app can't serve requests.

**Root cause** (high confidence, `bad_config`): At 2026-12-10T02:20:45Z oncall@example.com wrote to Microsoft.Web/sites/config/web on shop-web, and the site's lastModifiedTimeUtc is the same moment. The startup script the platform now generates runs `PATH="$PATH:/home/site/wwwroot" node missing.js`. Node fails with "Error: Cannot find module '/home/site/wwwroot/missing.js'" (code MODULE_NOT_FOUND) and exits, so the container never comes up. The activity log only names the operation, not the new values. The startup command in the logs is what points to this write as the source of the bad command. Before the write, every request succeeded (40 and 82 of 82 returned 2xx in the 02:09 and 02:14 buckets). From the 02:19 bucket on, 2xx fell to 51 of 68 and then 0, while 5xx went 17, 64, 48, 14, which is 100% of requests after the change.
**Severity:** critical  ·  **Affected:** shop-prod-rg/Microsoft.Web/sites/shop-web

**Evidence**
- `azure_monitor_activitylog_list`: Microsoft.Web/sites/config/write on shop-web/config/web by oncall@example.com, Started 02:20:44Z and Succeeded 02:20:45Z, followed by UpdateWebSite. It is the last change in the group's 6-hour log.
- `azure_monitor_workspace_log_query`: AppServiceConsoleLogs (shop-logs) at 02:37:36–37Z: the startup script runs 'node missing.js', which fails with "Error: Cannot find module '/home/site/wwwroot/missing.js'" code MODULE_NOT_FOUND (Node.js v22.23.5).
- `azure_monitor_metrics_query`: Http2xx in 5-minute buckets: 40, 82, 51, 0, 0, 0 from 02:09 on. Http5xx: 0, 0, 17, 64, 48, 14. Since the 02:24 bucket, 5xx equals Requests, so every request fails.
- `azure_resource_get`: shop-web is in state Running, linuxFxVersion NODE|22-lts, Basic SKU, numberOfWorkers 1, lastModifiedTimeUtc 2026-12-10T02:20:45.6. The startup command is in the truncated part of the output and was not shown.

**Recommendations**
1. Ask oncall@example.com what the 02:20:45 config/web change was meant to do.
2. Set the shop-web startup command (siteConfig.appCommandLine) back to its previous value or clear it, e.g. `az webapp config set -g shop-prod-rg -n shop-web --startup-file ""`, or point it at the real entry file (such as server.js or `npm start`). The app then restarts on its own.
3. Confirm the fix: AppServiceConsoleLogs should show the app listening, and Http5xx should drop to 0 with Http2xx back.
4. Put startup-command and config changes through IaC or a pipeline with review, and consider a deployment slot with a health check so a broken startup can't reach production.

**Tool calls**
1. `azure_group_resource_list` {"resource_group": "shop-prod-rg"}
2. `azure_monitor_activitylog_list` {"resource_group": "shop-prod-rg", "minutes": 360}
3. `azure_resource_get` {"resource": "/subscriptions/00000000-0000-0000-0000-00000000a001/resourceGroups/shop-prod-rg/providers/Microsoft.Web/sites/shop-web"}
4. `azure_monitor_metrics_query` {"resource": "/subscriptions/00000000-0000-0000-0000-00000000a001/resourceGroups/shop-prod-rg/providers/Microsoft.Web/sites/shop-web", "metrics": ["Requests", "Http5xx", "Http2xx"], "minutes": 120}
5. `azure_monitor_workspace_list` {}
6. `azure_monitor_workspace_log_query` {"workspace": "00000000-0000-0000-0000-00000000a007", "query": "AppServiceConsoleLogs | where TimeGenerated > datetime(2026-12-10T02:15:00Z) | project TimeGenerated, ResultDescription | order by TimeGenerated asc", "minutes": 120, "limit": 60}
