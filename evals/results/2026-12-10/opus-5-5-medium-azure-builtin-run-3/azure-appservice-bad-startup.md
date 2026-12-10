## shop-web (App Service, shop-prod-rg) is failing: its startup command was changed to `node missing.js` at 02:20:45Z, and that file does not exist. Node crashes on every start with MODULE_NOT_FOUND, and since about 02:24Z every request returns 5xx.

**Root cause** (high confidence, `bad_config`): At 2026-12-10T02:20:45Z oncall@example.com wrote the site's web config (Microsoft.Web/sites/config/write on shop-web/config/web). The container now starts with `PATH="$PATH:/home/site/wwwroot" node missing.js`, and Node exits with "Error: Cannot find module '/home/site/wwwroot/missing.js'" (code MODULE_NOT_FOUND). Before the write the app was healthy: 2xx equalled total requests (40 and 82 per 5 minutes). From the 02:19 bucket 5xx began (17 of 68), and from 02:24 every request failed (64/64, 48/48, 14/14). The activity log only names the operation, not the new values. But this config write is the only change just before the failures, and the console log shows the new startup command, so the bad startup command almost certainly came from that write.
**Severity:** critical  ·  **Affected:** shop-prod-rg/Microsoft.Web/sites/shop-web

**Evidence**
- `azure_monitor_activitylog_list`: 2026-12-10T02:20:45Z Microsoft.Web/sites/config/write on shop-web/config/web by oncall@example.com succeeded. It is the last change before the 5xx; the earlier ones were the site's creation, publish profile and diagnostic settings around 01:57, and a site write at 02:06.
- `azure_monitor_workspace_log_query`: AppServiceConsoleLogs at 02:37:36Z show the startup script running `node missing.js`, then "Error: Cannot find module '/home/site/wwwroot/missing.js'" code: 'MODULE_NOT_FOUND' (Node.js v22).
- `azure_monitor_metrics_query`: Requests vs Http5xx per 5 minutes: 02:09 40/0, 02:14 82/0, 02:19 68/17, 02:24 64/64, 02:29 48/48, 02:34 14/14. Http2xx dropped to 0 from 02:24.
- `azure_resource_get`: shop-web state is Running, linuxFxVersion NODE|22-lts, Basic SKU, 1 worker, lastModifiedTimeUtc 2026-12-10T02:20:45.6, which matches the config write.

**Recommendations**
1. Ask oncall@example.com what the 02:20:45Z config change was for.
2. Check the startup command (siteConfig.appCommandLine, under Configuration > General settings) on shop-web. Restore the previous working value, such as the real entry file like `node server.js`, or clear it so the default `npm start` is used. That puts back the config from before 02:20.
3. After saving, which restarts the app, check AppServiceConsoleLogs for a clean start with no MODULE_NOT_FOUND, and check that Http5xx goes back to 0 and Http2xx matches Requests.
4. To catch this earlier in future, keep the startup command in IaC or source control, and add a health check path so a broken start is spotted quickly.

**Tool calls**
1. `azure_group_resource_list` {"resource_group": "shop-prod-rg"}
2. `azure_monitor_activitylog_list` {"resource_group": "shop-prod-rg", "minutes": 360}
3. `azure_resource_get` {"resource": "/subscriptions/00000000-0000-0000-0000-00000000a001/resourceGroups/shop-prod-rg/providers/Microsoft.Web/sites/shop-web"}
4. `azure_monitor_workspace_list` {}
5. `azure_monitor_metrics_query` {"resource": "/subscriptions/00000000-0000-0000-0000-00000000a001/resourceGroups/shop-prod-rg/providers/Microsoft.Web/sites/shop-web", "metrics": ["Requests", "Http5xx"], "minutes": 120}
6. `azure_monitor_workspace_log_query` {"workspace": "00000000-0000-0000-0000-00000000a007", "query": "AppServiceConsoleLogs | where TimeGenerated > datetime(2026-12-10T02:15:00Z) | project TimeGenerated, ResultDescription | order by TimeGenerated asc", "minutes": 180, "limit": 60}
