---
status: accepted
---

# Every Integration is the Hub's own code; no vendor MCP server

**Decision in one line:** the Hub calls each vendor's API itself, from a Builtin it wrote, and no longer starts or calls a vendor's MCP server.

_Decided 2026-12-06. It supersedes the "Vendor MCP servers" consequence of [ADR 0002](0002-hub-and-relay.md), slice by slice, in [Phase 22](../roadmap/phase-22.md)._

## Context

Until Phase 22 the Hub had two kinds of Integration.

- **Builtins:** the Hub's own tools. Three of them call a vendor's REST API with `httpx`: `aws`, `jira` and `servicenow`.
- **Vendor servers:** a vendor's own MCP server from the Hub's registry (`servers/vendors.py`). Grafana's and Azure's ran as pinned binaries on the Hub. Google Cloud's were remote, and Datadog's was to be.

The second kind was Phase 4's plan: "vendor MCP servers where they're good, our own where they're missing". It kept costing more than it saved:

- The model saw 695 KB of tool schemas the Hub didn't write, saved as schema snapshots.
- A remote Vendor server is unpinned. Its tools change without a commit here.
- Datadog's and New Relic's list no tools without a login. Slice 19.6a existed only for that.
- A refused login showed as "the vendor offers no tools", not as a refusal.
- A tool the vendor didn't annotate read-only needed an approval on every call.
- A vendor's binary ran on the Hub, beside every Contract's secrets.

`aws` had already left that path in slice 5.2a, for the same reasons.

## Decision

Every Integration is a **Builtin**. One module in `servers/` per Integration, in the shape `aws` and `servicenow` already have:

| Part | What it is |
|---|---|
| A typed Contract block | A `Strict` model with the vendor's own fields. Secrets by name |
| `build_server(...)` | One in-process MCP server for one Contract. The credential stays in its closure |
| Tools | Fixed, typed functions, each annotated read-only |
| `ACCESS` | The Hub's own read and write list for those tools (ADR 0002) |
| `GUIDE` | How to investigate with it, in the prompt only when the Contract has it |
| A probe | One real, authenticated read for the Health page |

## Rules

### The Hub writes every request

- A tool is one fixed read: a GET, or a POST that only searches or queries.
- The model passes values. It never passes a path, a method, a host or a header.
- No tool takes "any endpoint on an allowlist".
- *Why:* a request the model writes can only be checked by pattern. A request the Hub writes needs no check.

### The host is fixed

- The Hub's code names the host, or one of a fixed list of the vendor's sites (Datadog's seven).
- Where a vendor has no fixed host (Grafana), it is the Contract's own `https://` URL. Plain `http://` is taken only for `localhost` and `127.0.0.1`, a port-forward on the Hub's own machine (slice 22.2).
- A redirect is never followed.
- *Why:* the credential follows the request.

### No vendor SDK

- `httpx` and the standard library only, as `aws` signs SigV4 by hand.
- *Why:* an SDK is the vendor's code beside every Contract's secrets again, and one more thing to pin.

### Nothing copied

- HolmesGPT and OpenSRE call vendor APIs from their own code, and showed which endpoints an investigation needs. Both are Apache 2.0.
- The Hub takes their ideas, not their code, as `decisions.md` says of every inspiration.

### The Tool surface is kept

- Each Builtin's Tool surface is a committed file, and a test compares it with the code.
- A change to it fails that test until the file is regenerated, which is when the evals are rerun.

## What stays the same

- **The Hub's list decides read or write** (ADR 0002). It moves from the Contract's `tools` map into the module's `ACCESS`. A tool not on it is hidden.
- **The approval gate.** `gated()` is not touched. A Builtin's write tool, if one is ever added, is `write` on the list and pauses.
- **Isolation.** One server per Contract. Each slice has a test with two Contracts: A's credential goes only to A's host.
- **Redaction, spill, Masking and the Kill switch.** They sit in the agent's middleware, before any tool.
- **Cloud and vendor Integrations stay Direct.** A Relay still runs only Kubernetes and Prometheus.

## What changes for a Contract

- **Its block is typed.** `name: datadog` with `site` and `token_secret`, not `vendor:` with `env` and `env_secrets`.
- **Its tool list is optional.** `tools: [names]` narrows the Builtin's set. Without it the whole set is on.
  - *Why:* every tool is a read the Hub wrote, so naming each one protects nothing. `aws` works this way.
- **The old block is refused at load** once its Integration's slice ships, with a message that names the new fields.

## Consequences

- **The Hub owns each vendor's API drift.** A changed field breaks a tool until its fixture is recorded again. CI can't see it. The Health probe and live checks can.
- **Fewer tools.** Azure's 62 are not rewritten. A Builtin starts with what a Scenario uses and grows when a client needs more.
- **Every migration changes what the model sees.** Each one records its Scenarios again from a real system and reruns the evals.
- **No vendor code runs on the Hub.** `mcp-grafana` left the image in slice 22.2, Google's remote servers stopped being called in 22.3, and `azmcp` left the image in 22.4, with the last schema snapshot. The empty registry was deleted in slice 22.5, with the `vendor` Contract block.
- **A vendor behind a login is no longer special.** A refused login is a refused request, shown by its status.

## Considered Options

- **Keep both kinds.**
  - Nothing to migrate.
  - But two frameworks to keep safe, and each new vendor reopens the same questions: which tools, annotated or not, pinned or not.
- **Move only the remote ones** (Google Cloud, Datadog) and keep the two binaries.
  - Half the work.
  - But the registry, the snapshots and the subprocess rules all stay for two entries.
- **A `Toolset` class of the Hub's own**, as HolmesGPT has.
  - A familiar shape.
  - But the approval gate, the Relay's forwarding, the audit log and replay all hang on the in-process MCP root. A second shape would need each of them again.
- **One general tool per vendor that calls any allowlisted endpoint.**
  - The widest reach for the least code.
  - But the model would write the request, and the allowlist would be the only check.
