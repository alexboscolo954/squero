# Contracts

**In short:** a Contract is one client engagement, a directory in your private contracts repo.
The Hub runs every Contract it finds in `SQUERO_CONTRACTS_DIR`, and keeps each one's tools, data and notifications apart.
This page covers the layout, secrets, alert rules and each integration a Contract can turn on.
Fields for the cluster agents are in [client-cluster.md](client-cluster.md), optimizer fields in [optimizer.md](optimizer.md), and `model:` and `monthly_budget_usd:` in [running-the-hub.md](running-the-hub.md#model-and-cost).

- [Layout and secrets](#layout-and-secrets)
- [Related alert groups](#related-alert-groups)
- [Masking](#masking)
- [GitOps](#gitops)
- [Jira](#jira)
- [ServiceNow](#servicenow)
- [Scheduled Checks](#scheduled-checks)
- [Deploy verification](#deploy-verification)
- [Similar incidents](#similar-incidents)
- [Teachings](#teachings)
- [Datadog](#datadog)
- [Grafana](#grafana)
- [Google Cloud](#google-cloud)
- [Azure](#azure)
- [No vendor's MCP server](#no-vendors-mcp-server)
- [AWS](#aws)

## Layout and secrets

A Contract is a directory in your **private** contracts repo. It never lives in this repository ([ADR 0003](adr/0003-contract-data-in-private-git.md)).

Each Contract directory holds:

| File or folder | What it is |
|---|---|
| `contract.yaml` | The Contract's config |
| `secrets.sops.yaml` | Its secrets, SOPS-encrypted, with one age key per Contract |
| `runbooks/` | Its own Runbooks |

### Shared knowledge

- Runbooks in `shared/runbooks/` are Shared knowledge for every Contract.
- A Contract's own Runbook wins on a name clash.
- A general lesson is a Runbook with no `alerts:`. The agent finds it with `search_runbooks`.

### The Shared knowledge check

Shared knowledge must hold no client data. Two places enforce this:

- `squero contracts validate`;
- the Hub, at startup.

Both refuse any file under `shared/` that names a Contract. A name counts as a match as a whole word, ignoring case. The names checked are:

- the Contract's id or name;
- a kube context;
- the host of an integration URL;
- its Jira project;
- its Slack channels;
- its AWS key id;
- its Google Cloud project;
- its Azure subscription, tenant and app.

The error says which line and what it names. It never prints the value.

**Not checked:** namespaces, cluster names, terms under 4 characters, and generic hosts. Generic hosts are those with no dot (like `prometheus` or `localhost`), an IP, or a cluster-local `*.svc`. They would match every client's text.

*Why:* the check catches a copied name. It does not catch an IP address or a person.

### Before you upgrade the Hub

Before you upgrade the Hub to a version with this check:

- Run `squero contracts validate` on the contracts repo, with the new image.
- A shared file that names a Contract stops the Hub at startup, the same way an invalid Contract does.
- So the check catches a copied name, not an IP address or a person.

### What the agent can do with the repo

- The agent has no write path to the contracts repo.
- Its tools only read. The two opt-in Kubernetes actions act on the cluster, not on files.
- No tool takes a file path. A Runbook is read by name.
- Both deploys mount the contracts repo read-only.

### Credential plugins

A kubeconfig whose user runs a credential plugin is refused. This covers:

- `exec`, as EKS, AKS kubelogin and GKE use;
- an `auth-provider`.

The kubeconfig is accepted only if that cluster sets `allow_exec: true`.

*Why:* the plugin would run on the Hub, next to every other Contract's secrets ([ADR 0002](adr/0002-hub-and-relay.md)).

### Naming clusters

- Name each cluster as your alerts' `cluster` label does.
- The agent passes that label as the tools' `cluster` argument.
- A tool refuses any cluster or namespace outside its Contract.
- [`demo/contracts`](../demo/contracts) shows the layout, with two synthetic Contracts and their test-only keys.

### Secrets with SOPS

Run these from the contracts repo root. SOPS looks for `.sops.yaml` in the current directory.

```bash
brew install sops age
age-keygen -o ~/.config/sops/age/acme.agekey   # one key per Contract, kept outside the repo
# add a creation rule for acme/secrets.sops.yaml with its public key to .sops.yaml
sops edit acme/secrets.sops.yaml               # create or edit the secrets
sops updatekeys acme/secrets.sops.yaml         # after changing acme's key in .sops.yaml
cat ~/.config/sops/age/*.agekey > ~/.config/sops/age/keys.txt
SOPS_AGE_KEY_FILE=~/.config/sops/age/keys.txt squero contracts validate .
```

- `validate` reports every problem as `path: field: message`.
- It never prints a secret value.

### Alert tokens

- Each Contract's Alertmanager posts to `/contracts/<id>/alertmanager`, with its own token.
- `contract.yaml` holds only the token's SHA-256, in `webhook_token_sha256`.
- `squero contracts new-token` prints a token and its hash line.
- Two Contracts can't share a token.
- No Contract's token can equal the approver token.

## Related alert groups

A new Alert group can join an open Triage of the same Contract. It does not start its own Triage in that case.

### When a group joins

A new group joins when all of these hold:

- they share a match label, and
- no scope label differs.

An **open Triage** is one that:

- has an Alert group that still fires;
- started within the window (30 minutes, `SQUERO_RELATED_WINDOW_MINUTES`);
- did not fail or get refused.

### The label rules

| Rule | What it means |
|---|---|
| Scope labels | `cluster` and `namespace`. A scope label present on both must be equal. |
| Match labels | `service`, `service_name`, `app`, `deployment`. At least one must be equal. |
| Sharing a scope | Sharing a scope label never joins two groups on its own. One namespace often holds unrelated services. |

- The new group is compared with each Triage's own Alert group.
- It is never compared with the groups already related to that Triage.
- With several candidates, the most shared match labels win. Ties go to the newest Triage.
- A group never joins its own Triage. A re-sent group with a new Alert still starts a new one.

### What joining does

- The group is recorded.
- Its re-sends count as duplicates of that Triage.
- It is posted in the Triage's Slack thread, flagged when its severity is higher.
- It is listed on the console page.
- It is not in the Client report.
- Only the Triage's own Alert group makes its Proposed actions Stale.

### Triage separately

With Slack buttons on, the post has a **Triage separately** button. Only the Operator can press it.

- The group gets a Triage and a thread of its own, once.
- The budget applies. Over budget, nothing starts and the button stays.
- From then on, the group belongs to that Triage. Its re-sends, its resolution and its Stale rule follow that Triage.
- The two groups don't join each other while that Triage is within the window. A later incident may join them again.
- A group that resolved before the click is not tracked. Its Triage starts as if it still fired.

### Config

```yaml
related:
  scope_labels: [cluster, namespace]
  match_labels: [service, service_name, app, deployment]   # [] turns joining off
  window_minutes: 30
```

| Field | Example | What it does |
|---|---|---|
| `scope_labels` | `[cluster, namespace]` | Labels that must be equal on both groups, when both carry them |
| `match_labels` | `[service, service_name, app, deployment]` | At least one must be equal. `[]` turns joining off |
| `window_minutes` | `30` | How long after a Triage starts a group can still join it. Overrides `SQUERO_RELATED_WINDOW_MINUTES` |

## Masking

A Contract's Data policy decides what may reach the LLM.

- Without a Data policy, nothing is masked.
- Secrets are still redacted for every Contract.

### Config

With `data_policy.mask`, the client's identifiers become placeholders before every model call. They come back in what the model answers.

```yaml
data_policy:
  mask:
    terms: [acme.internal, Acme]   # whole words, any case; a domain covers its subdomains
    emails: true                   # the default
    ips: true                      # the default; not loopback, 0.0.0.0 or a time like 12:30:45
```

| Field | Default | What it does |
|---|---|---|
| `terms` | not set | Whole words to mask, any case. A domain also covers its subdomains |
| `emails` | `true` | Masks email addresses |
| `ips` | `true` | Masks IP addresses. Not loopback, not `0.0.0.0`, not a time like `12:30:45` |

### What the model sees

The model sees placeholders in this form:

- `<host-3f9a1c2e>`
- `<name-…>`
- `<email-…>`
- `<ip-…>`

How each placeholder is built:

- It is an HMAC of the value.
- The key is the Contract's own `mask-key` secret, in its `secrets.sops.yaml`.
- `squero contracts validate` refuses a mask without that key.

What that gives you:

- A host reads the same in every Run of that Contract.
- The same host reads differently in any other Contract.
- A key rotation changes only that Contract's placeholders.

### What is masked, and where

Only the wire is masked. One model-call middleware does this:

- It masks the messages, the system prompt (Teachings included) and the tool definitions, just before the provider gets them.
- It unmasks the reply, the tool-call arguments and the structured Report, before anything else sees them.

What stays real:

- Tools run on the real names.
- The state, checkpoints, stored tool calls, Reports, Slack, Client reports, Jira, ServiceNow and the console hold the real values.

Also masked the same way:

- Questions;
- Checks;
- the Teaching drafter;
- the Report embeddings.

Kubernetes names are different. Namespaces, pods and Workloads are masked only when a term names them. They are the agent's best clues.

### When the model gets a placeholder wrong

- The system prompt tells the model to copy each placeholder whole.
- Haiku once shortened one to `<host>`.
- A placeholder the model shortens or invents stays as written.

### Checking it works

- The console's Investigation page says how many values each kind masked for the LLM.
- Example: "Masked for the LLM: 3 hosts, 1 email".
- So a term that never matches shows.
- A masked term also counts as one of the Contract's names for the Shared knowledge check.

### Scenarios

- Scenarios take a `data_policy:` too.
- `dependency-bad-rollout-masked` is `dependency-bad-rollout` with the host that the failing calls go to masked.

## GitOps

A cluster's `gitops_namespaces` are where `recent_changes` reads GitOps objects. An example is `[argocd, flux-system]`.

### What is read

| Kind | API version | Note |
|---|---|---|
| ArgoCD Applications | `argoproj.io/v1alpha1` | |
| Flux Kustomizations | `kustomize.toolkit.fluxcd.io/v1` | |
| Flux HelmReleases | `helm.toolkit.fluxcd.io/v2` | Flux 2.3 or later |

- An older API version shows nothing.
- A controller that isn't installed shows nothing.
- No other tool may name these namespaces.

### Which objects are shown

These namespaces are shared with other teams. So an object is shown only when every namespace it deploys into is one of the cluster's `namespaces`:

- **Application:** its destination, and every namespaced resource in its status.
- **Kustomization:** its target and inventory.
- **HelmRelease:** its release namespace, history and inventory.

Never shown:

- an object whose namespaces can't be told;
- an object that deploys to another cluster. That means an Application whose destination isn't this cluster, or a Kustomization or HelmRelease with a `kubeConfig`.

Nothing of a hidden object reaches the model. That includes its name and message.

### Revisions each controller gives

- **ArgoCD:** each sync's revision, and the one before.
- **Flux:** each applied revision.
  - On Flux before the Kustomization history field, only the last revision. It is timed by its Ready condition.
- **Each Helm release:** its chart, its app version, and whether its values changed.

### RBAC

- `deploy/gitops/rbac-gitops.yaml` grants read on those three kinds only.
- For a Relay, the chart's `relay.gitopsNamespaces` does the same job.
- Grant all three kinds in each of `argocd` and `flux-system`. Each kind is asked in each namespace.
- The grant never covers their Secrets.
- A missing grant shows in the result as a 403. It does not show as an empty timeline.

### The kind demo

- The kind demo runs this against stand-in CRDs and objects ([`demo/gitops.sh`](../demo/gitops.sh)).
- It does not run against the real controllers.

## Jira

A builtin integration gives the agent the Contract's past Jira issues as Evidence. That means an earlier issue with the same cause, and how it was resolved.

### Config

```yaml
integrations:
  - name: jira
    url: https://acme.atlassian.net        # Jira Cloud; https only (Basic auth)
    email: sre-bot@acme.example            # the API token's owner
    token_secret: jira-token               # a name in secrets.sops.yaml
    project: OPS                           # every search stays inside this project
```

| Field | Example | What it does |
|---|---|---|
| `url` | `https://acme.atlassian.net` | Jira Cloud. Must be https (Basic auth) |
| `email` | `sre-bot@acme.example` | The API token's owner |
| `token_secret` | `jira-token` | A name in `secrets.sops.yaml` |
| `project` | `OPS` | Every search stays inside this project |

### What the agent can read

The agent gets two read tools:

- `jira_search_issues`: searches by words from a service or an error, newest first.
- `jira_get_issue`: one issue's description, resolution and latest comments.

The Hub writes every JQL query itself, inside `project`. The model passes only words. So:

- a search can't reach another project the token can see;
- `jira_get_issue` refuses an issue that isn't in the project.

Make the API token for an account that can browse that project, and nothing else you'd mind the agent reading.

### Create Jira issue

A finished Report has a **Create Jira issue** button. It appears on its Slack thread and on its console page.

- The token must be allowed to create issues in `project`.
- `issue_type` names the type, as the project calls it. The default is `Task`.

What gets filed:

- The full Report, Evidence and executed actions, redacted like Slack.
- The issue is labelled `squero`.
- The text is built as plain text nodes. Markup in tool output stays text.
- Only links the Hub kept become links.

Who can file, and how often:

- Only the Operator can file.
- Once per Investigation.
- The Hub claims it first. So a double click, or a redelivered click, files nothing more.

If something goes wrong:

- **Jira refuses** (a wrong issue type, say): the message says why, and the button works again.
- **Jira doesn't answer:** it may have created the issue. The Hub keeps the claim and asks you to check the project before filing by hand.

After filing, the thread and the console show the issue's key and link.

The agent never files. Creating is Hub code behind the button, not a tool.

## ServiceNow

A builtin integration gives the agent the past incidents of **one assignment group** in the client's ServiceNow, as Evidence. That means an earlier incident with the same cause, and how it was resolved.

The agent reads only. The Operator can file a finished Report as an incident: see [Create ServiceNow incident](#create-servicenow-incident).

### Config

```yaml
integrations:
  - name: servicenow
    url: https://acme.service-now.com            # the instance; https only (Basic auth)
    user: squero.reader                          # a ServiceNow user for the Hub
    password_secret: servicenow-password         # a name in secrets.sops.yaml
    group: a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6      # the assignment group's sys_id
```

| Field | Example | What it does |
|---|---|---|
| `url` | `https://acme.service-now.com` | The instance. Must be https with no path (Basic auth) |
| `user` | `squero.reader` | The user the Hub signs in as |
| `password_secret` | `servicenow-password` | A name in `secrets.sops.yaml` |
| `group` | 32 characters, `0-9` and `a-f` | The assignment group's `sys_id`. Every read stays inside it |

A Contract can have ServiceNow and [Jira](#jira) together. Each has its own button, and filing into one leaves the other's button there.

### Set it up

1. **Make a user for the Hub** in ServiceNow. Someone with the `user_admin` role does this:
   - open the Users list (in the app's menu, **User Administration**, then **Users**) and press **New**;
   - set a **User ID** (this is `user`) and a **Password**;
   - set **Identity type** to **Machine**. That ticks **Web service access only**: the user can call the API and can't sign in to the app;
   - give it a role that reads incidents of the group, and nothing else you'd mind the agent reading. For the Create ServiceNow incident button it must also be allowed to create incidents and to set their assignment group.
2. **Find the group's `sys_id`.** Ask the instance, signed in as that user (curl asks for the password; it is not in the command):

   ```bash
   curl -u squero.reader -H "Accept: application/json" \
     "https://acme.service-now.com/api/now/table/sys_user_group?sysparm_query=name=Payments%20SRE&sysparm_fields=name,sys_id"
   ```

   The answer holds `"sys_id": "<32 characters>"`. An empty `result` means the name is wrong, or the user can't read groups.
3. **Add the password** to the Contract's secrets: `sops edit acme/secrets.sops.yaml`, then a line `servicenow-password: <the password>`. See [Layout and secrets](#layout-and-secrets).
4. **Add the block above** to `contract.yaml` and run `squero contracts validate <contracts dir>`.
5. **Restart the Hub**, then open the console's Health page for the Contract: a `servicenow` row says ok, or shows ServiceNow's error.

**Not confirmed from ServiceNow's pages** (they did not load, and there is no instance to try yet):

- the menu path in step 1, and which role the user needs. `itil` is the usual one for reading incidents;
- what the user needs to create an incident and set its assignment group, and whether ServiceNow creates the incident without the group when it may not set it;
- ServiceNow's own lengths for the two text fields (160 and 4,000 characters). If its description is shorter, the last line naming the Investigation is what gets lost;
- the table name `sys_user_group` in step 2. In the ServiceNow app, the same id is on the group's form: its menu has **Copy sys_id**.

### What the agent can read

The agent gets two read tools:

- `servicenow_search_incidents`: incidents whose short description or description has every word given (at most 5), newest first.
- `servicenow_get_incident`: one incident's description, its resolution code and its resolution notes.

Each incident comes with its number, state, when it was opened and resolved, and a link.

### How a read stays inside the group

- **The Hub writes every query.** The model passes only words. A `^`, a `=`, a comma or `javascript:` never reaches ServiceNow.
- **Every row is checked.** ServiceNow drops a part of a query it can't read and answers with the rest. So the Hub checks the group stored on each row that comes back, and drops any other.
- **A dropped row is logged** by its count only.
- `servicenow_get_incident` also checks the number that came back is the one asked for.

These are the client's own tickets. The Hub's own past Reports are [Similar incidents](#similar-incidents), with other tools.

### Create ServiceNow incident

A finished Report has a **Create ServiceNow incident** button. It appears on its Slack thread and on its console page.

What gets filed, as three fields and nothing else:

| Field | What goes in |
|---|---|
| Short description | The Report's summary on one line, cut at 160 characters |
| Description | The full Report, Evidence and executed actions as plain text, redacted like Slack, cut at 4,000 characters. Its last line names the Investigation and is never cut |
| Assignment group | The Contract's `group` |

Who can file, and how often:

- Only the Operator can file.
- Once per Investigation.
- The Hub claims it first. So a double click, or a redelivered click, files nothing more.

If something goes wrong:

- **ServiceNow refuses** (a field your instance makes mandatory, a user who may not create): the message shows ServiceNow's reason, and the button works again. A Contract field for a mandatory caller or category comes when an instance needs one.
- **ServiceNow doesn't answer**, or answers without the incident's number: it may have created the incident. The Hub keeps the claim and asks you to check the group's incidents before filing by hand.
- **The incident was created outside the group:** ServiceNow may drop a field the user may not set. The incident exists, so the Hub keeps it and the thread says to move it. The agent's searches won't find it until it is in the group.

After filing, the thread and the console show the incident's number and link.

The agent never files. Creating is Hub code behind the button, not a tool.

### If a read goes wrong

| What you see | What it means |
|---|---|
| `ServiceNow error 401: ...` | The user or the password is wrong. Or the user has multi-factor sign-in enforced: the API can't pass it, so use a user without it |
| `ServiceNow error 403: ...` | The user may not read incidents through the API |
| `ServiceNow error 302: Found` | The instance sent the Hub somewhere else, usually a login page. Check the URL is the instance's own |
| `ServiceNow error: its answer was not the Table API's` | The instance answered with a page, not data. A developer instance that is asleep may do this (not confirmed) |
| `ServiceNow unreachable: ...` | No connection, or no answer in 15 seconds |
| Searches find nothing | The `group` isn't the group's `sys_id`, or the incidents are older than `days` |

An error shows ServiceNow's status and its message on one line, cut at 200 characters. It never shows the password or the reply's page.

### Known limits

- Comments and work notes are not read. The resolution notes carry how it was fixed.
- A search needs every word in the short description or the description. Fewer words find more.
- Two Contracts may name the same instance and group. Nothing refuses it, as with Jira.
- An answer the Hub can't read as a new incident (a sign-in page with a 200, say) keeps the claim: the button is gone for that Report. Clearing `servicenow_at` in the database is the only reset, after checking ServiceNow.
- When ServiceNow leaves the incident outside the group, only the Slack thread and the Hub's log say so. The console shows the incident.
- The link to an incident (`incident.do?sys_id=`) is not confirmed from ServiceNow's pages.
- Built on ServiceNow's documented answers. A real instance has not been read yet.

## PagerDuty

A Contract's PagerDuty is an alert source, and a place the Client report can go. This is slice 19.2. It gives the agent no tools.

```yaml
pagerduty:
  webhook_secret: pagerduty-signing     # required: the webhook subscription's signing secret
  api_key_secret: pagerduty-api-key     # optional: a REST API key
  from_secret: pagerduty-from           # optional, needs the key: a user's email
```

| Field | Needed | What it adds |
|---|---|---|
| `webhook_secret` | Always | Incidents arrive as Alert groups. Every delivery is checked by its signature. |
| `api_key_secret` | Optional | Each incident's alerts: their summary and details for the agent, and a second way to join. A read-only key is enough. A row on the Health page. |
| `from_secret` | Optional, with the key | The Client report as a note on the incident. The key must then be a full-access one. |

Each value is a name in `secrets.sops.yaml`. A `from_secret` without an `api_key_secret` is refused. Two Contracts with the same signing secret are refused.

### Setting it up in PagerDuty

The webhook, as PagerDuty's [Webhooks](https://docs.pagerduty.com/integrations/webhooks) page describes it:

1. Open **Integrations**, then **Generic Webhooks (v3)**. On newer accounts the menu is **Configuration**, then **Integrations**, then **Generic Webhooks (v3)**.
   - For one service only, start from the service instead: **Services**, **Service Directory**, the service, its **Integrations** tab, the **Webhooks** section, **Add or manage webhooks for this service**.
2. Click **New Webhook**.
3. **Webhook URL**: `https://<domain>/contracts/<id>/pagerduty`.
4. **Event Subscription**: `incident.triggered`, `incident.reopened` and `incident.resolved`. The Hub ignores any other.
5. Click **Add Webhook**. A confirmation shows the signing secret. Copy it then: PagerDuty's page doesn't say it can be read again.
6. Put the secret in `secrets.sops.yaml`, under the name `webhook_secret` gives.
7. To check it: open the webhook, and under **Test** click **Send Test Event**. The Hub answers 202 and ignores it. A 401 means the secret is wrong.

Who can do this: a Manager, an Admin or the Account Owner.

The key, as PagerDuty's [API Access Keys](https://docs.pagerduty.com/account-admin/api-access-keys) page describes it:

1. Open **Integrations**, then **Developer Tools**, then **API Access Keys**.
2. Click **Create New API Key** and type a **Description**.
3. Tick **Read-only API Key**, unless you want notes: a note needs a key that can write.
4. Click **Create Key**. The key is shown in full only this once. Put it under the name `api_key_secret` gives.

Who can do this: an Admin or the Account Owner.

For notes, put the email of a PagerDuty user of that account under the name `from_secret` gives. A note is written as that user.

The Hub must be reachable from the internet for the webhook: see [What is public](running-the-hub.md#what-is-public).

### What an incident becomes

- An incident that starts (`incident.triggered`, `incident.reopened`) is a firing Alert group. One that ends (`incident.resolved`) resolves it, and makes its Proposed actions Stale.
- From there it follows Alertmanager's path: the same dedup, budget and resolve rules, and the [Related alert group](#related-alert-groups) rules. Two incidents of one PagerDuty service are related by their `service` label.
- The agent sees an Alertmanager-shaped group:

  | Where | What |
  |---|---|
  | `alertname` | The incident's title |
  | Labels | `source: pagerduty`, and its `service`, `urgency` and `priority` |
  | Each alert (10 at most, with a key) | Its `severity` as a label; its summary (500 characters) and details (2,000) as annotations |
  | `incident` annotation | The incident's link |

- With no key, or when PagerDuty doesn't answer within 3 seconds, the incident is triaged alone, without its alerts' text.

### An incident that is an Alert group you already send

Alertmanager and Grafana give PagerDuty the SHA-256 of the group key they send the Hub. So the Hub can tell that an incident is a group it already has.

- An incident whose key, or one of its alerts' keys, is the hash of an Alert group this Contract sent in the last 30 minutes joins that group's Triage. No second Triage starts.
- The Triage's Slack thread says so, with the incident's number and link.
- A joined incident resolving changes nothing. Only the Triage's own Alert group makes its Proposed actions Stale.
- If PagerDuty's delivery arrives before Alertmanager's own, there are two Triages. So are there when the incident is created more than 30 minutes after its Alert group.
- Without a Slack thread, a join shows only in the Hub's log.

### The Client report as a note

- **Send to client** also puts the Client report on the Triage's PagerDuty incidents as a note. It needs `from_secret`.
- The note has the same words as the client's Slack message, as plain text.
- Only the Operator's press sends it, once, with the sender recorded. Never on its own.
- With no Slack client channel, the button still shows for a Triage that has an incident.
- **PagerDuty refuses the note:**
  - If nothing was sent yet, the claim is freed and you can press again.
  - If the client's Slack channel already has the report, the thread names the refusal and nothing is sent twice.
- **PagerDuty doesn't answer:** it may have the note. The Hub keeps the claim and asks you to check the incident.
- A refusal shows PagerDuty's status and code only. Its message can quote the `From` email.

### What the Hub never does

- It never acknowledges or resolves an incident. That is a write to someone else's paging system.
- It calls two endpoints with the key: list an incident's alerts, and add a note. And one more for the Health page (`/abilities`).
- A signed delivery is never refused, whatever it holds. PagerDuty drops a refused delivery for good, and disables the webhook after three.

Known limits:

- Built on the shapes PagerDuty documents. Not checked against a real account yet.
- US accounts only. The EU service region has another host.
- One signing secret per Contract. While PagerDuty rotates a secret it sends two signatures, and the Hub accepts the one it knows.

## Outbound webhook

**In short:** a Contract can name one URL that gets what its Operator channel gets, as signed JSON events. It is for an Operator-side system (ticketing, a data store, automation). It sends on its own, with the full Report and its Evidence, so never point it at a client's system. This is slice 19.3.

```yaml
webhook:
  url_secret: webhook-url              # an https:// URL, in secrets.sops.yaml
  signing_secret: webhook-signing-key  # the key your receiver checks each event with
```

| Field | What it is |
|---|---|
| `url_secret` | A name in `secrets.sops.yaml` holding the URL. *Why a secret:* a receiver's URL often carries a key in its path. Only its host is ever logged. |
| `signing_secret` | A name in `secrets.sops.yaml` holding a long random string you choose. The Hub signs every event with it. |

The URL must be `https://`, with no user or password in it. A Contract whose URL isn't is refused at load, without quoting it.

### The events

Every event has the same envelope:

```json
{
  "version": 1,
  "id": "2f1c6e0a-…",
  "event": "report.finished",
  "contract": "acme",
  "at": "2026-11-23T10:15:00+00:00",
  "investigation": {"id": "…", "kind": "triage", "title": "KubePodCrashLooping shop", "status": "done", "started": 1795428900.0},
  "report": {"summary": "…", "category": "resource_limits", "probable_root_cause": "…", "confidence": "high", "severity": "high", "affected": ["shop/deployment/checkout"], "evidence": [{"source": "kubernetes_pod_logs", "finding": "…", "link": null}], "recommended_actions": ["…"], "runbook": null},
  "executed_actions": []
}
```

| `event` | When | What it adds to the envelope |
|---|---|---|
| `approval.needed` | A Triage or a Check waits for a decision | `investigation`, `proposed` (each tool and its arguments), `deadline` |
| `approval.decided` | The decision is made, by a person or by the Hub when it goes Stale | `investigation`, `approve`, `by` (`operator` for the API, `slack:<user id>`, `console:<login>`, `mcp:<login>`, or `stale`), `actions` (their names), `reason` |
| `action.executed` | A Run executed approved actions | `investigation`, `actions`: what that Run executed, from the Hub's own record |
| `report.finished` | A Triage has its Report; a Check failed, or recovered | `investigation`, `report`, `executed_actions`; for a Check also `verdict` (`passed`, `summary`, `evidence`) |
| `investigation.failed` | A Run failed, or was refused (over budget) | `investigation`, `error` |
| `rollback` | The Operator channel was told of a Rollback | `cluster`, `namespace`, `kind`, `name`, `container`, `outcome`, `reason`, `actuated_at`; `automation_ended: true` on the one that ends its Workload's Automation |
| `actuation` | The Operator channel was told of a Step-up, a Burst, or a container still at its cap | The same fields; a Step-up's also `memory` and a Burst's `cpu`, the limit Slack's line names |
| `stale_notice` | The Operator channel got a Stale notice | `cluster`, `kind` (`sizing`, `relay`, `bill`), `state` (`failing`, `still_failing`, `recovered`), `since`, `error` |

What an event never holds:

- The raw Alert group, the Slack thread, or who was sent the Client report. An event is built from a fixed list of fields.
- The Hub's instruction to the model. A Stale decision's `reason` is why it went Stale.
- A secret the Hub recognises: every string is redacted as Slack's is, and cut at 4,000 characters. A list is cut at 50 items.

What sends no event:

- A Question. It is the Operator's own conversation.
- A passing Check with nothing open. It is quiet in Slack too.
- The Client report.

### Checking an event in your receiver

Each request carries `Squero-Signature: t=<unix time>,v1=<hex>`. The `v1` value is the HMAC-SHA256 of the time, a dot and the raw body, with your signing secret.

```python
import hashlib, hmac, time


def verified(secret: str, header: str, raw_body: bytes) -> bool:
    parts = dict(p.split("=", 1) for p in header.split(","))
    signed = parts["t"].encode() + b"." + raw_body
    want = hmac.new(secret.encode(), signed, hashlib.sha256).hexdigest()
    fresh = abs(time.time() - int(parts["t"])) < 300  # refuse an old event
    return fresh and hmac.compare_digest(want, parts["v1"])
```

1. Check the signature over the raw bytes, before parsing the JSON.
2. Refuse a time more than a few minutes old.
3. Drop an `id` you have already seen. A retry keeps its `id` (also in the `Squero-Id` header), with a fresh time and signature.
4. Answer any 2xx within 10 seconds.
5. Treat every text field as text. A Report is the model's own prose, and Slack shows any URL in it as plain text, because a prompt injection could plant one. JSON can't do that for you: only `evidence[].link` came from a tool, so never turn any other URL into a link.

### How it is delivered

| Rule | Value |
|---|---|
| Order | One event at a time per Contract, in the order they happened |
| One attempt | 10 seconds in all |
| Retried | A connection error, a timeout, a 5xx, a 429: three more times, after 1, 5 and 25 seconds |
| Dropped at once | Any other answer, a redirect included. The Hub never follows one. |
| Given up | A log line naming the host and the status, and `squero_webhook_events_total{outcome="failed"}` |
| Waiting | 1,000 events per Contract at most; more are dropped and counted |

- A receiver that fails never slows or fails the Hub's own work.
- **It is a copy, not the record.** Events wait in memory: a Hub restart loses the ones not yet delivered, a Rollback's among them. Slack and the console keep everything.
- The Health page shows a `webhook` row with the last delivery's outcome. It makes no request to do so.

### What depends on Slack

- `rollback`, `actuation` and `stale_notice` fire only once Slack took the message. So they need the Contract's `slack:` block and the Hub's Slack token, and a Slack outage delays them.
- The hourly "N more Rollbacks" line in Slack has no event.
- A Check's recovery is tracked through its Slack thread, so its recovery event needs Slack too.
- The Investigation events (`approval.*`, `action.executed`, `report.finished`, `investigation.failed`) don't depend on Slack.

## Client channels: Teams and Google Chat

**In short:** beside Slack's client channel, a Contract can list Microsoft Teams channels and Google Chat spaces. Each gets the Client report when the Operator presses **Send to client**, and nothing else, ever. They have no buttons: approvals stay in Slack and the console. This is slice 19.4.

```yaml
client_channels:
  - kind: teams
    url_secret: teams-acme-oncall      # the workflow's webhook URL, in secrets.sops.yaml
  - kind: google_chat
    url_secret: chat-acme-oncall       # the space's webhook URL, in secrets.sops.yaml
```

| Field | What it is |
|---|---|
| `kind` | `teams` or `google_chat`. It decides the message's shape. |
| `url_secret` | A name in `secrets.sops.yaml` holding the incoming webhook's URL. *Why a secret:* the URL holds the key. The Operator sees the channel by this name, never by its URL. |

Refused at load, without quoting the URL:

| Refused | Why |
|---|---|
| A `google_chat` URL that isn't `https://chat.googleapis.com/v1/spaces/<space>/messages?key=...&token=...` | Google fixes the host and the path. A typo can't send a client's report elsewhere. |
| A `teams` URL that isn't `https://`, or that carries a user or a password | A workflow's host varies by tenant, so any https host is taken. |
| A URL with a space or a line break inside it | A long URL wrapped in the secrets file. It would fail at the first send otherwise. |
| One URL in two Contracts, or twice in one | A client would get another's report, or its own twice. |

### Setting up a Teams channel

As Microsoft's [incoming webhook](https://learn.microsoft.com/en-us/microsoftteams/platform/webhooks-and-connectors/how-to/add-incoming-webhook) page describes it:

1. In Teams, go to the team and channel that should get the report.
2. Select **More options (...)** next to the channel, then **Workflows**.
3. Search for and select the template **Send webhook alerts to a channel**.
   - Microsoft says each template has a different authentication type. The Hub sends no token, so the workflow must accept a request from anyone who has its URL. The templates named "from specific people" and "from people in an org" are likely not that; this is not confirmed.
4. Choose the **Team** and **Channel**, then **Save**.
5. Copy the webhook URL the workflow shows. Put it in `secrets.sops.yaml`, under the name `url_secret` gives. Microsoft's pages don't say it can be read again later.

Good to know:

- A workflow belongs to the person who made it, not to the channel. If that person leaves it can stop. An admin can add co-owners.
- The old Office 365 connector webhooks were retired in May 2026. Use a workflow.

### Setting up a Google Chat space

As Google's [webhooks quickstart](https://developers.google.com/workspace/chat/quickstart/webhooks) describes it. It needs a Business or Enterprise Google Workspace account that allows incoming webhooks.

1. In a browser (not the mobile app), open Chat and go to the space.
2. Click the arrow next to the space's title, then **Apps & integrations**, then **Add webhooks**.
3. Fill in the dialog and save it. Copy the webhook's URL. Put it in `secrets.sops.yaml`, under the name `url_secret` gives.

### What the client gets

- The Client report: the summary, root cause, severity, what is affected and the Recommendations. The same words as Slack's client channel, as plain text. Never Evidence, Executed actions or ids.
- **Teams:** an Adaptive Card with one text block per line, the first one bold.
- **Google Chat:** one text message.
- **No link and no mention can come from the Report.** It is the model's own prose, and neither product documents a way to switch its parsing off. So two things are rewritten:

  | In the Report | What the client sees | Why |
  |---|---|---|
  | `https://grafana.acme.example/d/1` | `https[:]//grafana[.]acme[.]example/d/1` | It can't become a clickable link. |
  | `<` | `＜` (a full-width look-alike) | Chat's link and mention syntax opens with `<`, as in `<users/all>`. |

- A long report is cut to what the product takes (Teams 28 KB, Chat 32,000 bytes), with a line saying so.

### How one press sends

- **Send to client** shows when the Contract has any place to send: Slack's client channel, a PagerDuty incident with a `From`, or a client channel here.
- Its confirm dialog names every destination, each client channel by its secret's name. The press is the consent. Slack allows that text 300 characters: with many long names it names those that fit, then "and N more".
- The order is Slack's client channel, then PagerDuty's note, then each client channel in the Contract's order. Each client channel gets 10 seconds.
- It is sent once. The Hub records one "sent" per Investigation.
- **A channel refuses** (a 4xx):
  - If nothing was sent yet, the claim is freed and you can press again.
  - If something was sent, the thread names the refusal with its status, and nothing is sent twice. The other channels still get theirs.
- **A channel doesn't answer** (a timeout, a 5xx): it may have the report. The Hub keeps the claim and asks you to check the channel.
- The thread says **Accepted by** each channel that took it. For Teams that means the workflow took the request: it posts a moment later, and the Hub can't see whether that worked.

Known limits:

- Built on the payloads the two products document. Not checked against a real Teams or Google Chat yet.
- No Health row: an incoming webhook can't be checked without posting to the client's channel.
- A bare domain with no path (`evil.example`) is not rewritten, as in Slack.
- In Teams each line is its own text block. Numbered Recommendations may each show as "1." if the card restarts its numbering; not seen yet.

## Scheduled Checks

A Check runs on a schedule, with no alert.

- Its prompt, which you write, says what healthy means.
- The agent returns a verdict: passed or failed, with Evidence.
- A failing Check also returns a full Report. That Report is investigated like an alert.
- A failing Check can propose actions for your approval.
- A Run that ends without a verdict counts as failing. This covers an error and the call limit.

### How a Check reports

**Passing is quiet.** A passing Run:

- posts nothing to Slack;
- is left out of the console's Investigations list and `GET /investigations`.

The console's Checks table still shows each Check's next time, last Run, Open failure and last skip.

**The first failure** posts a thread, like a Triage's. The thread has Report, Feedback, Jira, ServiceNow and Send to client. That first failure becomes the Check's **Open failure**.

**Each later failing Run** replies *still failing* in that thread. The exception is a Run that proposes an action:

- it gets its own thread, with the buttons;
- the old thread says where it continued;
- the new thread is the Open failure from then on.

**The first passing Run** replies *recovered* in the thread, and ends it.

### Schedule and budget

- The schedule is a 5-field cron expression.
- It runs in the Check's `timezone`. The default is UTC. Daylight saving is included.
  - A fixed-time Check runs once in the hour a fall-back repeats, never twice.
  - In Pacific/Chatham, whose clocks go back at 03:45, a Check with a `*/N` minute in hour 3 (such as `*/15 3 * * *`) can lose one Run in the repeated hour.
- It runs at most once every 15 minutes. `contracts validate` refuses a faster one.
- The schedule lives in Postgres.
  - A claim moves the next time and records the Run in one transaction.
  - So a restart never fires a Check twice.
  - Fire times missed while the Hub was down run once, at startup.
- A Check never starts while its previous Run is running or waiting for a decision.
- At 100% of the budget, a Check is skipped. It is recorded, not posted, because the budget notice already said so.
- Checks share `SQUERO_MAX_CONCURRENT_TRIAGES` with Triages. So many Checks on the same minute make alerts wait.

A changed `schedule` or `timezone` takes effect at the next start. A Check removed from `contract.yaml` stops.

At that next start the removed Check also leaves the Checks table and the Agenda. Its Open failure ends without a *recovered* reply. Its past Investigations stay. Added back, it starts anew.

A Check gets the general Teachings, not those for alert names. Its Report is not searched as a past incident. Only Triage Reports are.

### What a Check costs

- A Haiku Triage costs about $0.004.
- A Check every 15 minutes is 96 Runs a day.
- That is about $0.40 a day, or $12 a month, on Haiku.
- On Sonnet it is 20 times that.

Each Run also keeps:

- its checkpoints;
- its raw tool results;
- its usage rows.

Nothing prunes them yet. At that rate, one Check keeps 96 sets a day.

### Config

```yaml
checks:
  - name: shop-healthy
    schedule: "0 9 * * 1-5"        # weekdays at 9
    timezone: Europe/Rome
    prompt: Every deployment in namespace shop has all replicas ready, and no pod restarted in the last hour.
```

| Field | Example | What it does |
|---|---|---|
| `name` | `shop-healthy` | The Check's name |
| `schedule` | `"0 9 * * 1-5"` | A 5-field cron expression |
| `timezone` | `Europe/Rome` | Default UTC |
| `prompt` | (text) | What healthy means, in your words |

## Deploy verification

With `deploy_checks:` set, the Hub verifies each deploy it sees in the Contract's clusters. It does this with a Check, `delay_minutes` after the deploy.

### How a deploy is found

- Every 2 minutes, the Hub calls the Contract's own kubernetes `recent_changes` for the last hour.
- It reads rollouts, ArgoCD syncs and Flux releases.
- This is no model call. It is Kubernetes reads only.
- A deploy is known by its namespace, object and revision.

**The baseline.** The first successful poll of each cluster after the Hub starts is the baseline.

- Deploys from before the Hub started are never verified.
- Deploys from while the Hub was down are never verified.
- Each later deploy is verified once.

**Grouping.** Deploys in one namespace close together are verified in one Run.

- A new deploy joins the pending verification and pushes it back.
- It is never pushed back past twice the delay, counted from the first deploy.
- The pending verification is in Postgres. It fires after a restart.

### What the Check asks

The Check asks two things:

- whether what changed is healthy now;
- whether anything else in the namespace started failing after the change.

*Why the second question:* another workload's rollout can break its callers. That is a deploy failure too.

**Failures that were already there** are noted in the summary. They are never failed for. Otherwise one existing crash loop would fail every deploy next to it.

**Telling old from new.** The model can't tell this reliably from pod ages and events. So the Hub tells it:

- Each poll lists the pods of the namespaces it watches.
- Each pod's Workload comes from its owners (`list_pods`' `workload`).
- From an older Relay, the Workload is guessed from the pod's name.
- A deploy's prompt names the workloads that were not running ready at the poll just before it.
- It also names any workload where nothing was running ready, or where the Hub couldn't tell.
- Deploys that join a pending verification keep what failed before the first one.

**What the prompt holds.** Only each change's object and revision. It never holds a change cause or a sync message. Whoever deploys can write those. The agent reads them through `recent_changes`, as data.

### Results

- A passing verification is quiet.
- A failing verification gets its own thread, like a Check's, with Proposed actions.
- It has no Open failure.
- It never touches a scheduled Check's Open failure.

### Budget and overlap

- The budget and overlap rules are the Checks' rules.
- At 100% of the budget, a verification is skipped. It is shown on the console.
- While the namespace's last verification is still open, the next one waits.
- The console lists the latest verifications.

### Rollbacks

- A `kubectl rollout undo` is a deploy too.
- `recent_changes` lists it as a `rollout undo` under its new revision.
- It is timed by the Deployment's `Progressing` condition.
- The ReplicaSet it reuses keeps its first creation time.
- So it is verified like any rollout.
- An older undo, superseded since, keeps that creation time.

### Known limits

- A GitOps object that deploys into several namespaces is grouped under all of them.
- A burst of more changes than `recent_changes` returns is cut.
- Every deploy costs a Run.

### Config

```yaml
deploy_checks:
  delay_minutes: 10
  namespaces: [shop]                  # optional: only these
  prompt: Also check that checkout's /health answers.   # optional, added to the Hub's
```

| Field | Default | What it does |
|---|---|---|
| `delay_minutes` | `10` | Minutes after a deploy before its verification runs |
| `namespaces` | not set | Optional. Only these namespaces are verified |
| `prompt` | not set | Optional. Added to the Hub's own prompt |

## Similar incidents

`- name: incidents` in `integrations:` gives the agent the Contract's own past Triage Reports.

```yaml
integrations:
  - name: incidents
    embeddings: false    # keep Report text away from the embedding model
```

### The two tools

| Tool | What it does |
|---|---|
| `incidents_search` | Postgres full-text search over the title and every string in the Report. Best match first. The last 90 days by default, at most 365 |
| `incidents_read` | One Report in full, with the actions the Operator approved or rejected and why, what ran, its Jira issue, and its ServiceNow incident when one was filed |

### What can be found

- Only finished Triages of the same Contract are found or read.
- The Hub builds the server for one Contract and puts its id in every query.
- The model passes only words and ids.

### How the agent uses it

- A Triage searches once for the alerting workload before its Report.
- It does this even when the cause looks clear. A past Report matters exactly when current evidence looks complete but isn't.
- A match is a lead. The agent confirms it with current tools. A match is never proof on its own.
- A search that found nothing is dropped from the Evidence.
- The CLI's `squero triage` has no database. It leaves these tools, and their guide, out.

### Search by meaning

With `SQUERO_EMBEDDING_MODEL` set, the search also finds Reports by meaning.

- Example: a Report that says *certificate expired* matches an alert about an *x509 handshake failure*. The two share no word.

How it works:

1. When a Triage Report finishes, the Hub embeds its title, summary, category, root cause, affected workloads and Evidence findings.
   - The store is pgvector, with 512 dimensions.
   - The model gateway does the embedding.
2. A search embeds its keywords.
3. The two rankings are merged by reciprocal rank fusion:
   - a ranking by words;
   - a ranking by meaning, using cosine distance under `SQUERO_EMBEDDING_MAX_DISTANCE`.
4. So a Report that both find comes first.

Keeping it current:

- Only vectors made by the current model are compared.
- After changing the model, or to embed Reports from before it was set, run `squero incidents embed` once.
- That command embeds what is missing. It exits non-zero if any failed.

Failures never block the work:

- A failed embedding never fails a Triage or a search.
- That Report or that search then uses words only.

Cost:

- Embedding tokens are recorded in the Contract's usage.
- They count toward its budget.
- A search's tokens count under the Contract alone, not an Investigation.

A Contract whose Report text must not reach the embedding model sets `embeddings: false`, as shown above.

## Teachings

Teachings are lessons for one Contract's future Investigations. You approve each one before it is ever used.

### How a Teaching is made

After a Triage Report, Slack asks *Was this Report right?*. The console page asks it too.

- **Right** only records it.
- **Wrong…** asks for your correction. The agent then drafts a Teaching from it, in one model call.
  - The call runs on the Contract's model.
  - It counts against the Contract's budget.
  - It is shown as the Investigation's cost.

A reason you type when rejecting a Proposed action also drafts one.

- It is drafted after the resumed Run, with its Report as context.
- A Stale rejection drafts nothing.
- A rejection without a typed reason drafts nothing.

What the drafter sees:

- the context;
- your words;
- the Contract's approved Teachings only.

It never sees a proposed, rejected or retired Teaching. It never sees another Contract's Teachings.

Duplicates and conflicts:

- A draft that says what an approved or waiting Teaching already says isn't queued. It is marked *Already taught*.
- A draft that contradicts an approved Teaching is flagged.
- Approving a flagged draft retires the old one.

### Review

Each proposal is posted in the Investigation's thread, with three buttons:

- **Approve**
- **Edit…**: approves exactly the text you submit.
- **Reject**

The console's Teachings page lists them too. There you can:

- approve an edited text;
- reject a proposal;
- retire an approved one;
- write one by hand, which is approved at once.

A Teaching is at most 500 characters. It can be limited to some alert names.

A draft that fails, or is over budget, is said in the thread. Your feedback is kept either way.

### Where approved Teachings go

Approved Teachings go into every Run's prompt. That covers Triage and Question. They belong to their own Contract only.

They appear under the heading *Teachings from the Operator*. They override the agent's defaults. They never override its Rules.

| Run | Which Teachings it gets |
|---|---|
| Triage | Those for one of its alert names first, then the general ones. None for other alerts |
| Question | Every one |

- Newest first.
- At most 30 Teachings and 6,000 characters.
- The Teachings page warns when a Contract's Teachings don't all fit.
- Each Run reads them as they are when it starts. A resume after an approval sees one retired or approved meanwhile.

### Scenarios

- A Scenario can list `teachings:`, as `{text, alerts}`. It is replayed the same way.
- Save as Scenario writes the Contract's approved Teachings as of saving.
- That is not necessarily the ones the Run saw.
- `expect.recommendations` checks keywords in the Recommendations.

## Datadog

A builtin integration gives the agent the client's Datadog as Evidence: monitors, logs, metrics, traces and events.

It is a Builtin ([ADR 0007](adr/0007-integrations-are-the-hubs-own-code.md)): the Hub calls Datadog's API itself. Datadog's MCP server is not used. Every tool is a read. Triage only: Sizings never come from Datadog's metrics.

### Config

```yaml
integrations:
  - name: datadog
    site: datadoghq.eu              # the organization's Datadog site
    token_secret: datadog-token     # a name in secrets.sops.yaml: one access token
    # tools: [search_monitors, search_logs]   # optional: fewer tools than all eight
```

| Field | Default | What it does |
|---|---|---|
| `site` | none, required | The organization's site, one of the seven below. The token goes to `https://api.<site>` and nowhere else |
| `token_secret` | none, required | A name in `secrets.sops.yaml`. Its value is one access token, sent as a Bearer header |
| `tools` | all eight | Fewer tools, by name. It must keep `search_monitors`: the Health check reads it |

The seven sites: `datadoghq.com`, `us3.datadoghq.com`, `us5.datadoghq.com`, `datadoghq.eu`, `ap1.datadoghq.com`, `ap2.datadoghq.com`, `uk1.datadoghq.com`. The government sites are not offered.

What a Contract can't give:

- **A host or a URL.** The site picks it.
- **An API key and an application key** (`api_key_secret`, `app_key_secret`). They are refused at load.
  - *Why:* one secret, which Datadog scopes to reads.
- **A `vendor:`, `env:` or `env_secrets:` field.** Datadog was never a Vendor server.

### Set it up

1. **Create an access token** in the client's Datadog. A service account's token is best: it doesn't leave with a person. A personal access token works too.
2. **Give it read scopes only**, one per tool you keep:

   | Scope | Tools |
   |---|---|
   | `monitors_read` | `search_monitors` |
   | `logs_read_data` | `search_logs`, `aggregate_logs` |
   | `timeseries_query` | `query_metrics` |
   | `metrics_read` | `search_metrics` |
   | `apm_read` | `search_spans`, `aggregate_spans` |
   | `events_read` | `search_events` |

3. **Add the token** to the Contract's secrets: `sops edit acme/secrets.sops.yaml`, then a line `datadog-token: <the token>`. See [Layout and secrets](#layout-and-secrets).
4. **Add the block above** to `contract.yaml` and run `squero contracts validate <contracts dir>`.
5. **Restart the Hub**, then open the console's Health page for the Contract: a `datadog` row says ok, or shows Datadog's error.

The token's scopes are the hard limit. A token with a write scope could still only be read with: the Hub has no tool that writes. Give none anyway.

### What the agent can read

| Tool | What it reads |
|---|---|
| `datadog_search_monitors` | Monitors with their status, query and tags |
| `datadog_search_logs` | Logs matching a log search, newest first |
| `datadog_aggregate_logs` | A count of logs by up to 2 facets, or one statistic of one measure |
| `datadog_query_metrics` | One metric query: each series' points |
| `datadog_search_metrics` | Names of the metrics that reported lately |
| `datadog_search_spans` | Spans (traces) matching a span search, newest first |
| `datadog_aggregate_spans` | A count of spans by up to 2 facets, or one statistic, such as the 95th percentile of the duration |
| `datadog_search_events` | Events: deploys, monitor alerts, changes |

Limits on every read:

| Limit | Value |
|---|---|
| How far back | 7 days |
| Rows in one answer | 50 by default, 100 at most |
| A log's or an event's message | Cut at 1,000 characters |
| A row's own attributes | One line of JSON, cut at 500 characters |
| Metric series in one answer | 20, each with its newest 300 points |
| Groups per facet | The 20 largest. 100 buckets in one answer |
| Metric names in one answer | 100 |

The statistics are a count, an average, a median and the 75th, 90th, 95th, 98th and 99th percentiles.

### How a read stays the Hub's own

- **The Hub writes every request.** The path, the method, the host and the time range are fixed in its code.
- **The model writes the query string only**, in Datadog's own search syntax, and a few bounded values.
  - *Why no extra scope per Contract:* the Hub can't narrow a query language safely. The token's organization and its scopes are the boundary.
- **A redirect is never followed.** The token goes to `api.<site>` only.
- **Nothing is retried.** On Datadog's rate limit the tool fails and says how many seconds until the limit resets. The agent goes on with other Evidence.
- What comes back is redacted and masked like every other tool's output.

### If a read goes wrong

| What you see | What it means |
|---|---|
| `Datadog error 401: ...` | The token is wrong or has expired |
| `Datadog error 403: ...` | The token lacks the tool's scope, or it belongs to another site |
| `Datadog error 400: ...` | Datadog could not read the query. Its message says why |
| `Datadog's rate limit is reached: it resets in N seconds. ...` | Too many reads of that kind. The tool was not retried |
| `Datadog error 302: Found` | Something between the Hub and Datadog sent it elsewhere. It was not followed |
| `Datadog error: its answer was not the API's` | A page came back, not data: a proxy, or a sign-in page |
| `Datadog unreachable: ...` | No connection, or no answer in 20 seconds |

An error shows Datadog's status and its message on one line, cut at 200 characters. It never shows the token.

### Known limits

- **Built on Datadog's documented answers.** A real organization has not been read yet. Still to confirm there: the time range as milliseconds, where a span's error and duration sit, and how many metrics one answer lists.
- **Not confirmed from Datadog's pages:** where an access token is created in Datadog's settings, and whether a trial may create one.
- **`search_metrics` filters names itself.** Datadog lists the metrics that reported; the Hub keeps the names containing the text. Past 10,000 metrics the answer says so: narrow with tags.
- **No links to Datadog in a Report yet.**
- **Not read:** incidents, hosts, dashboards, end users' sessions (RUM) and notebooks.
- **Two Contracts may name the same organization's token.** Nothing refuses it, as with Jira.
- A Scenario saved from a Contract with a `tools` list keeps that list, so its replay offers the same tools.

## Grafana

A builtin integration gives the agent the client's Grafana as Evidence: Loki's logs and Tempo's traces, and links from a Report to what it read.

It is a Builtin ([ADR 0007](adr/0007-integrations-are-the-hubs-own-code.md)): the Hub calls Grafana's HTTP API itself. Grafana's MCP server (`mcp-grafana`) is not used and no longer ships in the image. Every tool is a read.

### Config

```yaml
integrations:
  - name: grafana
    url: https://grafana.acme.example    # this client's Grafana
    token_secret: grafana-token          # a name in secrets.sops.yaml: a service account's token
    # org_id: 2                          # optional: the organization, if not the token's own
    # tools: [list_datasources, query_loki_patterns, query_loki_logs]   # optional: fewer tools
```

| Field | Default | What it does |
|---|---|---|
| `url` | none, required | This client's Grafana. The token goes there and nowhere else, and every link in a Report starts with it |
| `token_secret` | none, required | A name in `secrets.sops.yaml`. Its value is a service account's token, sent as a Bearer header |
| `org_id` | the token's own | The Grafana organization to read, sent as `X-Grafana-Org-Id` and put in each link |
| `tools` | all ten | Fewer tools, by name. It must keep `list_datasources`: the Health check reads it |

The `url`:

- **`https://` only.** A path after the host is fine (`https://tools.acme.example/grafana`).
- **Plain `http://` only for `localhost` and `127.0.0.1`:** a port-forward on the Hub's own machine, as in the demo.
  - *Why:* over plain http the token travels in clear.
- No login, query or fragment in it.

### Set it up

1. In the client's Grafana, open **Administration > Users and access > Service accounts** and add one with the **Viewer** role.
2. Add a token to it and copy it once.
3. Put the token in the Contract's `secrets.sops.yaml` under the name `token_secret` gives.
4. Check it: the Contract's Health shows `grafana` once the Hub has read the datasource list.

Give each Contract its own service account, in that client's Grafana.

*Why Viewer is enough:* Viewer may list the datasources and query them, and nothing else is asked. Checked on Grafana 13.2 with Loki and Tempo.

### What the agent can read

| Tool | What it reads |
|---|---|
| `grafana_list_datasources` | Each datasource's uid, name and type. Never its address or its login |
| `grafana_list_loki_label_names` | The label names of the logs a Loki datasource took in |
| `grafana_list_loki_label_values` | One label's values, such as the services that log |
| `grafana_query_loki_stats` | How much a stream selector matches: streams, chunks, entries, bytes |
| `grafana_query_loki_patterns` | The most frequent line patterns, with a count each |
| `grafana_query_loki_logs` | Log lines matching a LogQL query, newest first. A metric query gives its series instead |
| `grafana_search_tempo_traces` | Traces matching a TraceQL query: id, root, total time, spans per service |
| `grafana_get_tempo_trace` | One trace, summarized (below) |
| `grafana_list_tempo_attribute_values` | The values one trace attribute had |
| `grafana_generate_deeplink` | A link that opens a query in this Grafana's Explore. The Link tool |

A trace is summarized, never sent whole:

- Its root, its total time, and the span count per service.
- Its 30 slowest spans. Each has its parent's name, when it started after the trace began, and its attributes.
- Its error spans, with their status message and up to 5 events each (an exception's message is one). At most 50, and the rest are counted.

Limits on every read:

| Limit | Value |
|---|---|
| How far back | 7 days |
| Log lines in one answer | 50 by default, 100 at most |
| A log line, a pattern | Cut at 1,000 characters |
| Labels of a line, attributes of a span | 20, each value cut at 200 characters |
| Patterns in one answer | The 20 most frequent |
| Traces in one search | 20, with up to 3 matched spans each |
| Series of a LogQL metric query | 20, each with its newest 300 points |
| Label names, label values, attribute values | 200 |
| Datasources | 100 |

### Links in a Report

With `generate_deeplink`, a Report links its key Evidence to Grafana.

- The agent passes a datasource's uid, its query and how many minutes back. The Hub builds the link.
- The link starts with the Contract's `url`. The query is data inside it, and can't change where it goes.
- Its time range is fixed when it is built, so it shows the same data later.
- The Hub shows a link only if this tool returned exactly it during the Run. A URL in a log line or a span attribute is client data, and is dropped.
- It opens a Loki or a Tempo datasource. For Tempo, a trace's id as the query opens that trace.

Leave `generate_deeplink` out of `tools` and Reports carry no links.

### How a read stays the Hub's own

- **The Hub writes every request, and every one is a GET.** The path and the time range are fixed in its code.
- **The model writes LogQL or TraceQL only**, and a few bounded values.
- **A datasource is one Grafana itself lists.** On every call the Hub asks Grafana for its datasources and takes the one whose uid matches, if it is of the type the tool reads (`loki` or `tempo`). A uid it doesn't list is refused before anything is sent to it.
- **Loki and Tempo are reached through Grafana's datasource proxy**, with the one token. The Hub never holds their addresses or their logins.
- **A label, an attribute name and a trace id go into a path only in their own form**, and as one path segment.
- **A redirect is never followed, and nothing is retried.**
- What comes back is redacted and masked like every other tool's output.

### If a read goes wrong

| What you see | What it means |
|---|---|
| `Grafana error 401: ...` | The token is wrong, expired or revoked |
| `Grafana error 403: ...` | The service account may not list or query that datasource |
| `Grafana error 400: ...` | Loki or Tempo could not read the query. Its message says why |
| `no datasource '...' in this Grafana: ...` | The uid isn't in Grafana's list. The agent takes one from `grafana_list_datasources` |
| `datasource '...' is prometheus, and this tool reads loki: ...` | The datasource is of another type |
| `this Loki has no log patterns: its pattern ingester is off. ...` | Loki runs without `pattern_ingester.enabled`. The agent reads lines instead |
| `no trace ... in this Tempo: ...` | Tempo has no trace with that id |
| `Grafana error 302: Found` | Something sent the Hub elsewhere. It was not followed |
| `Grafana error: its answer was not the API's` | A page came back, not data: a proxy, or a sign-in page |
| `Grafana took too long to answer: ...` | No answer in 30 seconds. The agent narrows the query or the minutes |
| `Grafana unreachable: ...` | No connection |

An error shows the status and Grafana's, Loki's or Tempo's message on one line, cut at 200 characters. It never shows the token.

### Moving from the grafana vendor

Before slice 22.2 Grafana was a vendor block (`vendor: grafana` with `env` and `env_secrets`). That block is refused when the Contract loads, with a message naming the new fields.

| Before | Now |
|---|---|
| `vendor: grafana` | Remove it. The integration's `name` is `grafana` |
| `env: {GRAFANA_URL: ...}` | `url: ...` |
| `env_secrets: {GRAFANA_SERVICE_ACCOUNT_TOKEN: grafana-token}` | `token_secret: grafana-token` |
| `env: {GRAFANA_ORG_ID: "2"}` | `org_id: 2` |
| `tools: {query_loki_logs: read, ...}` | `tools: [query_loki_logs, ...]`, or leave it out for all ten |
| `probe: ...` | Remove it. Health reads the datasource list |

- The tools keep their names. Their arguments are the Hub's own now: `datasource_uid`, `minutes`, `logql`, `query`.
- The other tools `mcp-grafana` had are gone (see Known limits).

### Known limits

- **Only Loki and Tempo are read.** Not through Grafana any more: Prometheus (use the `prometheus` integration), dashboards, alert rules, Pyroscope profiles.
- **A datasource of another logs or traces product** (VictoriaLogs, Jaeger) is not read.
- **Checked on one Grafana:** version 13.2 with the Viewer role, Loki and Tempo from the demo's LGTM image. Grafana Cloud and older versions are not checked.
- **Grafana with anonymous access on answers a wrong token as the anonymous user.** Health is then green with a bad token. That is Grafana's setting, not the Hub's.
- **`query_loki_stats` leaves out the last few minutes.** Loki's index only knows what it has written to its store.
- **Log patterns need Loki's pattern ingester.** Without it the tool says so.
- **Two requests per read:** the datasource list, then the read. The list is not kept between calls.
- **A link opens Explore only.** No dashboard or panel links.
- **Two Contracts may name the same Grafana's token.** Nothing refuses it, as with Jira.
- A Scenario saved from a Contract with a `tools` list keeps that list, so its replay offers the same tools.

## Google Cloud

A builtin integration gives the agent the client's Google Cloud project as Evidence: its logs, its metrics and its traces. Every tool is a read.

It is a Builtin ([ADR 0007](adr/0007-integrations-are-the-hubs-own-code.md)): the Hub calls the Cloud Logging, Cloud Monitoring and Cloud Trace APIs itself. Google's remote MCP servers are not used.

### Config

```yaml
integrations:
  - name: gcp
    project: acme-prod            # this client's project id: every read is of it
    key_secret: gcp-key           # a name in secrets.sops.yaml: a service account's JSON key
    # tools: [list_log_names, list_log_entries, query_range]   # optional: fewer tools
```

| Field | Default | What it does |
|---|---|---|
| `project` | none, required | The project's id (not its number). The Hub puts it in every request. The agent can't name another |
| `key_secret` | none, required | A name in `secrets.sops.yaml`. Its value is the service account's JSON key |
| `tools` | all seven | Fewer tools, by name. It must keep `list_log_names`: the Health check reads it |

A Contract has one `gcp` integration, so one project.

The [Bill](optimizer.md) and a Prometheus with `auth: google` use the same key.

### Service account

Make a service account in the client's project. Give it these three roles:

| Role | Identifier |
|---|---|
| Logs Viewer | `roles/logging.viewer` |
| Monitoring Viewer | `roles/monitoring.viewer` |
| Cloud Trace User | `roles/cloudtrace.user` |

Then create a JSON key, and put the whole file in the Contract's `secrets.sops.yaml` under the name `key_secret` gives:

```bash
gcloud iam service-accounts keys create key.json --iam-account=squero@<project>.iam.gserviceaccount.com
```

Check it: the Contract's Health shows `gcp` once the Hub has read the project's log names.

Notes:

- Cloud Trace User can also manage trace scopes. The read-only token scopes keep it from doing so.
- The Logging, Monitoring and Trace APIs must be enabled in the project.
- **Traces need the project's trace storage.** Cloud Trace keeps spans in an observability bucket named `_Trace`. Traces from Cloud Run, Cloud Run functions and App Engine don't create it, and are stored only once it exists ([Trace storage overview](https://docs.cloud.google.com/trace/docs/storage-overview)). Without it `gcp_list_traces` finds none, and `gcp_get_trace` says the project stores no traces.
- An organization that blocks key creation (`iam.disableServiceAccountKeyCreation`) needs an exception for this account.
- Monitoring Viewer also covers a Prometheus with `auth: google` (slice 19.1c). It must then be granted on the project in that Prometheus's URL, which with a metrics scope is the scoping project. See [Azure Monitor and Google Managed Prometheus](optimizer.md#azure-monitor-and-google-managed-prometheus-azure-google).

### What the agent can read

| Tool | What it reads |
|---|---|
| `gcp_list_log_names` | The project's logs, as ids a filter's `log_id("...")` takes |
| `gcp_list_log_entries` | Log entries matching a filter in Logging's query language, newest first |
| `gcp_list_metric_descriptors` | The project's metrics: type, kind, unit and label names |
| `gcp_list_timeseries` | Time series for a Monitoring filter, aligned and, if asked, grouped |
| `gcp_query_range` | A PromQL query over the project's Cloud Monitoring metrics |
| `gcp_list_traces` | Traces of a time window with their root span, the slowest or the newest first |
| `gcp_get_trace` | One trace, summarized (below) |

A log entry is trimmed, never sent whole:

- When, how severe, which log, and the resource with its labels.
- Its payload: the text, or the JSON on one line, cut at 1,000 characters. A request log's method, URL, status and latency. The trace id, if it has one.
- **An audit entry** is who did it, the method, the service, the resource and the result. Then the start of what was sent, cut at 1,000 characters (or, with nothing sent, of what came back).
  - *Why:* a whole audit entry of a deploy is about 5,000 characters, most of it the object's full body.

`list_timeseries` takes a small fixed aggregation:

| Argument | Values | What it does |
|---|---|---|
| `align` | `mean` (default), `max`, `min`, `sum`, `rate`, `delta`, `p50`, `p95`, `p99` | How each series is aligned to the step |
| `group_by` | up to 2 labels | The series sharing those labels become one |
| `reduce` | `sum` (default), `mean`, `max`, `min`, `p50`, `p95`, `p99` | How a group is combined. Used only with `group_by` |

A trace is summarized, never sent whole:

- Its root, its start, its total time and its span count.
- Its 30 slowest spans. Each has its parent's name, when it started after the trace began, and its labels.
- Its failed spans: one with Cloud Trace's error labels, or an HTTP status of 500 and over. At most 50, and the rest are counted.

Limits on every read:

| Limit | Value |
|---|---|
| How far back | 7 days |
| Log entries in one answer | 50 by default, 100 at most |
| An entry's payload | Cut at 1,000 characters |
| Labels of a resource, a series or a span | 20, each value cut at 200 characters |
| Series in one answer | 20 |
| Points of one series | 60. The step is set from the minutes asked, in whole minutes |
| Traces in one answer | 20 |
| Metrics in one answer | 100 |
| Log names | 200 |
| A filter or a query | 2,000 characters |

The audit log is where a Change shows: the prompt tells the agent to read `log_id("cloudaudit.googleapis.com/activity")` for the time before the onset.

### How a read stays the Hub's own

- **The Hub writes every request.** The host is one of Google's three APIs, and the path holds the Contract's `project`.
- **The model writes a filter or a PromQL query only**, and a few bounded values. It never names a project.
- **The time range is the Hub's.** A log filter is put in parentheses after the Hub's own time bound.
- **Two of the reads are POSTs** (`entries:list` and PromQL's `query_range`): Google's APIs take those queries in a body. The token's scopes are what keeps them reads.
- **The token is minted by the Hub** from the key, at Google's token endpoint only. It never goes to the key's own `token_uri`.
- **The scopes are `logging.read`, `monitoring.read` and `trace.readonly`.** So a token can't write, whatever the roles allow.
- The key never leaves the Hub. A token is kept in memory until a minute before it ends, per Contract.
- **A trace id goes into a path only as 32 hexadecimal characters.**
- **A redirect is never followed, and nothing is retried.**
- What comes back is redacted and masked like every other tool's output.

### If a read goes wrong

| What you see | What it means |
|---|---|
| `the gcp integration's key isn't a service account key` | The secret isn't a service account's JSON key with an RSA private key |
| `Google refused the key (400): invalid_grant ...` | The key was deleted or disabled, or the Hub's clock is off |
| `Google Cloud error 403: PERMISSION_DENIED ...` | A role is missing, or the API isn't enabled in the project |
| `Google Cloud error 400: INVALID_ARGUMENT ...` | Google could not read the filter or the query. Its message says why |
| `Google Cloud error 429: RESOURCE_EXHAUSTED ...` | The project's read quota is used up |
| `no trace ... in this project: ...` | The project has no trace with that id |
| `this project stores no traces: ...` | Cloud Trace has no `_Trace` bucket for the project, so no trace can be read (see the notes under **Service account**) |
| `Google Cloud error 302: Found` | Something sent the Hub elsewhere. It was not followed |
| `Google Cloud error: its answer was not the API's` | A page came back, not data: a proxy |
| `Google Cloud took too long to answer: ...` | No answer in 30 seconds. The agent narrows the filter or the minutes |
| `Google Cloud unreachable: ...`, `Google unreachable: ...` | No connection to the API, or to the token endpoint |

An error shows the status and Google's message on one line, cut at 200 characters. It never shows the key, the signed assertion or the token.

A bad key fails its own reads and its Health check. The Contract still loads, and the other Contracts are not affected.

### Moving from the gcp vendor

Before slice 22.3 Google Cloud was a vendor block (`vendor: gcp` with `env` and `env_secrets`). That block is refused when the Contract loads, with a message naming the new fields.

| Before | Now |
|---|---|
| `vendor: gcp` | Remove it. The integration's `name` is `gcp` |
| `env: {GOOGLE_CLOUD_PROJECT: acme-prod}` | `project: acme-prod` |
| `env_secrets: {GOOGLE_SERVICE_ACCOUNT_KEY: gcp-key}` | `key_secret: gcp-key` |
| `tools: {list_log_entries: read, ...}` | `tools: [list_log_entries, ...]`, or leave it out for all seven |
| `probe: ...` | Remove it. Health reads the log names |

- The seven tools keep their names. Their arguments are the Hub's own now: `filter`, `minutes`, `query`, `trace_id`. None takes a project.
- The other ten tools of Google's servers are gone (see Known limits).
- The role MCP Tool User (`roles/mcp.toolUser`) is no longer needed. Remove it from the service account.
- The key and the three other roles stay as they are.

### Known limits

- **One project per Contract.** A client's other projects are not read.
- **An audit entry shows the first 1,000 characters of what was sent.** A changed value further in (an environment variable of a new Cloud Run revision) is not shown. The entry still says who changed what, and when.
- **Not offered:** alert policies, log buckets, views and scopes, trace scopes, Error Reporting.
- **PromQL is asked at location `global`.**
- **Only v1 spans' labels mark a failed span:** `/error/message`, `/error/name`, or an HTTP status label of 500 and over.
- **A distribution point is its count and mean.** Use `align: p50`, `p95` or `p99` for a percentile.
- **Checked live on one sandbox project, with Cloud Run** (2026-12-06): logs, metrics and PromQL.
- **Traces have not been read from a real project.** In two checks Cloud Trace's API returned none of the traces Cloud Run marked as sampled, the second time with the project's `_Trace` bucket in place. The cause is not established, so the two trace tools may not see Cloud Run's own traces. See [Phase 22](roadmap/phase-22.md#223-google-cloud).
- A Scenario saved from a Contract with a `tools` list keeps that list, so its replay offers the same tools.

## Azure

A builtin integration gives the agent the client's Azure subscription as Evidence: its resources, their activity log, their metrics and health, and its Log Analytics logs. Every tool is a read.

It is a Builtin ([ADR 0007](adr/0007-integrations-are-the-hubs-own-code.md)): the Hub calls Azure Resource Manager and the Log Analytics query API itself. Azure's MCP server (`azmcp`) is not used and no longer ships in the image.

### Config

```yaml
integrations:
  - name: azure
    tenant: 00000000-0000-0000-0000-000000000000         # the Entra tenant's id
    client_id: 00000000-0000-0000-0000-000000000000      # the app registration's id
    subscription: 00000000-0000-0000-0000-000000000000   # this client's subscription: every read is of it
    client_secret_secret: azure-client-secret            # a name in secrets.sops.yaml: the app's client secret
    # tools: [group_list, group_resource_list, monitor_activitylog_list]   # optional: fewer tools
```

| Field | Default | What it does |
|---|---|---|
| `tenant` | none, required | The Entra tenant's id, a GUID. The Hub asks Microsoft's login for a token in it |
| `client_id` | none, required | The app registration's id (its "Application (client) ID"), a GUID |
| `subscription` | none, required | The subscription's id, a GUID. The Hub puts it in every request. The agent can't name another |
| `client_secret_secret` | none, required | A name in `secrets.sops.yaml`. Its value is the app's client secret |
| `tools` | all ten | Fewer tools, by name. It must keep `group_list`: the Health check reads it |

A Contract has one `azure` integration, so one subscription.

The [Bill](optimizer.md) and a Prometheus with `auth: azure` use the same app.

### App registration

Make an app registration with the **Reader** role on the client's subscription, and nothing more:

```bash
az ad sp create-for-rbac --name squero-<client> --role Reader --scopes /subscriptions/<id>
```

It prints the app's id (`client_id`), its tenant and a password. Put the password in the Contract's `secrets.sops.yaml` under the name `client_secret_secret` gives.

Check it: the Contract's Health shows `azure` once the Hub has read the subscription's resource groups.

What Reader does and doesn't cover:

- Reader reads resources, the activity log, metrics and resource health.
- Its `*/read` usually covers Log Analytics queries too.
- A workspace that uses table-level (granular) access also needs **Log Analytics Data Reader** on it. See [Manage access to Log Analytics workspaces](https://learn.microsoft.com/azure/azure-monitor/logs/manage-access#azure-rbac).
- Reader can't list keys or read app settings. Those are actions, not reads.
- Reader doesn't query an Azure Monitor workspace's Prometheus metrics: that is a data action. Where a Prometheus uses `auth: azure`, also give the app **Monitoring Data Reader** on that workspace: this app takes the token for it (slice 19.1c). See [Azure Monitor and Google Managed Prometheus](optimizer.md#azure-monitor-and-google-managed-prometheus-azure-google).
- **Resource health** answers 409 until the subscription has `Microsoft.ResourceHealth` registered (seen in the sandbox, 2026-10-18). Reader can't do that. Ask the client to register it.

Give each Contract its own app, scoped to that client's subscription.

### What the agent can read

| Tool | What it reads |
|---|---|
| `azure_group_list` | The subscription's resource groups, each with its location |
| `azure_group_resource_list` | One group's resources: id, name, type, location and kind. `type` keeps one type |
| `azure_resource_get` | One resource by its id: location, kind, SKU and properties (below) |
| `azure_monitor_activitylog_list` | The activity log of a resource, a group or the subscription, newest first |
| `azure_monitor_metrics_definitions` | The metrics a resource has: name, unit, default aggregation and dimensions. `search` keeps the matching ones |
| `azure_monitor_metrics_query` | A resource's metrics by name over a time window |
| `azure_monitor_workspace_list` | The subscription's Log Analytics workspaces, each with the id a query takes |
| `azure_monitor_workspace_log_query` | A KQL query in one of those workspaces |
| `azure_resourcehealth_availability-status_get` | Whether Azure sees a resource as available, and why not. With a group or nothing, each resource's status, the unavailable ones first |
| `azure_resourcehealth_health-events_list` | Azure's own service issues and maintenance for the subscription |

A resource is named by its id, as `azure_group_resource_list` gives it: `/subscriptions/<id>/resourceGroups/<group>/providers/<namespace>/<type>/<name>`. The Hub checks its form and its subscription before anything is sent.

An activity log entry is trimmed, never sent whole:

- When, the operation, its status, its level, who did it and the resource.
- Its message, cut at 1,000 characters.
- **The caller's claims and the HTTP request are never asked for.** The Hub names the fields it wants in the request.
  - *Why:* in the sandbox recording, the same eleven entries took 12,052 characters as Azure's server returned them, and 3,533 trimmed.

`resource_get` reads these types, and refuses the rest:

| Area | Types |
|---|---|
| Web and containers | `Microsoft.Web/sites` (web apps and Functions), `Microsoft.Web/serverfarms`, `Microsoft.App/containerApps`, `Microsoft.ContainerService/managedClusters` |
| Compute | `Microsoft.Compute/virtualMachines`, `Microsoft.Compute/virtualMachineScaleSets`, `Microsoft.Compute/disks` |
| Databases | `Microsoft.Sql/servers`, `Microsoft.Sql/servers/databases`, `Microsoft.DBforPostgreSQL/flexibleServers`, `Microsoft.DBforMySQL/flexibleServers`, `Microsoft.DocumentDB/databaseAccounts`, `Microsoft.Cache/redis` |
| Storage and messaging | `Microsoft.Storage/storageAccounts`, `Microsoft.ServiceBus/namespaces`, `Microsoft.EventHub/namespaces` |

- It gives the resource's location, kind and SKU, and its properties as JSON without the empty fields, cut at 4,000 characters.
- A resource of another type can still be read through its metrics, its health and its activity log.
- *Why a fixed list:* a resource's body differs by type. These return no key and no connection string on a read.

`monitor_metrics_query` takes:

| Argument | Values | What it does |
|---|---|---|
| `metrics` | 1 to 10 names | As `azure_monitor_metrics_definitions` gives them, such as `Requests` and `Http5xx` |
| `aggregation` | `total` (default), `average`, `minimum`, `maximum`, `count` | The value of each point |
| `split_by` | one dimension's name | One series for each value of that dimension, 20 at most |

`monitor_workspace_log_query` runs the agent's KQL in one workspace:

- The workspace is one that `azure_monitor_workspace_list` gives, so one of this subscription's.
- The time span comes from `minutes`, and the Hub ends the query with its own row limit.
- A query that names another source is refused: `workspace()`, `app()`, `resource()`, `cluster()`, `database()`, `adx()`, `arg()`, `externaldata`.

Limits on every read:

| Limit | Value |
|---|---|
| How far back | 7 days |
| Activity log entries, or rows of a log query | 50 by default, 100 at most |
| An entry's message, or a row's cell | Cut at 1,000 characters |
| A resource's properties | Cut at 4,000 characters |
| Resource groups, or a group's resources | 100 |
| Metric names in one query | 10 |
| Series in one answer | 20 |
| Points of one series | 60. The grain is set from the minutes asked: 1, 5, 15 or 30 minutes, 1 or 6 hours |
| Metric definitions | 50 |
| Workspaces, or health statuses | 50 |
| Service health events | 20, of the last day by default |
| Columns of a log query | 50 |
| A KQL query | 4,000 characters |

An answer says `more` when Azure had more than was shown. Only the first page of a list is read.

The activity log is where a Change shows: the prompt tells the agent to read it for the failing resource, or its group, over the hours before the onset.

### How a read stays the Hub's own

- **The Hub writes every request.** The host is Azure Resource Manager (`management.azure.com`) or the Log Analytics query API (`api.loganalytics.azure.com`), and the path starts with the Contract's `subscription`.
- **The model writes a KQL query only**, and names: a resource group, a resource id, metric names, a dimension, and a few bounded values. It never names a subscription, a tenant, a path or a host.
- **A resource id of another subscription is refused** before anything is sent. So is one whose form isn't a resource's.
- **A name goes into a path or a filter only in its own form:** letters, digits, `-`, `_`, `.`, `(` and `)`.
- **A workspace is one the subscription itself lists.** The Hub asks Azure for the list when it meets an id it hasn't seen.
- **Every read is a GET, but the log query,** which Azure takes as a POST. It can only read.
- **The token is asked by the Hub** with the app's secret, at Microsoft's login (`login.microsoftonline.com`) only: one for Resource Manager and one for the logs.
  - The one for the logs is asked under the query API's older name, `https://api.loganalytics.io/.default`. Microsoft's login refused the newer name in a sandbox tenant (2026-12-10), and Microsoft's own example asks for the older one. The query still goes to `api.loganalytics.azure.com`.
- The secret never leaves the Hub. A token is kept in memory until a minute before it ends, per Contract. A 401 drops it.
- **The app's role is the hard limit.** With Reader on one subscription, a token can't read another, whatever a query says.
- **A redirect is never followed, and nothing is retried.**
- What comes back is redacted and masked like every other tool's output.

### If a read goes wrong

| What you see | What it means |
|---|---|
| `Azure refused the app (401): invalid_client AADSTS7000215` | The client secret is wrong (`AADSTS7000222`: it has expired) |
| `Azure refused the app (400): ... AADSTS90002`, `... AADSTS700016` | Microsoft's login doesn't know the tenant, or the app in it |
| `Azure refused the app (400): invalid_resource AADSTS500011` | Microsoft's login doesn't know the Log Analytics API in that tenant under the name asked. Only the log query fails. Seen once, for the API's newer name, before the Hub asked for the older one |
| `Azure error 403: AuthorizationFailed ...` | The app lacks Reader on the subscription, or on that resource |
| `Azure error 404: ...` | No such resource group or resource |
| `Azure error 409: ...` | Resource health: `Microsoft.ResourceHealth` isn't registered in the subscription |
| `Azure error 400: ...` | Azure could not read a metric name, a dimension or the KQL. Its message says why |
| `Azure error 429: ...` | Azure is throttling the app's reads |
| `that resource is in another subscription: ...` | The id names a subscription that isn't the Contract's |
| `... is not a type this tool reads: ...` | `resource_get` was asked for a type outside its list |
| `no such workspace in this subscription: ...` | The workspace id isn't one the subscription lists |
| `a query reads its own workspace only: ...` | The KQL names another workspace, app, resource or cluster, or a file by URL |
| `Azure names no API version for ...` | The subscription's provider list doesn't have that type |
| `Azure error 302: Found` | Something sent the Hub elsewhere. It was not followed |
| `Azure error: its answer was not the API's` | A page came back, not data: a proxy |
| `Azure took too long to answer: ...` | No answer in 30 seconds. The agent narrows the query or the minutes |
| `Azure unreachable: ...`, `Microsoft's login unreachable: ...` | No connection to the API, or to the login |

An error shows the status and Azure's code and message on one line, cut at 200 characters. For a KQL error it is the innermost message. It never shows the secret or a token.

A refused app shows the login's error and Entra's own code, never its description: that one quotes the tenant and the app.

A bad secret fails its own reads and its Health check. The Contract still loads, and the other Contracts are not affected.

### Moving from the azure vendor

Before slice 22.4 Azure was a vendor block (`vendor: azure` with `env` and `env_secrets`). That block is refused when the Contract loads, with a message naming the new fields.

| Before | Now |
|---|---|
| `vendor: azure` | Remove it. The integration's `name` is `azure` |
| `env: {AZURE_TENANT_ID: ...}` | `tenant: ...` |
| `env: {AZURE_CLIENT_ID: ...}` | `client_id: ...` |
| `env: {AZURE_SUBSCRIPTION_ID: ...}` | `subscription: ...` |
| `env_secrets: {AZURE_CLIENT_SECRET: azure-client-secret}` | `client_secret_secret: azure-client-secret` |
| `tools: {monitor_metrics_query: read, ...}` | `tools: [monitor_metrics_query, ...]`, or leave it out for all ten |
| `probe: ...` | Remove it. Health reads the resource groups |

- Nine tools keep their names. Their arguments are the Hub's own now: `resource_group`, `resource`, `minutes`, `metrics`, `workspace`, `query`. None takes a subscription or a tenant.
- `resource_get` is new. It stands in for the reads by product (`appservice_webapp_get`, `aks_cluster_get`, `compute_vm_get`, `sql_server_get` and the like).
- The other tools of Azure's server are gone (see Known limits).
- The app, its secret and its Reader role stay as they are. So do the Bill and a Prometheus with `auth: azure`.

### Known limits

- **One subscription per Contract.** A client's other subscriptions are not read.
- **Public Azure only.** Azure Government and Azure in China are not reached.
- **Not offered:** Advisor, quotas, App Service deployments and diagnostics, database parameters and schemas, storage containers and tables, Service Bus queues and topics, health models, web tests, a workspace's table list. Key Vault, app settings and Cosmos DB documents were never offered.
- **A web app's startup command is not read.** It is in the app's `config`, a resource of its own. The activity log says that the config was written, and by whom, not what it became. The stack (`linuxFxVersion`) is in the app's own properties. The console logs, when a workspace holds them, show the command as it ran.
- **A Container App's plain environment values are in its properties.** They go through the Hub's redaction like any tool answer. Its secrets are not: Azure returns those only to an action.
- **The activity log names the operation, not the new values.**
- **Only the first page of a list is read.** `more` says when there was another.
- **A resource group's or a resource's name with a space, or a letter outside ASCII, is refused.**
- **A KQL query is checked by its words.** A query that names another source is refused, also when the name is only inside a string. The app's role is what keeps a read inside the subscription.
- **An API version for `resource_get` is asked from Azure** once for each type: the type's default, else its newest that is no preview.
- **Read from one real subscription, once (2026-12-10):** a Linux web app with a workspace, in one tenant and one region. All ten tools answered. A service health event's own fields are still unseen: the sandbox had none. See [Phase 22](roadmap/phase-22.md#224-azure).
- **Resource Health can say `Available` for an app that fails every request.** It did in that read, 18 minutes after a startup command broke the app. The metrics and the logs showed the failure.
- A Scenario saved from a Contract with a `tools` list keeps that list, so its replay offers the same tools.

## No vendor's MCP server

The Hub runs no vendor's MCP server ([ADR 0007](adr/0007-integrations-are-the-hubs-own-code.md)). Every integration is a Builtin: `kubernetes`, `prometheus`, `runbooks`, `jira`, `servicenow`, `aws`, `datadog`, `grafana`, `gcp`, `azure`, `incidents` or `sizing`.

A block that is no Builtin's stops the Contract from loading. The error depends on the block:

| The block | What the error says |
|---|---|
| `vendor:` is `datadog`, `grafana`, `gcp` or `azure`, under any `name` | That it is a Builtin now, and which fields to write |
| Any other `vendor:` | `vendor 'x': the Hub runs no vendor's MCP server (ADR 0007)`, then the Builtins' names |
| A `name` that is no Builtin's, with no `vendor:` | `unknown integration 'x'`, then the Builtins' names |
| An entry that is not a block, like a bare name | `an integration is a block with a name` |

- **Moving an old block over:** [Grafana](#moving-from-the-grafana-vendor), [Google Cloud](#moving-from-the-gcp-vendor) and [Azure](#moving-from-the-azure-vendor) each have a table. Datadog never ran as a vendor: its fields are in [Datadog](#datadog).
- **Until slice 22.5** a block with `vendor:` named an entry in a registry in the Hub's code, and the Hub ran that vendor's server. The registry, its schema snapshots and the `squero integrations snapshot` command are deleted ([Phase 22](roadmap/phase-22.md#225-removal)).
- **A Scenario saved with a `vendor:` block can't be replayed.** It is refused with the same error.

## AWS

**AWS** is a builtin, `aws`. It is not a vendor.

### Why it is a builtin

AWS's official servers don't fit:

- The local CloudWatch server claims none of its tools read-only. So every call would need approval. It also adds 249 MB to the image.
- The remote AWS MCP Server reads data only through `run_script`. That tool claims to be destructive.

### The six read-only tools

| Area | Tools |
|---|---|
| Alarms | `describe_alarms` |
| Metrics | `list_metrics`, `get_metric_data` |
| Logs | `describe_log_groups`, `query_logs` (Logs Insights, stopped after 20 s) |
| What changed | `lookup_events` (CloudTrail management events) |

### How requests are signed

- The Hub signs each request itself, with SigV4.
- So the key never leaves the Hub.
- It sends the request only to one of the Contract's regions.

### Config

```yaml
integrations:
  - name: aws
    regions: [us-east-1]                        # the first is the default
    access_key_id: AKIA...                       # an IAM user's key
    secret_access_key_secret: aws-secret-key     # its secret, only from secrets.sops.yaml
```

### IAM user permissions

Make an IAM user with exactly these policies, and an access key for it:

- **CloudWatchReadOnlyAccess**
- **AWSCloudTrail_ReadOnlyAccess**

For the optimizer, add these permissions:

- `ce:GetCostAndUsage`, for its [Bill check](optimizer.md#bill-check).
- `ec2:DescribeSpotPriceHistory`, for its [spot list prices](optimizer.md#spot-nodes). This is from 0.59.0. Without it, the read is refused. A spot node is then priced at its discount, and the read waits a day.
- `aps:QueryMetrics` and `aps:ListAlerts`, only where a Prometheus uses `sigv4`: an [Amazon Managed Prometheus](optimizer.md#amazon-managed-prometheus-sigv4) workspace, whose requests this key signs (slice 19.1b).

Do **not** use ReadOnlyAccess. It also reads S3 objects, DynamoDB items and Lambda environment variables. Those are client data, and often secrets.

The health page reads the alarms in the first region.
