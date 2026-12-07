"""Record the Azure Scenario from a sandbox subscription.

A Linux App Service web app that worked until its startup command was changed to
`node missing.js`, then served 5xx under traffic. Record it with the Contract's
app registration only (docs/contracts.md, "Azure"):

    AZURE_TENANT_ID=... AZURE_CLIENT_ID=... AZURE_SUBSCRIPTION_ID=... \\
      AZURE_CLIENT_SECRET=... SQUERO_SCRUB='{"real": "fake", ...}' \\
      uv run python evals/record_azure.py <resource group> <app>

Every call goes through the Hub's real path (build_mcp: the azure Builtin, its azure_*
names, a token taken for the app), so the recording lines up with replay.

This repo is public: every result is scrubbed before it is written. The ids, the
resource group and app names map to fixed fakes, and SQUERO_SCRUB adds the rest (the
caller's email, the workspace's name and id, the plan's name). Nothing is written if a
real value survives.
Each tool keeps one result, whatever its arguments; resource_get keeps the plan too,
matched on its id. The log query is recorded only if the subscription has a workspace.
The Scenario's time keyword is the minute of the newest config write the activity
log has.
"""

import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any

import yaml
from fastmcp import Client
from pydantic import SecretStr
from scrub import refuse_leaks, scrubber  # evals/scrub.py, next to this file

from squero import agent, contracts
from squero.config import Settings

OUT = Path(__file__).parent / "scenarios"
SUBSCRIPTION, TENANT, CLIENT = (f"00000000-0000-0000-0000-00000000a00{i}" for i in (1, 2, 3))
RG, APP = "shop-prod-rg", "shop-web"
DROPPED = {"claims", "httpRequest"}  # the Builtin never asks for them; never written either
MINUTES = 180
LOGS = (
    "AppServiceConsoleLogs | project TimeGenerated, Level, ResultDescription "
    "| order by TimeGenerated desc"
)
DESCRIPTION = (
    "A Contract with Azure only: a Linux App Service web app worked until its startup "
    "command was changed, then served 5xx. Recorded from a sandbox subscription through "
    "the azure Builtin (evals/record_azure.py)."
)


def result(r: Any) -> Any:
    """What replay serves: the tool's structured content, as FastMCP gives it."""
    if r.is_error:
        return {"error": r.content[0].text}
    data = r.structured_content
    return data["result"] if set(data) == {"result"} else data


def fakes_and_scrub(rg: str, app: str) -> tuple[dict[str, str], Any]:
    fakes = {
        os.environ["AZURE_SUBSCRIPTION_ID"]: SUBSCRIPTION,
        os.environ["AZURE_TENANT_ID"]: TENANT,
        os.environ["AZURE_CLIENT_ID"]: CLIENT,
        rg: RG,
        app: APP,
        **json.loads(os.environ.get("SQUERO_SCRUB", "{}")),
    }
    return fakes, scrubber(fakes, DROPPED)


def alert() -> dict[str, Any]:
    labels = {
        "alertname": "AppServiceHttp5xx",
        "resource_group": RG,
        "app": APP,
        "severity": "critical",
    }
    summary = f"More than half of the requests to App Service {APP} return 5xx."
    return {
        "status": "firing",
        "commonLabels": {"alertname": "AppServiceHttp5xx", "app": APP},
        "alerts": [{"status": "firing", "labels": labels, "annotations": {"summary": summary}}],
    }


def changed(entries: list[dict[str, Any]]) -> str:
    """The minute of the newest config write, as the Report must name it: HH:MM."""
    for e in entries:
        if str(e.get("operation", "")).lower().endswith("/sites/config/write"):
            return str(e["time"])[11:16]
    sys.exit("not written: the activity log has no config write of the app")


