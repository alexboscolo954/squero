# Phase 22: Integrations as the Hub's own code

**In short:** Phase 22 replaces every Vendor server with a Builtin: the Hub calls Grafana's, Azure's, Google Cloud's and Datadog's APIs itself, as it already does for AWS, Jira and ServiceNow. The approval gate, the Hub's read and write list and isolation are not touched. Datadog goes first and replaces slice 19.6b. The registry and the schema snapshots are deleted last.

**Status:** grilled 2026-12-06. All 7 slices built (22.0, 22.1a, 22.1b, 22.2 and 22.3 on 2026-12-06, 22.4 on 2026-12-07, 22.5 on 2026-12-10). Released in 0.67.0 (2026-12-10). 22.1b's live checks wait for the owner's Datadog trial. 22.2's eval passed (6 of 6, 2026-12-06). 22.3 was recorded live and its eval passed (6 of 6, 2026-12-06); no trace could be read from the sandbox, with or without trace storage, and why is not established. 22.4 was recorded live and its eval passed (3 of 3, 2026-12-10).

**Goal:** no vendor's MCP server, binary or tool schema is left in the Hub. Every tool the model sees is one the Hub wrote. The decision is [ADR 0007](../adr/0007-integrations-are-the-hubs-own-code.md).

**Done when:** `servers/vendors.py`, `servers/snapshots/` and the two vendor binaries are gone. Every Scenario that used a Vendor server's tools is recorded again from a real system and passes. Each Builtin has an isolation test with two Contracts.

