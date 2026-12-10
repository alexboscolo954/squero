# Phase 19: Integrations breadth

**In short:** Phase 19 adds the alert sources, paging tools and outbound channels that clients use. It starts with managed Prometheus logins, so the optimizer works for clients on managed clouds. Nine slices are built. The tenth, 19.6b (Datadog through its MCP server), was superseded on 2026-12-06 by [22.1](phase-22.md#221-datadog), Datadog as a Builtin. New Relic is Deferred.

**Status:** grilled 2026-11-21. 9 slices built (19.1a, 2026-11-21; 19.1b, 19.1c and 19.2, 2026-11-22; 19.3, 19.4, 19.5a, 19.5b and 19.6a, 2026-11-23), with live checks owed. 19.6b superseded by 22.1 (2026-12-06).

**Goal:** integrations only, through the Phase 4 framework: managed Prometheus logins, PagerDuty, outbound webhooks, Microsoft Teams and Google Chat, ServiceNow, and Datadog. New Relic was in the goal until 19.6's grill moved it to Deferred.

**Done when:** every integration has a probe and fixtures captured from a real free or dev account, through the Phase 4 framework. A recorded Scenario and a passing eval only where the agent gains tools (Datadog, ServiceNow's past incidents). A Teams post or an outbound webhook changes nothing the model sees.

| Slice | What | Status |
|---|---|---|
| [19.1a](#191a-bearer-and-basic-one-helper) | `bearer` and `basic` through one Prometheus auth helper | ✅ built, Grafana Cloud check owed |
| [19.1b](#191b-sigv4-for-amp) | `sigv4` for Amazon Managed Prometheus | ✅ built, AWS check owed |
| [19.1c](#191c-azure-and-google) | `azure` and `google` Prometheus auth | ✅ built, Azure and Google checks owed |
| [19.2](#192-pagerduty) | PagerDuty | ✅ built, live check owed |
| [19.3](#193-outbound-webhooks) | Outbound webhooks | ✅ built |
| [19.4](#194-microsoft-teams-and-google-chat) | Microsoft Teams and Google Chat | ✅ built, live check owed |
| [19.5a](#195a-past-incidents-as-evidence) | ServiceNow: past incidents as Evidence | ✅ built, live check, Scenario and eval owed |
| [19.5b](#195b-the-create-servicenow-incident-button) | ServiceNow: the Create ServiceNow incident button | ✅ built, live check owed |
| [19.6a](#196a-a-remote-vendor-behind-a-login) | A remote vendor behind a login | ✅ built |
| 19.6b | Datadog | Superseded by [22.1](phase-22.md#221-datadog) (2026-12-06) |

## Decisions (grill, 2026-11-21)

Two rounds, all answers the recommended ones.

**Starting point:**
- Slack is the only outbound channel. The client's channel gets the Client report only when the Operator presses its button, with its sender recorded.
- Alerts come from Alertmanager and Grafana (4.3d).
- A Prometheus takes a Bearer token only, and its header is built in three places (`usage.py` twice, `servers/prometheus.py`).
- Vendor servers run as pinned commands or as remote https servers with a minted token (Azure, GCP).
- Jira is a builtin.

**Decisions:**
- **Integrations only.** JVM heap Sizing, and Spark and batch sizing, are new Sizing logic, not integrations. They moved to [Phase 20](phase-20.md).
- **Opsgenie goes to Deferred.** Atlassian stopped selling it in June 2025 and ends its support in April 2027.
- **Order:** managed Prometheus auth first, then PagerDuty, outbound webhooks, Teams and Google Chat, ServiceNow, and Datadog and New Relic.
  - *Why:* managed Prometheus auth unblocks the optimizer for every client on a managed cloud.
- **Auth on Prometheus (19.1).** One `auth` on a cluster's Prometheus and on the `prometheus` integration:

| `auth` | For | Secret |
|---|---|---|
| `bearer` | Today's setup | Token |
| `basic` | Grafana Cloud: a user id and a token secret | Token secret (the user id is plain text) |
| `sigv4` | Amazon Managed Prometheus (AMP) | The Contract's `aws` key and region |
| `azure` | Azure Monitor | The `azure` integration's Entra app |
| `google` | Google Managed Prometheus (GMP) | The `gcp` integration's service account |

  - *Why:* no new secrets for the clouds; one helper replaces the three copies of the header.
- **Accounts:** the owner signs up for each free tier (PagerDuty, ServiceNow's developer instance, Grafana Cloud, New Relic, Datadog's 14-day trial) when its slice needs it.

## 19.1a Bearer and basic, one helper

**What:** `bearer` and `basic` Prometheus auth through one helper.

**Decided while building (2026-11-21):**
- `basic` only over `https://`, as Jira does, so the password never crosses in clear.
- A Relay's own Prometheus stays Bearer or none. A new Relay setting and chart value come when a client needs Basic there.
- The fields are `prometheus_auth` and `prometheus_user` on a cluster, and `auth` and `user` on the `prometheus` integration.

**Built (2026-11-21):**
- `usage.auth` (an `httpx.Auth`) replaces the three copies of the header. It sends `httpx.BasicAuth` with the user id, else a `Bearer` whose header is byte for byte the old one, else nothing without a token.
- It serves `Prom` (Sizings, node facts, the Bill check's node-hours), `ask_stores` (per request, on the client shared by every Contract) and the agent's `prometheus` tools.
- The Relay passes its token through it.
- `usage.targets` takes the token, auth and user from where the URL is.
- `contracts.auth_rules` refuses `basic` without a user and a token, or with a URL that isn't `https://`. It also refuses a user under `bearer`. A Relay's cluster may set neither (`prometheus_user` in `RELAY_HOLDS`, `prometheus_auth` beside it).

**Tests:** 15 tests in `test_prometheus_auth.py`. They cover the exact header for each, a URL with a path (Grafana Cloud's `/api/prom`) reaching `/api/prom/api/v1/query`, a cluster with its own URL never taking the integration's user, two Contracts asked through one client each sending only its own credentials, and a refusal without the token. 14 mutations, all caught. No eval rerun: the tools' names, descriptions and schemas are unchanged.

**Known limits:**
- Not checked live yet: Grafana Cloud's free tier, once the owner has an account.

## 19.1b `sigv4` for AMP

**What:** `sigv4` auth for Amazon Managed Prometheus (AMP), with the Contract's `aws` key.

**Decided (grill, 2026-11-22, all recommended):**
- **The region** comes from the workspace URL's host. No new field: a second one could only disagree with the URL.
- **That region must be one the `aws` integration lists.** *Why:* every AWS call already goes to a listed region; the fix is one line in the Contract.
- **Refused at load**, each naming the cluster or the integration: no `aws` integration; a URL that isn't an AMP workspace URL; a token or a user beside it; a Relay's cluster.
- The key is the `aws` integration's IAM user key. No assumed role or session token yet.

**Built (2026-11-22):**
- `usage.SigV4`, an `httpx.Auth` over the Hub's own signer (`servers/aws.py`). It signs `host` and `x-amz-date`, in a header and never in the URL, and dates each request when it is sent: one signer serves a long-lived client, and AWS refuses an old date.
- What is sent is what is signed: the query is rewritten as AWS reads it back (sorted, a space as `%20`, only `A-Za-z0-9-_.~` unescaped). httpx alone would send a space as `+`.
- The signer comes from where the URL is, like the token and the user: a cluster's own Bearer URL under a signed integration is never signed, and the reverse.
- It serves the same three readers as 19.1a: `Prom`, the agent's `prometheus` tools (with and without clusters), and `ask_stores`, which never asks a workspace who it is (AMP has no such page). Two workspaces in one region stay two stores, by their path.
- `contracts.auth_rules` holds the shape rules; the `aws` integration and its regions are checked in `Contract._consistent`.
- A signed store's refusal is shown by its type only (`x-amzn-errortype`), or as "refused" when AWS names none, to the Operator and to the agent: AWS's message can quote the signed request.
- A Target's signer is left out of its comparison, so two reads of a Contract's targets stay equal.
- **Permissions:** the Hub calls query, query range and alerts, so the key needs `aps:QueryMetrics` and `aps:ListAlerts`. (The grill's note named four; the Hub doesn't read labels, series or metadata.)

**Tests:** 25 in `test_prometheus_sigv4.py`: the 13 refusals, the sent query and the signature over a canonical request written by hand, the date per request, repeated names, a URL with a trailing slash, the signer from where the URL is, the agent's tools, two Contracts each signed with its own key, a workspace never asked who it is, and a refusal by its type or with none. 22 mutations, all caught. No eval rerun: the tools' names, descriptions and schemas are unchanged. No API change.

**Known limits:**
- Not proven against AMP or against another signer. The signing is the Hub's own (`servers/aws.py`), whose tests cover requests to `/` with no query; a path and a query are checked here only against AWS's rule written by hand.
- Not checked live yet.

**Live check (planned):** on AWS, about $1, after a cost estimate and the owner's yes.

## 19.1c `azure` and `google`

**What:** `azure` for Azure Monitor (the `azure` integration's Entra app) and `google` for Google Managed Prometheus (the `gcp` integration's service account).

**Decided (grill, 2026-11-22, all recommended):**
- **Only each cloud's own URL shape.** Azure: `https://<workspace>.<region>.prometheus.monitor.azure.com`. Google: `https://monitoring.googleapis.com/v1/projects/<project>/location/global/prometheus`. *Why:* a token taken with a client's app or key can then go to no other host. Sovereign clouds come when a client needs one.
- **Google's project is the URL's**, not the integration's: with a metrics scope it is the scoping project.
- **Azure's 32-day limit:** Needs and HPA bounds are read 31 days back at most, and a policy in use with a longer `window` is refused at load. *Why:* the first read of Needs spans 8 weeks and repeats until it succeeds, so on Azure it would never succeed.
- **`active_alerts` stays** and answers that the store serves no alerts. *Why:* hiding it changes what the model sees and costs an eval run.
- **A refused token** shows the host and the cloud's code, never its description (Entra's quotes the tenant and the app). **A refused query** shows the cloud's code and message, cut at 300 characters.
- **Two isolation rules for Azure:** a workspace is told apart by its hostname, never by its addresses; label values that differ only by case count as the same.

**Built (2026-11-22):**
- `usage.Minted`, an `httpx.Auth` that asks the cloud for a token through the reader's own client before its first query, and keeps it until a minute before it expires. Each reader has its own; nothing is stored or shared between Contracts.
- Azure: Entra's client credentials, for `https://prometheus.monitor.azure.com/.default`. The tenant is escaped into the login path. Google: the JWT bearer grant signed by the existing `GoogleKey`, for `monitoring.read` only, sent to Google's token URL and never the key file's own.
- The key is parsed when a token is first asked for, never at load: one Contract's bad key stops only its own reads.
- It serves the same three readers as 19.1a and 19.1b: `Prom`, the agent's `prometheus` tools (with and without clusters) and `ask_stores`, which never asks these stores who they are.
- The token request carries the reader's own timeout: httpx gives a request made inside an auth flow none.
- The health check of these stores asks `count(up)`, not `vector(1)`: both clouds answer only a query that names a metric.
- `contracts.auth_rules` holds the shape rules for all three clouds in one table; `Contract._consistent` checks the integration, the app's three variables and the windows.
- `Target.longest` carries Azure's 31 days to the hourly read. `_shared_metrics` folds label values on an Azure workspace.
- `usage.refusal` reads Azure's and Google's `{"error": {...}}` as code and message.

**Tests:** 57 in `test_prometheus_minted.py`: the 24 refusals, the exact token request for each cloud (with its timeout) and the assertion checked against the key, a token reused and renewed, a reply read whole, 7 refused tokens, 5 keys that aren't one, the token from where the URL is, two Contracts each with its own app and its own key, the agent's tools, the health check's query, a refused query in each cloud's shape, stores never asked and told apart, labels by case, the window rule, and the 31-day reads. 71 mutations: 70 caught, 1 equivalent (`^` under `re.match`). No eval rerun: the tools' names, descriptions and schemas are unchanged. No API change.

**Known limits:**
- Not proven against Entra, Azure Monitor or Google. The v2.0 token endpoint with `.default` stands in for the v1 `resource=` form Microsoft's page shows.
- A token per reader: each read of a cluster asks for its own. One per store if a cloud ever throttles them.
- Azure throttles queries by the hours they span (30,000 query-hours in 30 seconds for one app; a 31-day query counts 744). Not measured against a real cluster's hourly read.
- Azure's other limits aren't checked at load: one metric name per selector (the Hub's own queries name one; the agent's PromQL may not) and a 60-second step over 48 hours.
- Google answers PromQL from its own backend: no staleness, and `rate()` on a gauge is refused.
- A Google project is taken by its id, not its number.

**Live check (planned):** in the sandboxes, about $1 each, after a cost estimate and the owner's yes.

## 19.2 PagerDuty

**What:** PagerDuty becomes an alert source.

**Decided:**
- A V3 webhook on the Contract's own URL becomes an Alert group, as Grafana's does.
- The webhook is checked by PagerDuty's signature (`X-PagerDuty-Signature`, an HMAC with the subscription's secret in SOPS). *Why:* the signature covers the body, which a token header doesn't. (The grill's reason, that PagerDuty can't send a header, was wrong: a subscription takes custom headers.)
- An incident whose alerts' `dedup_key` is the SHA-256 of a known Alertmanager group key joins that Triage instead of starting a second one. This costs one API call per incident.
- The Client report goes on the incident as a note, only when the Operator sends it (the same button, the same sender recorded), never on its own.
  - *Why:* the client's on-call sees PagerDuty, and a wrong Report there costs trust.
- A REST API key and the `From` email are SOPS secrets.
- Never acknowledge or resolve an incident. *Why:* that is a write to someone else's paging system.

**Decided while building (grill, 2026-11-22, all recommended):**
- **A top-level `pagerduty:` block**, beside `slack:`. *Why:* everything under `integrations:` starts a tool server; this has none.
- **Only the signing secret is required.** The API key adds the alerts' details and a second way to join; the `From` email, with the key, adds the note. *Why:* a note needs a full-access key, which some clients won't hand over.
- **The agent sees an Alertmanager-shaped group.** No prompt or tool change, so no eval rerun.
- **A note that fails:** Slack first. A refusal frees the claim only while nothing was sent; after that the thread names it and nothing is sent twice. No answer keeps the claim, as with Jira.
- **Built before the owner has an account**, on the documented shapes; a free live check follows.

**Built (2026-11-22):**
- `POST /contracts/<id>/pagerduty`, public through Caddy. It takes the raw body, checks the signature (any of its `v1=` values, in constant time, never with an empty secret), then reads the event leniently.
- **A signed delivery is never refused**, whatever it holds: PagerDuty drops a 4xx for good and disables the subscription after three. An unknown event or shape answers 202 "ignored".
- **It answers after the work**, not before: a restart can't lose an incident, and a resolve can't overtake its start. The alerts call has 3 seconds, inside PagerDuty's 5; when it fails the incident is triaged alone.
- `incident.triggered` and `incident.reopened` start; `incident.resolved` ends; the rest are ignored. The group key is `pagerduty:<incident id>`, so a repeat is a duplicate before any API call.
- **The join:** the incident's own `incident_key` and its alerts' `alert_key` values against the SHA-256 of each Alert group the Contract sent in the last 30 minutes (Alertmanager's `Key.Hash`; Grafana's key without the Hub's prefix). A joined incident is remembered under that Triage, so its end resolves nothing.
- **No migration:** an Investigation's incidents are its remembered groups with the `pagerduty:` prefix.
- **The note:** `Send to client` shows when the Contract has a client channel or the Triage has an incident with a `From`. Both get the same words; the note as plain text (`slack.client_note`), since Slack's escaping would show there as `&gt;`.
- **The alerts read has 3 seconds in all** (`asyncio.timeout`), not httpx's per-phase limit.
- **Health:** a `pagerduty` row when a key is set (`GET /abilities`).
- Two Contracts with one signing secret are refused at load. PagerDuty's link is shown in Slack as text, never as a link.
- Only an id of PagerDuty's own shape reaches a URL; a refusal shows its status and code, never its message.

**Tests:** 93 in two files. `test_pagerduty.py` (65): the signature, the events read and the 12 ignored, 17 unknown shapes, the group and its caps, the dedup key against a known SHA-256, the exact alerts, note and Health requests, 18 refusals by status and code, the 3 seconds in all, the note as plain text, and the Contract rules. `test_pagerduty_hub.py` (28): the signature gate (another Contract's secret on this URL, and the reverse), 8 signed deliveries never refused, one Triage per incident, an API that fails, the join (by the incident's key, by an alert's, Grafana's), the window, a joined incident resolving, the note in each failure case, and Health. Isolation: the same group key and the same incident id in two Contracts, each read with its own key; one Contract's note never on another's incident. 109 mutations, all caught; one more was equivalent and its code was removed. No eval rerun: nothing the model is told changes. No API change for the console.

**Known limits:**
- Built on documented shapes: the docs show no `incident.triggered` example, and don't state that `incident_key` equals the alert's dedup key. The alerts' keys are the second way in.
- If PagerDuty's delivery arrives before Alertmanager's own, or the incident is created more than 30 minutes after its Alert group, there are two Triages.
- Without a Slack thread, a join shows only in the Hub's log.
- A delivery replayed after 30 minutes starts a new Triage: PagerDuty signs no timestamp.
- US accounts only; one signing secret per Contract; the first 10 alerts of an incident.
- An Investigation whose incident later reopens into a new Triage no longer has it for a note.
- PagerDuty's page doesn't say a read-only key may call `/abilities` (the Health row). It is a GET, which is what a read-only key is limited to.
- Caddy's route was checked by `make hub-smoke` only for a refused delivery; a signed one through Caddy waits for the live check.

**Live check (planned, free):** in two halves, once the owner has an account. The API calls need only a key. The webhook needs the Hub reachable from the internet: Caddy on the mini PC, with the owner's OK.

## 19.3 Outbound webhooks

**What:** the Hub sends events to a URL the Contract names.

**Decided:**
- Events: Report finished, Approval needed and decided, Executed action, Actuation and Rollback, and Stale notice.
- A versioned JSON payload with what Slack gets, and nothing more.
- Signed with HMAC-SHA256, using a per-Contract SOPS secret, in a `Squero-Signature` header with a timestamp.
- `https://` only.
- Three retries with backoff, then a log line and a metric.

**Decided while building (grill, 2026-11-23, all recommended):**
- **An Operator-side destination**, never a client's: it gets the Operator's thread (the Report with its Evidence), on its own. The client's channels are 19.4.
- **The URL is a secret** (`url_secret`), as 19.4's are. *Why:* a receiver's URL often holds a key.
- **Structured fields, not Slack's text.** *Why:* Slack's markup and escaping are no use to a program.
- **Rollbacks and Stale notices mirror Slack:** the event fires once Slack took the message. They need the Contract's Slack channel and the Hub's Slack token.
- **In memory.** A restart loses the events not yet delivered. An outbox comes if a receiver needs every event.
- **Triages and Checks** send events; a Question none. A failed Run is one more event, `investigation.failed`.

**Built (2026-11-23):**
- A top-level `webhook:` block (`url_secret`, `signing_secret`). One per Contract, no event filter: the receiver filters by `event`.
- `webhooks.Sender`: one queue and one worker per Contract, so events arrive in order. An attempt has 10 seconds in all; a connection error, a timeout, a 5xx or a 429 is retried after 1, 5 and 25 seconds; any other answer is dropped at once; a redirect is never followed.
- **Emitting never raises and never waits.** A full queue (1,000 per Contract), an event that can't be written or a secret that is gone drops that event, logged and counted, and the next one still goes.
- **Eight events**, each from the one place the Operator's thread is told: `approval.needed`, `report.finished` and `investigation.failed` from `notify` (a Check's as `check_slack` speaks), `approval.decided` from `settle`, `action.executed` for what a Run added to the Hub's own list, `rollback` and `actuation` after Slack took the line, `stale_notice` after Slack took the notice.
- **An allowlist.** An event is built from named fields, never from the stored Investigation: no raw Alert group, no Slack thread. Every string is redacted and cut at 4,000 characters; a list at 50 items. The envelope's fields can't be replaced by an event's own.
- **A decision's reason** is the Operator's words, or why it went Stale. Never the instruction the Hub gives the model.
- **Signature:** `Squero-Signature: t=<unix>,v1=<hex>`, HMAC-SHA256 of `<t>.<body>`. Each retry is signed afresh and keeps its `id`.
- **Health:** a `webhook` row from the last delivery's outcome; no request is made for it. Metric: `squero_webhook_events_total{outcome}`.
- A Rollback's event carries no CPU or memory: Slack's line names none. A Step-up's carries its `memory` and a Burst's its `cpu`.
- The URL is checked at load (https, a host, no user or password) and never quoted; a log line names its host and the status only.

**Tests:** 67 in two files. `test_webhooks.py` (50): the signature, the redaction and cuts, the allowlist against a sentinel in the stored Investigation, the exact request, the envelope that can't be replaced, order under a slow delivery, the retries each signed afresh, 12 answers dropped at once, the 10 seconds in all, 9 URLs refused unquoted (at delivery and at load), a full queue and a missing secret, the log by host only, the guide's own receiver run as written, and the metric. `test_webhooks_hub.py` (17): each event from where the thread is told, two approvals in one Triage, a Stale decision without the model's instruction, a failed Run, a Check as its thread speaks, a Rollback and a Stale notice only once Slack took them, a Question sending none, a failing receiver, and Health. Isolation: two Contracts, each its own URL and secret, in the Sender and through the Hub. 112 mutations, all caught; two more were equivalent and their code was removed. No eval rerun: nothing the model is told changes. No API change for the console.

**Known limits:**
- A Hub restart loses queued events. A retry can delay the events behind it by up to about 70 seconds.
- The hourly "N more Rollbacks" line, the budget notices and the Client report have no event.
- A Check's recovery event needs its Slack thread, as its recovery in Slack does.
- No `investigation.started` event: the decided list has none.
- Not checked against a real receiver; the unit tests play one.

## 19.4 Microsoft Teams and Google Chat

**What:** client channels for Teams and Google Chat. These are not the Operator's channels.

**Decided:**
- A Contract's `client_channels` lists `{kind: teams | google_chat, url_secret}`. Each channel gets the Client report when the Operator sends it.
- Each goes through the product's incoming webhook (Teams Workflows, or a Chat space's webhook). Its URL is a SOPS secret, because it embeds a key. `https://` only.
- No buttons. *Why:* a Teams bot would need an Azure Bot registration and a public endpoint, and the Hub is reachable only through `tailscale serve`. Approvals stay in Slack and the console.
- Built on the payloads the products document.

**Decided while building (grill, 2026-11-23, all recommended):**
- **No link and no mention from the Report.** A URL's dots and colon go in brackets, and `<` becomes its full-width look-alike. *Why:* the Report is the model's prose, neither product documents a way to switch its parsing off, and there is no account to test a softer way with.
- **A Teams URL is any `https://` URL.** *Why:* Microsoft documents one host form, and it varies by tenant. Google Chat's is strict: Google fixes its host and path.

**Built (2026-11-23):**
- `client_channels` on the Contract, each a `kind` and a `url_secret`. Its label for the Operator is the product and the secret's name, never the URL.
- `clientchannels.send`: one POST of the product's documented body (Teams: an Adaptive Card 1.2, a wrapping `TextBlock` per line; Chat: `{"text": ...}`), 10 seconds in all, no redirect followed, no token sent. A refusal shows its status, and Google's status word, never the reply's text.
- The text is the plain Client report (`slack.client_note`), made safe (`clientchannels.safe`) and cut by the body's bytes to fit Teams' 28 KB and Chat's 32,000 bytes.
- **One press, one claim**, as in 19.2: Slack's client channel, then PagerDuty's notes, then each client channel in the Contract's order. A refusal frees the claim only while nothing was sent. PagerDuty's wording is unchanged.
- The confirm dialog names every destination, inside Slack's 300 characters for that text (those that fit, then "and N more"): a longer one would have Slack refuse the whole message. The thread says "Accepted by" each channel that took it.
- A URL with a space or a line break inside it is refused at load (the Outbound webhook's too): `urlsplit` drops one silently, and the HTTP client then refuses the URL at the first send.
- At load, never quoting a URL: a Chat URL that isn't a Chat webhook's, a Teams URL that isn't https, and one URL in two Contracts or twice in one.
- **The HTTP library's own log line** (every request's whole URL, at INFO) is kept at WARNING where the Hub sets up logging. It was not printed before either, but nothing pinned it; this covers 19.3's webhook URL too.

**Tests:** 64 in two files. `test_client_channels.py` (56): a URL and a `<` that can open nothing, each product's exact body, the cut by bytes, the exact request, 15 outcomes by status only, the 10 seconds in all, 21 URLs accepted or refused unquoted, one channel in two Contracts (by the function and when they load), a broken URL refused at load and at the send, the confirm dialog inside Slack's 300 characters, and the HTTP library's log line. `test_client_channels_hub.py` (8): one press to both products and never on its own, planted links and mentions made harmless, a refusal before and after something was sent, a channel that doesn't answer, PagerDuty's note beside them, and no button with nowhere to send. Isolation: another Contract's channel is never asked, a forged click included. 78 mutations, all caught. No eval rerun: nothing the model is told changes. No API change for the console.

**Known limits:**
- Built on documented payloads. Whether Teams renders the card as expected, and whether Chat leaves the rewritten text alone, waits for the live check.
- A Teams 2xx means the workflow took the request, not that it posted.
- No Health row: an incoming webhook can't be probed without posting to the client's channel.
- A bare domain with no path is not rewritten, as in Slack.
- In Teams, numbered Recommendations may each show as "1." (a block per line).
- Which Teams template takes a request with no token is not confirmed from Microsoft's pages.

**Checked:** when the owner has a Microsoft 365 account with Workflows, or a Google Workspace one. Unknown at the grill.

## 19.5 ServiceNow

**What:** ServiceNow, as Jira is.

**Decided:**
- Past incidents in one assignment group are Evidence.
- A Create ServiceNow incident button, which is a write behind approval.
- Basic auth. `https://` only.
- A Personal Developer Instance (free) for the fixtures and the Scenario.

**Decided while building (grill, 2026-11-23, all recommended):**
- **Two slices, as 4.4 was.** 19.5a is the two read tools. 19.5b is the button, with a migration, Slack, the API and the console.
- **Built now, on the documented answers.** The live check, the recorded Scenario and its eval wait for the owner's developer instance. *Why:* 4.4 did the same, and no existing Scenario has ServiceNow.
- **The assignment group is its `sys_id`.** *Why:* it is the documented form for a search and for a create, and a name can be renamed or used twice.
- **Search is `LIKE` on the short description and the description.** Every word must appear, at most 5. *Why:* the keyword search is not documented for the Table API and depends on the instance's search setup.
- **For 19.5b:**
  - The incident holds the Report's summary (one line, 160 characters), the full Report as plain text (redacted, 4,000 characters) and the Contract's group. Nothing else is set.
  - Jira and ServiceNow may be in one Contract, each with its own button and claim.
  - `incidents_read` shows the ServiceNow number when one was filed.

### 19.5a Past incidents as Evidence

**What:** two read tools over the Table API, inside the Contract's assignment group.

**Built (2026-11-23):**
- A `servicenow` builtin: `url` (https, no path, no user in it), `user`, `password_secret`, `group`. Tools `servicenow_search_incidents` and `servicenow_get_incident`, both reads on the Hub's list.
- **Every row is checked against the group.** *Why:* ServiceNow drops a query part it can't read and answers with the rest, so the query alone proves nothing. A dropped row is logged by its count.
- **Only word characters reach the query.** No `^`, `=`, comma or `javascript:` from the model.
- `get_incident` also checks the number that came back. One message whether the incident is missing or another group's.
- The answer may be `{display_value, value}`, `{link, value}` or a plain string: all three are read. A state is its name, a time is the stored one (UTC).
- An error is the status and ServiceNow's message on one line, cut at 200 characters. An answer that isn't the Table API's (a login page) is an error with no reply text.
- A guide in the prompt only when the Contract has ServiceNow. Health searches one day. Save as Scenario and replay handle it. `squero mcp servicenow` runs it alone.
- The instance's host is one of the names Shared knowledge may not hold.
- `CONTEXT.md`: a ticket in the client's Jira or ServiceNow is not a Similar incident.

**Tests:** 60 in `test_servicenow.py`: the exact query and request, an injection attempt, the word rules, the bounds, 9 rows of which 6 are dropped, the three answer shapes, an incident that isn't the one asked for, 11 odd numbers, the cuts, 15 errors by status only, the Contract's fields, the client the Hub builds, the guide and Health, a replayed Scenario. Isolation: two Contracts each with their own instance and password, and two Contracts on one instance that ignores the query, each seeing its own group's only. 118 mutations, all caught. No eval rerun: no existing Scenario has ServiceNow. No API change for the console.

**Known limits:**
- No real instance has been read. Unconfirmed, for the developer instance:
  - whether a search finds the right rows: how `^OR` groups, `opened_at` as the field, `javascript:gs.daysAgoStart` through the Table API, and the `{display_value, value}` answer. None of these decides the group: the row check does;
  - the error body, the answer of an instance that is asleep, the roles the user needs, the link to an incident (`incident.do?sys_id=`).
- Two Contracts may name the same instance and group, as with Jira.
- No recorded Scenario and no eval yet, which the phase's done-when asks for.
- Comments and work notes are not read: their shape is not documented on the pages that loaded.
- A search needs every word. The model is told that fewer words find more.

**Checked:** when the owner has a Personal Developer Instance.

### 19.5b The Create ServiceNow incident button

**What:** the Operator files a finished Report as an incident in the Contract's assignment group, once, from Slack or the console.

**Built (2026-11-23):**
- `file_servicenow`, one path for both surfaces, as `file_jira`: claim (`servicenow_at`, migration 0048), create, record the number and the `sys_id`, update the Slack thread.
- **Three fields and nothing else:** the short description (the summary on one line, 160 characters), the description (the full Report as plain text, redacted before it is cut at 4,000 characters, its last line never cut) and the assignment group.
- **One question sorts every answer: can ServiceNow have created it?**
  - No (a connection that never opened, any 3xx or 4xx): the claim is freed, and the message shows ServiceNow's `message` and `detail` on one line.
  - Maybe (a timeout, a 5xx, a 2xx without a usable number and id): the claim stays.
- **A redirect is never followed**, whatever the shared HTTP client does. *Why:* followed, the create would go elsewhere with the Contract's password.
- **An incident created outside the group is kept.** ServiceNow may drop a field the user may not set. The thread says to move it; freeing the claim would invite a duplicate.
- Only a number and an id of the expected form reach Slack and the link.
- Slack: a Create ServiceNow incident button with a confirm dialog, beside Create Jira issue. Each files only its own, and the parent shows both tickets.
- API and console: `servicenow` on an Investigation's page (the incident, its link, who is filing since when), `POST /api/v1/investigations/{id}/servicenow`, and the button on the page.
- `incidents_read` names the incident only when one was filed. Its description is unchanged.

**Tests:** 48 in `test_servicenow_incident.py`, and 2 in the console app: one Contract with Jira and ServiceNow where each button files only its own, the exact request, a double click, a refusal retried and no answer not, 20 answers sorted by whether a retry is safe, an incident left outside the group, a redirect not followed, the text (plain, redacted before the cut, its last line kept), the claim in the store, the console's page and route, and `incidents_read`. Isolation: bank's button clicked in acme's channel files nothing, and each Contract uses its own instance, user, password and group. 101 mutations, all caught. No eval rerun: no tool's name, description or schema changed. `make console-check` passes with the regenerated API types.

**Known limits:**
- No real instance has been written to. Unconfirmed, for the developer instance: whether a create can leave the group unset, the error body, the link to an incident, and ServiceNow's lengths for the two text fields (160 and 4,000).
- A refusal shown in the console is escaped as for Slack (`&lt;` for `<`), as Jira's is.
- An answer the Hub can't read as a new incident (a sign-in page with a 200) keeps the claim. Clearing `servicenow_at` in the database is the only reset.
- An incident left outside the group is said in the Slack thread and the log only, not in the console.
- No Contract field yet for a caller or a category an instance makes mandatory: the refusal says which.
- Filing sends no Outbound webhook event, as with Jira.

**Checked:** when the owner has a Personal Developer Instance.

## 19.6 Datadog and New Relic

**What:** triage only, through Datadog's official MCP server, as a remote vendor in the registry. New Relic is Deferred.

**Superseded (2026-12-06):** [ADR 0007](../adr/0007-integrations-are-the-hubs-own-code.md) ends Vendor servers. Datadog is built as a Builtin in [22.1](phase-22.md#221-datadog), and 19.6b is never committed. What 19.6's grill decided about Datadog's site, triage only and no write tools carries over; its login, toolset and snapshot decisions don't.

**Decided:**
- Sizings from their metrics would be a second metrics engine beside PromQL (`usage.py` is PromQL). That is Deferred until a client without Prometheus appears.

**Decided while building (grill, 2026-11-23, all recommended):**
- **What the grill found.** Both vendors' servers answer 401 to everything without a login, their tool list included (checked on both). The Hub took a schema snapshot with no credentials, and a vendor can't be in the registry without a snapshot.
- **Two slices.** 19.6a is what those facts already fix. 19.6b is Datadog's entry, on the snapshot from the owner's trial.
  - *Why:* the trial lasts 14 days. They go to the snapshot, the live check and the Scenario.
- **New Relic is Deferred**, until a client uses it. Its docs say:
  - "MCP isn't available to Free plan accounts";
  - a key login needs a toggle that is off by default, and the setup page warns that a key setup won't work as documented;
  - several tools are OAuth-only, and how a tool picks an account isn't said.
- **Datadog's login is one bearer token:** a personal or a service account's access token. Not the API key and application key pair.
- **Datadog's toolset is `core` only**, fixed in the registry. Another is added when a Scenario shows a gap.
- **For 19.6b, decided:**
  - The site is one of Datadog's seven documented ones.
  - Write tools are left out in the url, and a Contract may list the vendor's tools only as `read`.
- **For 19.6b, open until the snapshot exists:** the guide, the health check's tool, links, and what happens if Datadog's tools don't claim read-only. Every call would then need approval, and changing that is the owner's decision.

### 19.6a A remote vendor behind a login

**What:** what a vendor's remote server behind a login needs from the registry: a url for the Contract's site, the token as a header, and a snapshot taken with a login.

**Built (2026-11-23):**
- **A registry url may take `{VARIABLE}`.** Only a required, non-secret one, so the registry fixes its form.
  - The form is checked when the Contract loads and again when the url is built.
  - In a Contract it must be in plain `env`, never in `env_secrets`.
  - *Why:* the token follows the url, so a Contract never names a host freely.
- **`Bearer`:** the Contract's token as `Authorization: Bearer`.
- **`login` on a registry entry.** Its snapshot is taken with the vendor's own variables, out of the environment of whoever runs `squero integrations snapshot`.
  - Nothing else of that environment is passed on.
  - A snapshot that holds one of the vendor's secrets is refused.
  - A missing variable or a site of another form is one line and exit code 1, before any call.
- No vendor ever used it: Datadog became a Builtin (22.1), and slice 22.5 deleted this path with the registry, and `test_vendor_login.py` with it.

**Tests:** 30 in `test_vendor_login.py`: the registry's rules for a url, 6 sites of another form, the Contract's rules, the header on the wire and a refused login that never shows the token, a redirect to another host that is not followed, the snapshot's variables, a snapshot holding its token, the command. Isolation: two Contracts each reach their own site with their own token. 32 mutations, all caught. No eval rerun: nothing the model sees changed. No API change for the console.

**Known limits:**
- No registry vendor uses this yet, so nothing real has been called through it.
- A refused login shows as the vendor offering no tools, not as a 401. Health then fails on the missing tools.
- CI can't check a login vendor's snapshot for drift: it has no credentials. Only `--check` run by the owner does.
- The refusal of a secret in a snapshot matches the secret's exact value only. The owner still reads a snapshot before it is committed: a signed-in tool list may name an org.

## Live checks and owed items

- Grafana Cloud with `basic` auth (19.1a): owed, needs the owner's free account.
- Teams and Google Chat (19.4): owed, needs a Microsoft 365 or Google Workspace account.
- ServiceNow (19.5a and 19.5b): owed, needs the owner's free Personal Developer Instance. Then the recorded Scenario and its eval (a cost estimate and the owner's yes first).
- Datadog: moved to [22.1](phase-22.md#live-checks-and-owed-items).
