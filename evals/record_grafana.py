"""Record the Grafana Scenarios from the demo's LGTM stack: in kind (`make lgtm`), or
its image alone with Docker and demo/telemetry.py beside it (docs/development.md).

    kubectl --context kind-squero -n observability port-forward svc/lgtm 13000:3000 &
    GRAFANA_TOKEN=<a Viewer service account's token> \\
      uv run python evals/record_grafana.py [http://localhost:13000]

Every call goes through the Hub's real path (build_mcp: the grafana Builtin, its
grafana_* names, the Contract's token), so the recording lines up with replay. Each
tool keeps one result, matched on its datasource only: free-form LogQL, TraceQL and
time ranges still find it, a wrong datasource doesn't. docs/development.md says how
to make the service account on the demo stack.
"""

import asyncio
import os
import sys
from pathlib import Path
from typing import Any

import yaml
from fastmcp import Client
from pydantic import SecretStr

from squero import agent, contracts
from squero.config import Settings

OUT = Path(__file__).parent / "scenarios"

LOGS = [
    "list_datasources",
    "list_loki_label_names",
    "list_loki_label_values",
    "query_loki_stats",
    "query_loki_patterns",
    "query_loki_logs",
    "generate_deeplink",
]
TRACES = [*LOGS, "search_tempo_traces", "get_tempo_trace", "list_tempo_attribute_values"]


def alert(name: str, service: str, summary: str) -> dict[str, Any]:
    labels = {"alertname": name, "service_name": service, "severity": "warning"}
    return {
        "status": "firing",
        "commonLabels": {"alertname": name, "service_name": service},
        "alerts": [{"status": "firing", "labels": labels, "annotations": {"summary": summary}}],
    }


def result(r: Any) -> Any:
    """What replay serves: the tool's structured content, as FastMCP gives it."""
    if r.is_error:
        return {"error": r.content[0].text}
    data = r.structured_content
    return data["result"] if set(data) == {"result"} else data


async def record(url: str, token: str) -> None:
    grafana = {"name": "grafana", "url": url, "token_secret": "grafana-token"}
    c = contracts.build(
        {"id": "record", "name": "Record", "integrations": [grafana]},
        secrets={"grafana-token": SecretStr(token)},
    )
    toolbox = agent.build_mcp(c, Settings())

    async with Client(toolbox.mcp) as client:

        async def call(
            tools: dict[str, list[Any]], tool: str, keys: tuple[str, ...] = (), **args: Any
        ) -> Any:
            got = result(await client.call_tool(f"grafana_{tool}", args, raise_on_error=False))
            match = {k: v for k, v in args.items() if k in ("datasource_uid", *keys)}
            tools.setdefault(f"grafana_{tool}", []).append({"match": match, "result": got})
            return got

        async def common(tools: dict[str, list[Any]], service: str) -> tuple[str, str]:
            sources = await call(tools, "list_datasources")
            uid = {d["type"]: d["uid"] for d in sources["datasources"]}
            loki = uid["loki"]
            await call(tools, "list_loki_label_names", datasource_uid=loki)
            await call(tools, "list_loki_label_values", datasource_uid=loki, label="service_name")
            selector = f'{{service_name="{service}"}}'
            await call(tools, "query_loki_stats", datasource_uid=loki, logql=selector)
            await call(tools, "query_loki_patterns", datasource_uid=loki, logql=selector)
            await call(tools, "query_loki_logs", datasource_uid=loki, logql=selector, limit=50)
            # One Explore link per datasource: replay serves it for any query there.
            await call(tools, "generate_deeplink", datasource_uid=loki, query=selector)
            return loki, uid["tempo"]

        logs: dict[str, list[Any]] = {}
        await common(logs, "payments")

        traces: dict[str, list[Any]] = {}
        _, tempo = await common(traces, "storefront")
        query = '{resource.service.name="storefront" && duration > 2s}'
        found = await call(traces, "search_tempo_traces", datasource_uid=tempo, query=query)
        await call(
            traces,
            "list_tempo_attribute_values",
            datasource_uid=tempo,
            name="resource.service.name",
        )
        await call(traces, "generate_deeplink", datasource_uid=tempo, query=query)
        for t in found["traces"][:5]:
            await call(
                traces,
                "get_tempo_trace",
                ("trace_id",),
                datasource_uid=tempo,
                trace_id=t["trace_id"],
            )

    write(
        "grafana-log-patterns",
        "A Contract with Grafana only: payments charges fail, and only the logs say why, "
        "among noisier lines. Recorded from the demo's LGTM stack (demo/lgtm.yaml).",
        alert(
            "PaymentsHighErrorRate",
            "payments",
            "8% of POST /charge requests return 5xx over the last 10 minutes.",
        ),
        {
            "category": ["dependency_failure"],
            "keywords": ["fraud-check"],
            "links": 1,
            "max_tool_calls": 12,
        },
        LOGS,
        logs,
    )
    write(
        "grafana-slow-traces",
        "A Contract with Grafana only: product pages are slow, the logs say only that, and "
        "the traces show which span takes the time. Recorded from the demo's LGTM stack.",
        alert(
            "StorefrontHighLatency",
            "storefront",
            "p99 latency of GET /product/{sku} is above 2s.",
        ),
        {
            "category": ["dependency_failure", "app_error", "capacity"],
            "keywords": ["inventory"],
            "links": 1,
            "max_tool_calls": 12,
        },
        TRACES,
        traces,
    )


def write(
    name: str,
    description: str,
    alert: dict[str, Any],
    expect: dict[str, Any],
    allowed: list[str],
    tools: dict[str, list[Any]],
) -> None:
    body = {
        "description": description,
        "clusters": {},
        "integrations": [{"name": "grafana", "tools": allowed}],
        "alert": alert,
        "expect": expect,
        "tools": tools,
    }
    path = OUT / f"{name}.yaml"
    path.write_text(yaml.safe_dump(body, sort_keys=False, width=100, allow_unicode=True))
    print(f"wrote {path} ({path.stat().st_size // 1024} KiB)")


if __name__ == "__main__":
    if not os.environ.get("GRAFANA_TOKEN"):
        sys.exit("set GRAFANA_TOKEN: a Viewer service account's token for that Grafana")
    address = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:13000"
    asyncio.run(record(address, os.environ["GRAFANA_TOKEN"]))
