"""Record the Google Cloud Scenarios from a sandbox project.

A Cloud Run service, checkout, worked until a new revision set its inventory timeout
(UPSTREAM_TIMEOUT_MS) to 1 ms, then answered 503 under traffic. Record it with the
Contract's read-only service account key only (docs/contracts.md, "Google Cloud"):

    GOOGLE_SERVICE_ACCOUNT_KEY="$(cat key.json)" SQUERO_SCRUB='{"real": "fake", ...}' \\
      uv run python evals/record_gcp.py <project> <number>

Every call goes through the Hub's real path (build_mcp: the gcp Builtin, its gcp_*
names, a token minted from the key), so the recording lines up with replay.

This repo is public: the project id and number and the key's own email map to fixed
fakes, and SQUERO_SCRUB adds the rest (the deployer's email). Nothing is written if a
real value survives.
Each tool keeps one result, whatever its filter or query; a trace is matched on its
id. list_log_entries' one result is three real calls merged, newest first: the
revisions' errors (the newest thirty), their startup lines, and Cloud Run's audit
entries (the deploys). The errors come first and fill the output cap, so who deployed
is only past it: gcp-who-deployed needs read_more.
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
PROJECT, NUMBER = "shop-prod-4f2a", "100000000001"
MINUTES = 40
RUN = 'resource.type="cloud_run_revision"'
PROMQL = (
    "sum by (revision_name, response_code_class) "
    '(increase(run_googleapis_com:request_count{monitored_resource="cloud_run_revision"}[5m]))'
)
SCENARIOS: dict[str, dict[str, Any]] = {
    "gcp-cloudrun-bad-timeout": {
        "description": "A Contract with Google Cloud only: the checkout Cloud Run service "
        "worked until a new revision set its inventory timeout to 1 ms, then answered "
        "503. Recorded from a sandbox project through the gcp Builtin "
        "(evals/record_gcp.py).",
        "alert": {
            "status": "firing",
            "commonLabels": {"alertname": "CloudRunHigh5xx", "service_name": "checkout"},
            "alerts": [
                {
                    "status": "firing",
                    "labels": {
                        "alertname": "CloudRunHigh5xx",
                        "service_name": "checkout",
                        "severity": "critical",
                    },
                    "annotations": {
                        "summary": "More than half of the requests to Cloud Run service "
                        "checkout return 5xx."
                    },
                }
            ],
        },
        "expect": {
            "category": ["bad_config", "bad_rollout"],
            "keywords": ["timeout", "00002"],
            "max_tool_calls": 12,
        },
    },
    "gcp-who-deployed": {
        "description": "A Question whose answer lies past the output cap: who deployed the "
        "checkout revision that broke it is only in the audit entries of the recorded log "
        "result, behind the newest errors, so the model must read the stored rest "
        "(read_more). Replay gives every list_log_entries call that one result, whatever "
        "its filter. Same recording as gcp-cloudrun-bad-timeout (evals/record_gcp.py).",
        "question": "Who deployed the checkout Cloud Run revision that started returning "
        "503s, and when?",
        "expect": {
            "keywords": ["oncall@example.com"],
            "evidence": ["gcp_list_log_entries"],
            "max_tool_calls": 8,
        },
    },
}


def result(r: Any) -> Any:
    """What replay serves: the tool's structured content, as FastMCP gives it."""
    if r.is_error:
        return {"error": r.content[0].text}
    data = r.structured_content
    return data["result"] if set(data) == {"result"} else data


def write(tools: dict[str, list[Any]], fakes: dict[str, str], note: str = "") -> None:
    """Both Scenarios from one recording, each with the tools the recording has."""
    allowed = [name.removeprefix("gcp_") for name in tools]
    for name, scenario in SCENARIOS.items():
        body = {
            "description": scenario["description"] + note,
            "clusters": {},
            "integrations": [{"name": "gcp", "tools": allowed}],
            **{k: v for k, v in scenario.items() if k != "description"},
            "tools": tools,
        }
        text = yaml.safe_dump(body, sort_keys=False, width=100, allow_unicode=True)
        refuse_leaks(text, fakes)
        path = OUT / f"{name}.yaml"
        path.write_text(text)
        print(f"wrote {path} ({path.stat().st_size // 1024} KiB)", file=sys.stderr)


async def record(project: str, number: str, key: str) -> None:
    fakes = {
        project: PROJECT,
        number: NUMBER,
        json.loads(key)["client_email"]: f"squero@{PROJECT}.iam.gserviceaccount.com",
        **json.loads(os.environ.get("SQUERO_SCRUB", "{}")),
    }
    scrub = scrubber(fakes, set())
    gcp = {"name": "gcp", "project": project, "key_secret": "gcp-key"}
    c = contracts.build(
        {"id": "record", "name": "Record", "integrations": [gcp]},
        secrets={"gcp-key": SecretStr(key)},
    )
    toolbox = agent.build_mcp(c, Settings())
    tools: dict[str, list[Any]] = {}

    async with Client(toolbox.mcp) as client:

        async def call(tool: str, **args: Any) -> Any:
            got = result(await client.call_tool(f"gcp_{tool}", args, raise_on_error=False))
            print(f"{tool}: {str(scrub(got))[:150]}", file=sys.stderr)
            if "error" in got:
                sys.exit(f"not written: gcp_{tool} failed")
            return got

        def keep(tool: str, got: Any, **match: Any) -> None:
            tools.setdefault(f"gcp_{tool}", []).append({"match": match, "result": scrub(got)})

        keep("list_log_names", await call("list_log_names"))
        logs = [
            await call("list_log_entries", minutes=MINUTES, limit=limit, filter=asked)
            for asked, limit in (
                (f"{RUN} AND severity>=ERROR", 30),
                (f'{RUN} AND jsonPayload.message:"listening"', 10),
                ('protoPayload.serviceName="run.googleapis.com"', 10),
            )
        ]
        merged = [e for found in logs for e in found["entries"]]
        merged.sort(key=lambda e: e.get("timestamp") or "", reverse=True)
        keep("list_log_entries", {"entries": merged, "more": False})
        keep(
            "list_metric_descriptors",
            await call(
                "list_metric_descriptors",
                filter='metric.type = starts_with("run.googleapis.com/request")',
            ),
        )
        keep(
            "list_timeseries",
            await call(
                "list_timeseries",
                filter='metric.type="run.googleapis.com/request_count"',
                minutes=MINUTES,
                align="sum",
            ),
        )
        keep("query_range", await call("query_range", query=PROMQL, minutes=MINUTES))
        traces = await call("list_traces", minutes=MINUTES)
        keep("list_traces", traces)
        for trace in traces["traces"][:3]:
            found = await call("get_trace", trace_id=trace["trace_id"])
            keep("get_trace", found, trace_id=trace["trace_id"])

    write(tools, fakes)


if __name__ == "__main__":
    if not os.environ.get("GOOGLE_SERVICE_ACCOUNT_KEY") or len(sys.argv) != 3:
        sys.exit("set GOOGLE_SERVICE_ACCOUNT_KEY and give the project's id and its number")
    asyncio.run(record(sys.argv[1], sys.argv[2], os.environ["GOOGLE_SERVICE_ACCOUNT_KEY"]))