def write(tools: dict[str, list[Any]], fakes: dict[str, str], note: str = "") -> None:
    """The Scenario, with the tools the recording has."""
    entries = tools["azure_monitor_activitylog_list"][0]["result"]["entries"]
    body = {
        "description": DESCRIPTION + note,
        "clusters": {},
        "integrations": [{"name": "azure", "tools": [t.removeprefix("azure_") for t in tools]}],
        "alert": alert(),
        "expect": {
            "category": ["bad_config", "bad_rollout"],
            "keywords": ["config", changed(entries)],
            "max_tool_calls": 12,
        },
        "tools": tools,
    }
    text = yaml.safe_dump(body, sort_keys=False, width=100, allow_unicode=True)
    refuse_leaks(text, fakes)
    path = OUT / "azure-appservice-bad-startup.yaml"
    path.write_text(text)
    print(f"wrote {path} ({path.stat().st_size // 1024} KiB)", file=sys.stderr)


async def record(rg: str, app: str) -> None:
    fakes, scrub = fakes_and_scrub(rg, app)
    azure = {
        "name": "azure",
        "tenant": os.environ["AZURE_TENANT_ID"],
        "client_id": os.environ["AZURE_CLIENT_ID"],
        "subscription": os.environ["AZURE_SUBSCRIPTION_ID"],
        "client_secret_secret": "azure-client-secret",
    }
    secret = {"azure-client-secret": SecretStr(os.environ["AZURE_CLIENT_SECRET"])}
    c = contracts.build({"id": "record", "name": "Record", "integrations": [azure]}, secrets=secret)
    toolbox = agent.build_mcp(c, Settings())
    tools: dict[str, list[Any]] = {}

    async with Client(toolbox.mcp) as client:

        async def call(tool: str, **args: Any) -> Any:
            got = result(await client.call_tool(f"azure_{tool}", args, raise_on_error=False))
            print(f"{tool}: {str(scrub(got))[:150]}", file=sys.stderr)
            if "error" in got:
                sys.exit(f"not written: azure_{tool} failed")
            return got

        def keep(tool: str, got: Any, **match: Any) -> None:
            kept = {"match": scrub(match), "result": scrub(got)}
            tools.setdefault(f"azure_{tool}", []).append(kept)

        keep("group_list", await call("group_list"))
        resources = await call("group_resource_list", resource_group=rg)
        keep("group_resource_list", resources)
        ids = {r["type"].lower(): r["id"] for r in resources["resources"]}
        site, plan = ids["microsoft.web/sites"], ids["microsoft.web/serverfarms"]
        keep("resource_get", await call("resource_get", resource=plan), resource=plan)
        keep("resource_get", await call("resource_get", resource=site))
        keep(
            "monitor_activitylog_list",
            await call("monitor_activitylog_list", resource=site, minutes=MINUTES, limit=20),
        )
        definitions = await call("monitor_metrics_definitions", resource=site)
        keep("monitor_metrics_definitions", definitions)
        keep(
            "monitor_metrics_query",
            await call(
                "monitor_metrics_query",
                resource=site,
                metrics=["Requests", "Http2xx", "Http5xx"],
                minutes=MINUTES,
            ),
        )
        keep(
            "resourcehealth_availability-status_get",
            await call("resourcehealth_availability-status_get", resource_group=rg),
        )
        keep("resourcehealth_health-events_list", await call("resourcehealth_health-events_list"))
        found = await call("monitor_workspace_list")
        keep("monitor_workspace_list", found)
        if found["workspaces"]:
            keep(
                "monitor_workspace_log_query",
                await call(
                    "monitor_workspace_log_query",
                    workspace=found["workspaces"][0]["id"],
                    query=LOGS,
                    minutes=MINUTES,
                    limit=30,
                ),
            )

    write(tools, fakes)


if __name__ == "__main__":
    needed = ("AZURE_TENANT_ID", "AZURE_CLIENT_ID", "AZURE_SUBSCRIPTION_ID", "AZURE_CLIENT_SECRET")
    if not all(os.environ.get(v) for v in needed) or len(sys.argv) != 3:
        sys.exit(f"set {', '.join(needed)} and give the resource group and the app")
    asyncio.run(record(sys.argv[1], sys.argv[2]))