| Slice | What | Status |
|---|---|---|
| [22.0](#220-the-decision) | The decision: ADR 0007, the terms, this page | ✅ done |
| [22.1a](#221a-the-tool-surface-files) | Each Builtin's Tool surface as a committed file, and the test that compares it with the code | ✅ done |
| [22.1b](#221b-the-datadog-builtin) | Datadog as a Builtin, in place of 19.6b | ✅ built; live checks owed |
| [22.2](#222-grafana) | Grafana as a Builtin; `mcp-grafana` leaves the image | ✅ built |
| [22.3](#223-google-cloud) | Google Cloud as a Builtin; Google's remote MCP servers are no longer called | ✅ built, recorded live; traces owed |
| [22.4](#224-azure) | Azure as a Builtin; `azmcp` leaves the image | ✅ built, recorded live and evaluated |
| [22.5](#225-removal) | The registry, the `vendor` Contract block and the `squero integrations` command are deleted | ✅ done |

## Decisions (grill, 2026-12-06)

One round, ten decisions, all answers the recommended ones.

**Starting point:**
- Eight Builtins. Three call a vendor's REST API with `httpx`: `aws`, `jira`, `servicenow`.
- Three Vendor servers in the registry: `grafana` and `azure` (pinned binaries on the Hub) and `gcp` (Google's remote servers). A fourth, `datadog`, was built but never committed (19.6b).
- Five recorded Scenarios use a Vendor server's tools: two Grafana, two Google Cloud, one Azure.
- The owner's reference for the new shape: HolmesGPT and OpenSRE, which both call vendor APIs from their own code.

**Decisions:**

| # | Decision | Why |
|---|---|---|
| 1 | All four move: Grafana, Azure, Google Cloud, Datadog. The registry is deleted after the last one | Two frameworks cost more than one. The two binaries are still tools the Hub didn't write |
| 2 | The Builtin's shape as it is: an in-process MCP server per Integration. No new abstraction | The gate, the Relay's forwarding, the audit log and replay hang on it |
| 3 | No code is copied from HolmesGPT or OpenSRE (both Apache 2.0). Their endpoints and ideas are used, and they are credited | Their code depends on their own frameworks. This repo's rules mean a rewrite anyway |
| 4 | Fixed, typed tools, all on. A Contract's optional `tools: [names]` narrows them | Every tool is a read the Hub wrote. `aws` works this way |
| 5 | A typed Contract block per Integration. The `vendor:` block is refused at load once its slice ships, naming the new fields | `env` and `env_secrets` exist only because a subprocess needed variables |
| 6 | A tool keeps its name where the tool is kept. Its schema and output are the Hub's own. All five Scenarios are recorded again from real systems | Guides, Teachings and past Reports name these tools. A recording should hold what the new tool returns |
| 7 | Datadog's login is one access token, as a Bearer header. The API key and application key pair is refused | One secret, scoped read-only by Datadog |
| 8 | Few tools. Datadog: eight. Azure: about twelve, not 62. Grafana and Google Cloud: what their Scenarios use, plus traces | Each tool is code to test and keep working. A Scenario or a client asks for the next |
| 9 | Each Builtin's Tool surface is a committed file, checked by a test | A change the model sees then fails a test until the evals are rerun |
| 10 | A new Phase 22 with ADR 0007. 19.6b is superseded by 22.1 | It reverses decisions of Phases 4 and 5 |

**Also decided:**
- **Order:** Datadog, Grafana, Google Cloud, Azure, then the removal.
  - *Why Datadog first:* no Scenario to regress, and its trial has a clock.
  - *Why Azure last:* the widest surface.
- **No vendor SDK:** `httpx` and the standard library only.
- **New Relic stays Deferred.** Its reasons were its MCP server's. As a Builtin it would use New Relic's API, when a client uses New Relic.
- **Both paths run side by side** until 22.5. A Contract moves when its Integration's slice ships.
- **One release after 22.5**, unless the owner asks for one earlier.

## How the safety model carries over

| Property | Through a Vendor server | As a Builtin |
|---|---|---|
| Read-only | The vendor's own flag, the Hub's list, the credential's scope | No write request exists in the code. The Hub's list, and the credential's scope |
| The Hub's read and write list | The Contract's `tools` map | `ACCESS` in the module. Same code hides what isn't on it |
| The approval gate | `gated()` | `gated()`, not touched |
| Isolation | A subprocess with only its Contract's variables | One server per Contract, its credential in a closure, its host fixed |
| Code beside the secrets | A vendor's binary, with a restricted environment | None of a vendor's |
| What replay builds tools from | A schema snapshot | The real tool definitions, as for `aws` |
| A vendor that changes | `--check` shows a schema diff | Fixtures recorded from a real account, the Health probe, live checks |
| What the model sees changing | The snapshot's diff | The Tool surface file's diff |

**The one rule that loosens:** a Contract no longer has to name each tool (decision 4).

## 22.0 The decision

**What:** the decision written down, before any code.

**Built (2026-12-06):**
- [ADR 0007](../adr/0007-integrations-are-the-hubs-own-code.md). ADR 0002 points to it from its "Vendor MCP servers" section.
- `CONTEXT.md`: **Builtin**, **Vendor server** and **Tool surface**.
- This page. Phase 19's page marks 19.6b superseded. `decisions.md`'s Integrations row has the new decision.
- `AGENTS.md`'s recipe: a new Integration is a Builtin, and the registry takes no new vendor.

**Tests:** none. Docs only: no code, no tool and no prompt changed, so no eval rerun.

## 22.1 Datadog

Two slices. 22.1a gives every Builtin that exists its Tool surface file, so Datadog's tools arrive with theirs. 22.1b is the Datadog Builtin.

**Decided (second grill, 2026-12-06):** seven decisions, all answers the recommended ones. The first is the split itself; the other six are under [22.1b](#221b-the-datadog-builtin).

### 22.1a The Tool surface files

**What:** one committed file per Builtin with what the model sees of its tools, and a test that compares each file with the code.

**Decided:**
- **Its own slice, before Datadog** (grill). It covers the eight Builtins that exist.
- **A file holds each tool's name as mounted, its description and its input schema.** That is what a model is bound to. Annotations and the output schema stay out: the model doesn't see them.
- **Read the way the agent gets its tools:** through the Hub's list, so a hidden tool is not in a file.
- **One fixed Contract:** the replay's, with every Builtin and actions on. It is the widest surface, and a schema names the Contract's clusters and namespaces.
- **A schema's arguments keep the code's order.** The model sees that order too.

**Built (2026-12-06):**
- `squero.surface`: `build()` reads every Builtin's tools, `write()` files them, `stale()` names the Builtins whose file differs.
- `make surface` writes `tests/fixtures/surface/<builtin>.json`. Eight files, 28 tools.
- The test's failure says what to do: run `make surface`, commit the result, rerun the evals.
- `AGENTS.md`: the files are generated, and a changed file is the sign of step 5 (the evals).

**Tests:** 23 in `tests/test_surface.py`; 12 mutations, all caught. No eval rerun: no tool, description or schema changed.

**Known limits:**
- **The guides are not in the files.** A Builtin's guide is prompt text the model sees too; a change to one still means an eval rerun, and nothing fails to say so.
- **One Contract's shape only.** Prometheus without clusters and Kubernetes without actions offer other tools; their tests cover those, the files don't.
- **Vendor servers have no file.** Their schema snapshots did that job. The last one went in 22.4.
- **A tool is filed by its name's prefix.** Two Builtins named so that one starts the other's would need a better rule; none is.

### 22.1b The Datadog Builtin

**What:** a `datadog` Builtin over Datadog's API at the Contract's site. Triage only.

**Decided (first grill, 2026-12-06):**
- **Carried over from 19.6b:** the site is one of Datadog's seven. Sizings never come from Datadog's metrics. No tool that writes, runs code, reads end users' sessions (RUM) or reads notebooks.
- **The host** is `api.<site>`. The token goes there only.
- **The login** is one access token, a service account's or a personal one, as `Authorization: Bearer`. Datadog's docs say such a token needs no API key.
- **The token's scopes are the hard limit:** each product's read scope and nothing else.
- **Eight tools to start:** monitors, log search, log aggregation, metric query, metric search, span search, span aggregation, events.
  - Incidents, hosts and dashboards come when a Scenario shows a gap.

**Decided (second grill, 2026-12-06):**

| # | Decision | Why |
|---|---|---|
| 2 | The tools get the Hub's own names: `datadog_search_monitors`, `datadog_search_logs`, `datadog_aggregate_logs`, `datadog_query_metrics`, `datadog_search_metrics`, `datadog_search_spans`, `datadog_aggregate_spans`, `datadog_search_events` | Nothing committed uses the names of Datadog's MCP server. These say the system and the verb |
| 3 | The model writes Datadog's query strings; the Hub writes the rest of the request. No extra scope per Contract | A query language can't be narrowed safely by the Hub. The token's organization and scopes are the boundary |
| 4 | On a rate limit (429) the tool doesn't retry. It fails and says how many seconds until the limit resets | A retry holds the Investigation and spends the same limit. The agent can go on with other Evidence |
| 5 | Health is one monitors search. A Contract's `tools:` list must keep `search_monitors`, or the Contract is refused at load | The cheapest read every Datadog organization answers |
| 6 | No links to Datadog in a Report yet | A link is built from an answer's fields; real answers come first |
| 7 | The owner starts the trial once 22.1b is green on Datadog's documented shapes | The trial's 14 days then go to fixtures, the live read and the Scenario |

**Built without asking** (said in the grill):
- **How far back:** `minutes`, capped at 7 days, as `aws`.
- **Caps:** 50 rows by default and 100 at most; a log message cut at 1,000 characters; 20 metric series.
- **Aggregation:** a count, or one percentile or average of one measure, grouped by at most two facets.
- **An error** is its status and Datadog's message on one line, cut at 200 characters.
- **Seven sites, none of them the government ones.**
- **The setup guide advises a service account's token.**
- **The Contract block:** `name: datadog`, `site`, `token_secret`, and the optional `tools`.

**Built without asking** (found while building):
- **A `vendor:`, `env:` or `env_secrets:` field under `name: datadog` is refused**, naming the new fields. Datadog never was a Vendor server, so nothing committed breaks.
- **`search_metrics` filters names in the Hub.** Datadog's list of metrics takes tags, not a name. The older search by name is deprecated.
- **The guide names only the tools a Contract kept.**
- **A Scenario saved from a Contract with a `tools` list keeps the list**, so replay offers the same tools.
- **Each row's own attributes** go to the model as one line of JSON, cut at 500 characters. A metric series keeps its newest 300 points.
- **A timeout inside Datadog is said.** It answers with some of the rows; the tool's answer says they are not all.
- **`squero mcp datadog`** runs the server on its own, as for Jira and ServiceNow.

**Built (2026-12-06):**
- `servers/datadog.py`: the eight tools over Datadog's API with `httpx`. No SDK, and no code from HolmesGPT or OpenSRE.
- `contracts.py`: the `datadog` block. The API key and application key pair is refused at load.
- The Hub's list has every tool as a read, and each claims read-only: none needs approval.
- Health is one monitors search of one row.
- `tests/fixtures/surface/datadog.json`: its Tool surface.
- `docs/contracts.md`: [Datadog](../contracts.md#datadog), with setup, scopes, limits and errors.

**Tests:** 99 in `tests/test_datadog.py`, with two Contracts on two sites; 72 mutations, all caught. No existing eval was rerun: no Scenario uses Datadog, and no other Builtin's Tool surface changed.

**What the owner's 14-day trial is for:** fixtures recorded from real answers, one live read, the recorded Scenario and its eval (a cost estimate and the owner's yes first).

**Known limits:**
- **Built on Datadog's documented answers.** No real organization has been read. To confirm there: the time range as milliseconds, where a span's error and duration sit, and the size of the metric list.
- **Datadog's two pages disagree on the span limit:** 50 requests a minute, or 300 an hour. The tool says what the answer's header says.
- **Not checked:** whether a trial may create an access token.
- **No Scenario yet**, so no eval has seen these tools or their guide.
- The uncommitted 19.6b work is kept as a patch outside the repo, as a reference. Nothing of it is committed.

## 22.2 Grafana

**What:** a `grafana` Builtin over Grafana's HTTP API, in place of the `grafana` vendor (`mcp-grafana`). Loki's logs and Tempo's traces are read through Grafana's datasource proxy with the Contract's one service account token. A Report's links to Grafana are built by the Hub.

**Decided (grill, 2026-12-06, six decisions, all as recommended):**

| # | Decision | Why |
|---|---|---|
| 1 | The ten tools the two Scenarios use, with their names kept: `list_datasources`, three for Loki's labels and stats, `query_loki_patterns`, `query_loki_logs`, `search_tempo_traces`, `get_tempo_trace`, `list_tempo_attribute_values`, `generate_deeplink` | A Builtin starts with what a Scenario uses (ADR 0007). Guides, Teachings and past Reports name these tools |
| 2 | Loki and Tempo through Grafana's datasource proxy, with the one token. A datasource's uid counts only if Grafana's own list has it, of the type the tool reads | One credential per Contract, and the Hub never holds a datasource's address or login |
| 3 | `url` is `https://` only. Plain `http://` only for `localhost` and `127.0.0.1` | The token travels with every request. The demo's port-forward still works |
| 4 | `generate_deeplink` stays, as the Hub's own Link tool | The Operator opens what the agent saw. The link-tool rule already keeps every other URL out |
| 5 | `get_tempo_trace` returns a summary: root, total time, the 30 slowest spans with their attributes, every error span | A whole trace can be thousands of spans. The slow span and the error are the Evidence |
| 6 | One slice | The Builtin, the vendor's removal and the recordings can't ship apart: a Scenario names the tools |

Said in the grill as built without asking:

| What | Value |
|---|---|
| The block | `name: grafana`, `url`, `token_secret`, optional `org_id`, optional `tools` |
| Health | One read of the datasource list. A `tools` list must keep `list_datasources` |
| How far back | `minutes`, capped at 7 days |
| Log lines | 50 by default, 100 at most, each cut at 1,000 characters |
| Patterns, traces | The 20 most frequent patterns, 20 traces |
| Patterns without Loki's pattern ingester | The tool says so |
| An error | One line, cut at 200 characters, never the token. No redirect followed |
| A link | Only to the Contract's own Grafana |
| The `vendor: grafana` block | Refused at load, naming the new fields |

**Built without asking, beyond that list:**
- **A LogQL metric query is read too.** `query_loki_logs` gives its series: at most 20, each with its newest 300 points.
- **Error spans are bounded:** 50, with the rest counted. Decision 5 said every one; a trace of thousands of failed spans would not fit.
- **A span in a summary** has its parent's name, when it started after the trace began, and up to 20 attributes. An error span adds its status message and up to 5 events.
- **A name that goes into a path** (a label, a trace attribute, a trace id) is checked for its form and sent as one path segment. A datasource's uid too.
- **Every request is a GET.** Grafana's proxy takes the reads the tools need as GETs.
- **A link's time range is fixed** when it is built, so it shows the same data later. It opens Explore, for a Loki or a Tempo datasource; a trace's id opens that trace.
- **A missing trace and a missing pattern ingester have their own messages.** Both are a 404 from behind the proxy.
- **No answer in 30 seconds** says to narrow the query, not only that Grafana is unreachable.
- **`list_datasources`** gives uid, name and type only, and can keep one type or the names containing a text. At most 100.
- **Grafana's host counts as the Contract's own** in the check that shared Runbooks name no client.
- **The registry's link list is deleted** (`Spec.links`): no vendor has a Link tool now.
- **`squero mcp grafana`** runs the server on its own.

**Built (2026-12-06):**
- `servers/grafana.py`: the ten tools over Grafana's API with `httpx`. No SDK, and no code from `mcp-grafana`.
- `contracts.py`: the `grafana` block. A `vendor: grafana` block is refused under any name, naming the new fields.
- The Hub's list has every tool as a read, and each claims read-only: none needs approval.
- `generate_deeplink` is the Hub's one Link tool, when the Contract has it.
- **The vendor is gone:** its registry entry, its schema snapshot, its binary in the Dockerfile, and its drift check in hub-smoke and `make snapshots`.
- Both Scenarios recorded again through the Builtin, and `evals/record_grafana.py` rewritten for it.
- `tests/fixtures/surface/grafana.json`: its Tool surface.
- `docs/contracts.md`: [Grafana](../contracts.md#grafana), with setup, limits, errors and how to move a vendor block over.

**Tests:** 216 in `tests/test_grafana.py`, with two Contracts on two Grafanas; 190 mutations, all caught. Every line and branch of `servers/grafana.py` runs.

**Checked (2026-12-06), free, against a real Grafana:** the demo's LGTM image (`grafana/otel-lgtm:0.35.0`: Grafana 13.2.2, Loki, Tempo) with the demo's telemetry, run with Docker.
- **A service account with the Viewer role is enough:** it lists the datasources and reads Loki and Tempo through the proxy. A write through the proxy is refused by Grafana itself.
- **Tempo's paths behind the proxy** are the ones Tempo documents: `/api/search`, `/api/traces/<id>`, `/api/v2/search/tag/<name>/values`.
- All ten tools answered, and every refusal read as written.
- Both of these were listed as unchecked in the grill.

**Evals (2026-12-06):** the two Grafana Scenarios on the new recordings, three runs on `anthropic:claude-opus-5-5` at medium effort: 6 of 6 passed ([results](../development.md#grafana-as-a-builtin-2026-12-06)).
- 6 to 11 tool calls a run, against a budget of 12. Every Report kept one Evidence link.
- Only these two ran: their tools' schemas, answers and guide changed. No other Scenario sees Grafana, and no other Builtin's Tool surface changed.

**Known limits:**
- **Only Loki and Tempo.** `mcp-grafana`'s other tools are gone with it: Prometheus through Grafana (the `prometheus` integration reads it), dashboards, alert rules, Pyroscope.
- **Checked on one Grafana version, self-hosted.** Grafana Cloud and older versions are not checked.
- **The Scenarios were recorded outside kind:** the same image, flags and telemetry, with Docker in a cloud container.
- **Two requests per read:** the datasource list, then the read.
- **`logql` and `query`:** the Loki tools name their query `logql`, and the link names it `query`. In one eval run the model sent both to the link, was refused, and corrected itself.
- **A Grafana with anonymous access on** answers a wrong token as the anonymous user, so its Health can be green with a bad token.
- **A Contract with a `vendor: grafana` block stops loading** until it is rewritten. The Hub refuses to start on it, by design; [contracts.md](../contracts.md#moving-from-the-grafana-vendor) has the table.
- Grafana Alerting as an alert source (4.3d) is not a tool and didn't change.

## 22.3 Google Cloud

**What:** a `gcp` Builtin over the Cloud Logging, Cloud Monitoring and Cloud Trace APIs, in place of the `gcp` vendor (Google's three remote MCP servers). It reads one project, the Contract's, with a token the Hub mints from the Contract's service account key.

**Decided (grill, 2026-12-06, four decisions, all as recommended):**

| # | Decision | Why |
|---|---|---|
| 1 | One project per integration, fixed in the Contract block. The Hub puts it in every request, and the model can't name another | Through Google's servers the model passed `projects/<id>` itself. A project is the client's boundary, so the Hub holds it |
| 2 | Both metric tools stay: `list_timeseries` (a Monitoring filter with a small fixed aggregation) and `query_range` (PromQL) | The recorded runs used both. PromQL alone needs a metric's PromQL name, which is not its type |
| 3 | The Hub trims a log entry: when, severity, log, resource, payload cut at 1,000 characters. An audit entry is who did what to which resource, the result and the start of the request | The recorded answer was 52 KB for 22 entries. An audit entry of a deploy is about 5 KB, most of it the object's whole body |
| 4 | Both Scenarios are recorded live from a fresh sandbox project, then evaluated. Each spend is asked first | A recording should hold what the new tool returns from a real project, traces included |

Said in the grill as built without asking:

| What | Value |
|---|---|
| The tools | Seven, with their names kept: `list_log_names`, `list_log_entries`, `list_metric_descriptors`, `list_timeseries`, `query_range`, `list_traces`, `get_trace` |
| A trace | A summary, as Grafana's: root, total time, the 30 slowest spans, the failed spans |
| The block | `name: gcp`, `project`, `key_secret`, optional `tools` |
| The `vendor: gcp` block | Refused at load, naming the new fields |
| Health | One read of the project's log names. A `tools` list must keep `list_log_names` |
| Bounds | 7 days back, 50 entries (100 at most), 20 series, 20 traces |
| The token | The same read-only scopes, asked at Google's token endpoint only |
| The role MCP Tool User | No longer needed |
| The audit log as a Change | Guide text, as before |
| Links in a Report | None |

**Built without asking, beyond that list:**
- **The guide never names the project.** It says every call reads the client's one project.
- **`list_log_names` gives ids**, as a filter's `log_id("...")` takes them: without the project, decoded.
- **An audit entry with nothing sent** (a system event) shows the start of what came back instead.
- **A log filter goes in parentheses** after the Hub's own time bound, so an `OR` in it can't widen the time.
- **`list_timeseries`' step is set from the minutes asked**, in whole minutes: at most 60 points a series. `query_range`'s step is the same.
- **A distribution's point** is its count and mean. `align` takes `p50`, `p95` and `p99` for a percentile.
- **`list_traces` takes `order`:** the slowest first (the default) or the newest.
- **A failed span** is one with Cloud Trace's error labels, or an HTTP status label of 500 and over. At most 50 are shown, and the rest counted.
- **A bad key fails its own reads, not the Contract's load.** The key is read when a tool first needs a token.
- **A token is kept** in memory until a minute before it ends, per Contract. A 401 drops it.
- **A filter or a query is at most 2,000 characters.**
- **The project is one of the Contract's identifiers** in the check that shared Runbooks name no client.
- **`GoogleKey` moved** from `servers/vendors.py` to `servers/gcp.py`. The Bill and Google Managed Prometheus import it from there.
- **`Contract.gcp_vendor()` became `Contract.gcp()`.**
- **`squero mcp gcp`** runs the server on its own.

**Built (2026-12-06):**
- `servers/gcp.py`: the seven tools over Google's REST APIs with `httpx`. No SDK, and no call to Google's MCP servers.
- `get_trace` says when the project stores no traces (added after the live look found the sandbox without a `_Trace` bucket), so the model stops looking for an id.
- `contracts.py`: the `gcp` block. A `vendor: gcp` block is refused under any name, naming the new fields.
- The Hub's list has every tool as a read, and each claims read-only: none needs approval.
- **The vendor is gone:** its registry entry, its schema snapshot (17 tools), and its drift check in hub-smoke and `make snapshots`. No remote Vendor server is left in the registry.
- `evals/record_gcp.py` rewritten for the Builtin: it writes both Scenarios, with traces.
- Both Scenarios recorded again through the Builtin, live, from a sandbox project.
- `tests/fixtures/surface/gcp.json`: its Tool surface.
- `docs/contracts.md`: [Google Cloud](../contracts.md#google-cloud), with the service account, limits, errors and how to move a vendor block over.

**Tests:** 180 in `tests/test_gcp.py`, with two Contracts on two projects, each with its own key; 150 mutations, all caught. Every line and branch of `servers/gcp.py` runs. The three tests of a remote Vendor server moved to `tests/test_vendor_remote.py` (deleted in 22.5).

**Checked (2026-12-06), free:**
- Every request's method, path and parameters against Google's API discovery documents (Logging v2, Monitoring v3 and v1, Cloud Trace v1).
- The answers recorded from the sandbox on 2026-10-18 are in those APIs' own shapes. Passed through the Builtin, the log answer is 21,567 characters, down from 52,453.

**Checked live (2026-12-06), in a sandbox project:** a Cloud Run service `checkout` with a good revision (120 requests, all 200) and one with a 1 ms timeout (240 requests, all 503), read through the Builtin with a service account holding the three roles.
- **Six of the seven tools answered** as written: log names, log entries, metric descriptors, time series, PromQL and the trace list.
- **The three roles are enough.** No MCP Tool User.
- **The log answer is 30,148 characters for 42 entries.** Who deployed first shows at character 15,788, past the output cap of 8,000: `gcp-who-deployed` needs `read_more` again.
- **Cloud Trace returned no traces**, here and in a second run with trace storage (see **Known limits**).
- Billing was linked for about 25 minutes and unlinked again. The service, the service account and its key were deleted. Cloud Run's free tier should cover it; the cost was not measured.
- The recording holds only the fakes: the project, its number, the deployer, the service account and the service's hosts were mapped, and each file was read before it was committed.

**Evals (2026-12-06):** the two Google Cloud Scenarios on the live recording, three runs on `anthropic:claude-opus-5-5` at medium effort: 6 of 6 passed ([results](../development.md#google-cloud-as-a-builtin-2026-12-06)).
- 3 to 6 tool calls a run, against budgets of 12 and 8. Every run called `read_more`.
- Only these two ran: their tools' schemas, answers and guide changed. No other Scenario sees Google Cloud, and no other Builtin's Tool surface changed.

**Known limits:**
- **No trace has been read from a real project**, in two live checks (2026-12-06). The Scenarios hold an empty `list_traces` answer and leave `get_trace` out.
  - **First check, no trace storage.** Cloud Trace stores spans in an observability bucket named `_Trace`. Cloud Run's own request traces don't create it: Google stores them only once it exists ([Trace storage overview](https://docs.cloud.google.com/trace/docs/storage-overview)). The sandbox had none: Cloud Run marked 122 of the run's 392 requests as sampled, and Cloud Trace answered their ids with `404 ... _Trace bucket not found in project ...`.
  - **Second check, with trace storage.** The Observability API was enabled and `_Trace` created in `us` before the service was deployed. Of 360 requests Cloud Run marked 40 as sampled. `list_traces` still returned none over 20 minutes, and a sampled id answered `404 Trace not found`, 18 minutes after its request. Thirty more requests, sent 25 minutes after the bucket was created, were not readable either.
  - **Why is not established.** Google lists one known issue that fits: spans written through the Telemetry API can't be read through the Cloud Trace API ([troubleshooting](https://docs.cloud.google.com/trace/docs/troubleshooting)). Whether Cloud Run's own spans are written that way was not checked, nor whether they show in Trace Explorer.
  - **Reread, 15 hours later (2026-12-07 14:03 UTC), read-only.** Three ids that the second check's request logs mark as sampled, all sent after the bucket was created, still answer `404 Trace not found`. The `_Trace` bucket is still listed. So the traces did not just arrive late. The two reads of the trace list were refused by a rate limit (429, on the caller's shared read quota, not the project's), so whether the project holds any trace at all was not seen. Billing was unlinked 30 minutes after the bucket was created; whether that drops spans not yet stored is not known. No further reread is planned.
  - So `list_traces` and `get_trace` rest on Cloud Trace's documented shapes only, and may not see the traces Cloud Run itself makes.
- **A project without trace storage lists no traces, and nothing says why.** `list_traces` answers with an empty list, as Google does. Only `get_trace` can tell: Cloud Trace answers it with `_Trace bucket not found`, and the tool then says `this project stores no traces` in place of `no trace ... in this project`.
- **`gcp-who-deployed` depends on thirty errors coming before the audit entries.** With the ten the first, derived copy had (the October answers passed through the Builtin), the trimmed audit entries started inside the output cap and `read_more` was not needed.
- **The eval exercised the log tool only.** The model called `list_timeseries` once in six runs and the trace tools never, so the metric and trace tools' answers have not been judged by a model.
- **An audit entry shows the first 1,000 characters of what was sent.** In the recorded deploy, the changed setting (`UPSTREAM_TIMEOUT_MS`) is about 1,450 characters into a system event's body, so it is not shown. The entry still says who deployed, what and when; the service's own logs show the timeout.
- **One project per Contract.**
- **The trace tools' tests use the shapes Cloud Trace documents**, not recorded ones.
- **A Contract with a `vendor: gcp` block stops loading** until it is rewritten. The Hub refuses to start on it, by design; [contracts.md](../contracts.md#moving-from-the-gcp-vendor) has the table.
- **The registry still holds its remote-vendor code** (urls, login, `Reasons`), now unused. It went with the registry in 22.5.

## 22.4 Azure

**What:** an `azure` Builtin over Azure Resource Manager and the Log Analytics query API, in place of the `azure` vendor (Azure's MCP server, `azmcp`). It reads one subscription, the Contract's, with a token the Hub asks for with the Contract's app registration.

**Decided (grill, 2026-12-07, five decisions, all as recommended):**

| # | Decision | Why |
|---|---|---|
| 1 | One subscription per integration, fixed in the Contract block. The Hub puts it in every request, and refuses a resource id of another | A subscription is the client's boundary, so the Hub holds it |
| 2 | One tool, `resource_get`, reads a resource by its id, for a fixed list of types. Other types are refused | `azmcp` had a read for each product. A list keeps out the types whose body may hold more than settings |
| 3 | Log queries stay: `monitor_workspace_list` and `monitor_workspace_log_query`. The model writes KQL; the Hub fixes the workspace, the time span and the row limit | Logs are where an app says why it fails. The activity log only says that something changed |
| 4 | The Hub trims answers: an activity log entry is when, operation, status, level, who, resource and a message cut at 1,000 characters; a resource's properties are cut at 4,000 | The recorded activity log was 12 KB for 11 entries, with the caller's claims and the HTTP request already left out by the recorder |
| 5 | The Scenario is recorded live in an Azure sandbox, then evaluated. Each spend is asked first | A recording should hold what the new tools return from a real subscription, logs included |

Said in the grill as built without asking:

| What | Value |
|---|---|
| The tools | Ten: `group_list`, `group_resource_list`, `resource_get`, `monitor_activitylog_list`, `monitor_metrics_definitions`, `monitor_metrics_query`, `monitor_workspace_list`, `monitor_workspace_log_query`, `resourcehealth_availability-status_get`, `resourcehealth_health-events_list`. Nine keep `azmcp`'s names; `resource_get` is new |
| The block | `name: azure`, `tenant`, `client_id`, `subscription`, `client_secret_secret`, optional `tools` |
| The `vendor: azure` block | Refused at load, naming the new fields |
| Health | One read of the subscription's resource groups. A `tools` list must keep `group_list` |
| Bounds | 7 days back, 50 entries or rows (100 at most), 20 series of 60 points |
| Hosts | `login.microsoftonline.com`, `management.azure.com`, `api.loganalytics.azure.com`. Public Azure only. The log token is asked under the API's older name, `api.loganalytics.io` (see **Checked live**) |
| Dropped | Advisor, quotas, App Service deployments and diagnostics, database parameters and schemas, storage containers and tables, health models, web tests |
| The Bill and Azure Monitor's Prometheus | They follow the new block |
| `azmcp` | Out of the Dockerfile, the Makefile, hub-smoke and the snapshots |

**Built without asking, beyond that list:**
- **A resource is named by its whole id**, as `group_resource_list` gives it. The Hub checks its form and its subscription, and sends its own spelling of the path.
- **`resource_get`'s API version is asked from Azure**, once for each type: the type's default, else its newest that is no preview. No table of versions is kept in the code.
- **Sixteen types**, not about fifteen: a SQL server and its databases are two.
- **A workspace must be one the subscription lists.** The Hub asks for the list when it meets an id it hasn't seen.
- **A KQL query that names another source is refused:** `workspace()`, `app()`, `resource()`, `cluster()`, `database()`, `adx()`, `arg()`, `externaldata`. The check is by the query's words; the app's role is the real limit.
- **The Hub ends a query with its own row limit** (`| take`), one more than asked, to say when there was more.
- **Only the first page of a list is read.** `more` says when there was another.
- **A name with a space or a letter outside ASCII is refused**, in a resource group or a resource.
- **Extra arguments:** `type` on a group's resources, `search` on metric definitions, `aggregation` and `split_by` on metrics.
- **Resource health takes a resource, a group or nothing** (the whole subscription), the unavailable ones first.
- **Service health events** are of the last day by default.
- **A refused app shows the login's error and Entra's code only.** Entra's description quotes the tenant and the app, so it is left out, as for a Prometheus token (slice 19.1c).
- **A bad secret fails its own reads, not the Contract's load.** A token is asked when a tool first needs one.
- **Two tokens**, one for Resource Manager and one for the logs, each kept in memory until a minute before it ends, per Contract. A 401 drops it.
- **An error is cut at 200 characters; a KQL query is at most 4,000.**
- **The tenant, the app and the subscription must be GUIDs**, checked when the Contract loads. They are the Contract's identifiers in the check that shared Runbooks name no client.
- **`Contract.azure_vendor()` became `Contract.azure()`.** An `auth: azure` Prometheus without the `azure` integration is still refused at load.
- **`make snapshots` and hub-smoke's drift check are gone now**, not in 22.5: no vendor is left to check.
- **`squero mcp azure`** runs the server on its own.

**Built (2026-12-07):**
- `servers/azure.py`: the ten tools over Azure's REST APIs with `httpx`. No SDK, and no call to `azmcp`.
- `contracts.py`: the `azure` block. A `vendor: azure` block is refused under any name, naming the new fields.
- The Hub's list has every tool as a read, and each claims read-only: none needs approval.
- **The vendor is gone:** its registry entry, its schema snapshot (62 tools), its binary in the Dockerfile, and its drift check in hub-smoke and `make snapshots`. The registry is empty and `servers/snapshots/` no longer exists.
- The Bill (`billing.py`) and Azure Monitor's Prometheus token (`usage.py`) read the app from the new block.
- `evals/record_azure.py` rewritten for the Builtin: it calls all ten tools, and the log query if the subscription has a workspace.
- The Scenario recorded live through the Builtin (2026-12-10, see **Checked live**). Until then it was the sandbox answers of 2026-10-18 passed through the Builtin (see **Checked**).
- **The log token's scope changed after the live read (2026-12-10):** `https://api.loganalytics.io/.default`, in place of the host's own name.
- `tests/fixtures/surface/azure.json`: its Tool surface.
- `docs/contracts.md`: [Azure](../contracts.md#azure), with the app registration, limits, errors and how to move a vendor block over.

**Tests:** 501 in `tests/test_azure.py`, with two Contracts on two subscriptions, each with its own app; 247 mutations, all caught (six needed a new test first, and one showed a line Python 3.12 no longer needs). The log token's new scope: three more mutations, all caught, by five tests. Every line and branch of `servers/azure.py` runs. The Bill's and Azure Monitor's tests moved to the new block.

**Checked (2026-12-07), free:**
- Every request's path, parameters and answer shape against Microsoft's REST reference: resource groups, a group's resources, a resource by id, providers, the activity log, metrics and their definitions, resource health, the workspace list and service health events.
- The sandbox answers of 2026-10-18 were in `azmcp`'s own shape, not Azure's. They were rebuilt as Azure's REST answers, with only the fields the recording held, and passed through the Builtin. The activity log answer is 3,533 characters, down from 12,052.

**Checked live (2026-12-10), in a sandbox subscription:** a Linux App Service web app on a B1 plan, with a Log Analytics workspace for its console logs. It answered 200 to 165 requests, then its startup command was set to `node missing.js` at 02:20 UTC and it answered 503. It was read through the Builtin with an app registration holding Reader on the subscription.
- **Nine of the ten tools answered** as merged. The three things the reference had not settled all held: the activity log's field list takes `caller`, the workspace list answers at 2023-09-01 and the service health events at 2022-10-01.
- **The log query failed, at the token.** The login refused the scope `https://api.loganalytics.azure.com/.default`: `400 invalid_resource`, `AADSTS500011`. The sandbox's directory knows the Log Analytics API only under its older name.
  - The scope `https://api.loganalytics.io/.default` worked, with the same host for the query. Microsoft's own client-credentials example asks for that scope ([Access the API](https://learn.microsoft.com/azure/azure-monitor/logs/api/access-api)).
  - **The Builtin now asks for that scope.** The host is unchanged.
  - **The recording was made before that fix was committed.** The recorder ran from `main` with that one value set in memory. Nothing else differed, and no answer holds the scope.
- **The log query's answer is as the Builtin reads it:** `tables`, each with `name`, `columns` and `rows`.
- **Reader is enough** for all ten tools, the log query included.
- **The activity log answer is 17 entries in 5,586 characters.** Eleven carry who did it. The six without are the service's own `CreateWebSite` and `UpdateWebSite` events.
- **The metrics show the change:** `Http2xx` 40, 82 and 51 in the five-minute buckets up to 02:19, then none; `Http5xx` 17, 64, 48 and 14 from 02:19 on.
- **The console logs say why:** `Error: Cannot find module '/home/site/wwwroot/missing.js'`, among the 30 newest rows.
- **Resource Health did not see the failure.** It reported the app `Available` 18 minutes after the change, while every request failed.
- East US refused a B1 plan (the subscription's quota there is 0), so the run was in Central US. B1 was $0.018 an hour; the run stayed under $0.05. Everything created was deleted and checked afterwards. `Microsoft.OperationalInsights` stays registered in the sandbox.
- The recording holds only the fakes: the subscription, tenant, app registration, workspace id, caller, host names and every address were mapped, and the file was read before it was committed.

**Evals (2026-12-10):** the Azure Scenario on the live recording, three runs on `anthropic:claude-opus-5-5` at medium effort: 3 of 3 passed ([results](../development.md#azure-as-a-builtin-2026-12-07)).
- `bad_config` in every run, in 6 tool calls against a budget of 12. Every Report names `node missing.js` and the config write at 02:20.
- Only this Scenario ran: its tools' schemas, answers and guide changed. No other Scenario sees Azure, and no other Builtin's Tool surface changed.

**Known limits:**
- **Read from one real subscription, once.** One tenant, one region, one kind of resource.
- **Whether the newer scope (`api.loganalytics.azure.com`) works in other tenants was not checked.** The Builtin asks for the older one everywhere. Microsoft says it stays supported; if it is ever retired, the log query fails with the login's error and the other nine tools go on.
- **A service health event's own fields are still unseen live.** The sandbox had no event, so the list was empty. That tool rests on Microsoft's reference.
- **The eval judged six of the ten tools:** the group's resources, the activity log, a resource, the metrics, the workspace list and the log query. No run called `group_list`, the metric definitions or the two health tools.
- **Resource Health can say `Available` for an app that fails every request**, as it did here. Its answer is passed on as it is; nothing in the guide warns the model.
- **The recorder does not map a web app's addresses and host names by itself.** They were added by hand for this recording (`SQUERO_SCRUB`): Resource Manager returns 26 IPv4 and 28 IPv6 addresses in a web app's properties, and the name of Azure's scale unit. The recorder refuses only the values it was told about.
- **A web app's startup command is not read.** It is in the app's `config`, a resource of its own, which `resource_get` doesn't read. As before, the activity log says the config was written, not what it became.
- **A Container App's plain environment values are in its properties.** They pass through the Hub's redaction like any tool answer. No type on the list returns a key or a secret's value on a read.
- **One subscription per Contract, and public Azure only.**
- **A name with a space, or a letter outside ASCII, can't be read.**
- **A Contract with a `vendor: azure` block stops loading** until it is rewritten. The Hub refuses to start on it, by design; [contracts.md](../contracts.md#moving-from-the-azure-vendor) has the table.
- **The registry's code is still there**, empty and unused: the `Vendor` block, the proxies, `squero integrations snapshot`. It went in 22.5.

## 22.5 Removal

**What:** what no Integration used any more is deleted: the registry of Vendor servers, the `vendor` Contract block and the `squero integrations` command. A Contract can name only a Builtin.

**Decided** (the owner, 2026-12-10):
- **An old `vendor:` block still gets an error that helps.** For `datadog`, `grafana`, `gcp` and `azure` it names the Builtin's fields, under any `name`.
  - *Why:* a Contract written before Phase 22 should say what to write, not only that it is wrong.
  - Datadog is new on that list. Before, it got that error only under the name `datadog`.
- **One slice,** not one per file. Nothing deleted here ran in production.
- **One release after it,** 0.67.0. It does not wait for Datadog's live checks. Tagged the same day: the image and the chart were published, signed and verified in the tag run.

**Built without asking:**
- **Any other `vendor:` is refused** with `the Hub runs no vendor's MCP server (ADR 0007)` and the Builtins' names. Before, it was `isn't in the Hub's registry`.
- **An entry that is not a block** (a bare name, a number) is refused as that. Before, it read as `unknown integration None`.
- **A Builtin's block with a stray `vendor:` field** is read as that Builtin's, and refused by it: with its own error where it has one (the four above), as an extra field elsewhere.
- **A Scenario saved with a `vendor:` block can't be replayed.** It gets the same error. No committed Scenario has one.
- **`agent.build_mcp`'s `snapshots` flag is now `replay`.** It only says that past incidents and Sizings are offered without a database, as a Scenario's replay needs.
- **Every Health check reads through a tool.** "It started and lists its tools" was a check only a vendor had.
- **The shared-files check no longer collects a vendor's variables.** [contracts.md](../contracts.md) now lists what it collects for Google Cloud and Azure, which 22.3 and 22.4 added.

**Built:**

| Deleted | What it was |
|---|---|
| `servers/vendors.py` (264 lines) | The registry (empty since 22.4), the proxies to a subprocess and to a remote server, the login path of 19.6a, `capture` and `drift` |
| `Vendor` and `Probe` in `contracts.py` | The `vendor` block and its Health check |
| `squero integrations snapshot` | The command that saved a vendor's tool schemas. `integrations` had no other subcommand |
| `tests/test_vendor.py`, `test_vendor_login.py`, `test_vendor_remote.py`, `tests/fixtures/vendor_server.py` | The registry's tests and the fake vendor they ran |
| One isolation test | A vendor subprocess saw only its own Contract's secrets. The subprocess is gone |

- **New in `contracts.py`:** `Unknown`, what a block that is no Builtin's is read as, only to be refused, and `MOVED`, the four vendors with a Builtin.
- **Kept and moved:** the five Link tests are now `tests/test_links.py`. The Link rule is the Hub's, not a vendor's.
- **Kept:** the "lying tool" safety tests in `tests/test_agent.py`. They ran in process and behind the fake vendor. The run in process stays.
- **Docs:** `CONTEXT.md` (Vendor server), [contracts.md](../contracts.md#no-vendors-mcp-server) (the section is now the four errors), `AGENTS.md`'s map and recipe, a note on ADR 0002 and ADR 0007.
- The repo is about 1,200 lines shorter: 1,608 removed, 396 added.

**Tests:** 20 in `tests/test_no_vendor.py` and 6 in `tests/test_links.py`; 22 mutations, all caught (two needed a new test first).
- **The full suite has 42 fewer tests,** 3,755: 68 went with the registry (65 in its three files, 2 runs behind the fake vendor, 1 isolation test) and 26 are new.
- **No isolation test is added.** The slice adds no tool and no state: a refusal at load reads one block. Each Builtin keeps its own, with two Contracts.
- **No eval.** No tool, description, schema or prompt changed: the Tool surface files are untouched and their test passes.
- **No API or console change:** the regenerated `console/openapi.json` is the committed one, byte for byte, and the console's types are made from it.

**Known limits:**
- **A Contract with any `vendor:` block stops loading,** and the Hub refuses to start on it. By design, and already true for the three vendors since 22.2 to 22.4.
- **The pages of Phases 4, 5 and 19 describe the registry as it was.** They are history, and their test files are gone.
- **No Builtin has a Link tool.** The Link rule and its tests stay for the next one.

## Live checks and owed items

- Datadog (22.1b): fixtures from real answers, a live read, then the recorded Scenario and its eval (a cost estimate and the owner's yes first). All inside the owner's 14-day trial.
- Grafana (22.2): done. The two Scenarios were recorded again from the demo's LGTM image, and their eval passed (2026-12-06).
- Google Cloud (22.3): recorded live, and the eval of both Scenarios passed (2026-12-06). Owed: a trace read from a real project. Two live checks read none, the second with trace storage in place (see 22.3's **Known limits**). A reread 15 hours later found the sampled ids still missing, so it was not slow ingestion. No further paid run until the cause is known.
- Azure (22.4): done. The Scenario was recorded live in an Azure sandbox through the Builtin, logs included, and its eval passed (2026-12-10). The live read found one bug, the log token's scope, fixed the same day.
