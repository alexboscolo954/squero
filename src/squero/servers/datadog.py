"""Datadog MCP server: the Contract's Datadog organization, read-only (slice 22.1b).
A Builtin (ADR 0007): the Hub's own code over Datadog's API, not Datadog's MCP server.

Monitors, logs, metrics, traces and events, with the Contract's one access token as a
Bearer header to `api.<site>` and nowhere else. The server writes every request: the
model passes Datadog's query strings and a few bounded values, never a path, a method
or a host. The token's scopes are the hard limit: each product's read scope.

Which endpoints to read was learned from HolmesGPT and OpenSRE (both Apache 2.0).
No code of theirs is here.
"""

import json
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

import httpx
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import SecretStr

from squero.safety import truncate
from squero.servers import Access

READ = ToolAnnotations(read_only_hint=True, open_world_hint=False)
TOOLS = (
    "search_monitors",
    "search_logs",
    "aggregate_logs",
    "query_metrics",
    "search_metrics",
    "search_spans",
    "aggregate_spans",
    "search_events",
)
PROBE = "search_monitors"  # Health reads it: a Contract's `tools` must keep it
WEEK = 7 * 24 * 60  # minutes: how far back any tool reads
ROWS, MAX_ROWS = 50, 100
MESSAGE_LIMIT = 1000  # chars of one log's or event's message
ATTRIBUTES_LIMIT = 500  # chars of one row's own attributes, as JSON
SERIES = 20  # metric series in one answer
POINTS = 300  # the newest points of one series
FACETS = 2  # facets one aggregation groups by
GROUPS = 20  # groups per facet, the largest first
BUCKETS = 100  # buckets in one answer
METRICS = 100  # metric names in one answer
PAGE = 10_000  # the most names Datadog lists in one answer
WHY_LIMIT = 200
Aggregation = Literal["count", "avg", "median", "pc75", "pc90", "pc95", "pc98", "pc99"]

INTRO = (
    "Datadog (datadog_ tools) is this client's monitoring. A `query` is in Datadog's "
    "own search syntax."
)
SENTENCES = {
    "search_monitors": (
        "What is alerting: datadog_search_monitors (status:alert) gives each monitor's "
        "query and tags."
    ),
    "search_logs": "Logs: datadog_search_logs (service:checkout status:error).",
    "aggregate_logs": (
        "Where the errors are: datadog_aggregate_logs counts logs by a facet (service, "
        "status, @http.status_code)."
    ),
    "search_metrics": "Metric names: datadog_search_metrics.",
    "query_metrics": (
        "A metric over time: datadog_query_metrics "
        "(avg:system.cpu.user{service:checkout} by {host})."
    ),
    "search_spans": "Traces: datadog_search_spans (service:checkout status:error).",
    "aggregate_spans": (
        "Latency: datadog_aggregate_spans (pc95 of @duration by resource_name; "
        "@duration is in nanoseconds)."
    ),
    "search_events": (
        "What changed: datadog_search_events around the onset (deploys, monitor alerts)."
    ),
}
OUTRO = (
    "When a tool says Datadog's rate limit is reached, don't call it again before the "
    "time it names: go on with other Evidence."
)


def offered(tools: Sequence[str] | None) -> tuple[str, ...]:
    """The tools a Contract has: all, or the ones its `tools` list names."""
    return tuple(t for t in TOOLS if tools is None or t in tools)


def access(tools: Sequence[str] | None = None) -> dict[str, Access]:
    """The Hub's list (ADR 0002): every tool is a read."""
    return dict.fromkeys(offered(tools), "read")


def guide(tools: Sequence[str] | None = None) -> str:
    """The prompt's paragraph, naming only the tools this Contract has."""
    return " ".join([INTRO, *(SENTENCES[t] for t in offered(tools)), OUTRO]) + "\n"


def _obj(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _rows(value: Any) -> list[dict[str, Any]]:
    return [r for r in value if isinstance(r, dict)] if isinstance(value, list) else []


def _message(attributes: dict[str, Any]) -> str:
    said = attributes.get("message")
    return said if isinstance(said, str) else ""


def _text(value: Any, limit: int = 200) -> str | None:
    return value[:limit] if isinstance(value, str) and value else None


def _strings(value: Any, limit: int = 20) -> list[str]:
    found = [v[:200] for v in value if isinstance(v, str)] if isinstance(value, list) else []
    return found[:limit]


def _compact(value: Any) -> str | None:
    """A row's own attributes as one line of JSON, cut."""
    return json.dumps(value, default=str)[:ATTRIBUTES_LIMIT] if _obj(value) else None


def _iso(seconds: Any) -> str | None:
    if isinstance(seconds, bool) or not isinstance(seconds, int | float):
        return None
    try:
        return datetime.fromtimestamp(seconds, UTC).strftime("%FT%TZ")
    except (ValueError, OverflowError, OSError):  # not a time: a third party's number
        return None


def _iso_ms(ms: Any) -> str | None:
    """A point's time: Datadog gives milliseconds."""
    return None if isinstance(ms, bool) or not isinstance(ms, int | float) else _iso(ms / 1000)


def _duration_ms(start: Any, end: Any) -> float | None:
    try:
        took = datetime.fromisoformat(end) - datetime.fromisoformat(start)
    except (TypeError, ValueError):
        return None
    return round(took.total_seconds() * 1000, 3)


def _why(data: Any, token: str) -> str:
    """Datadog's own words for a refusal, on one line: `errors` is a list of strings,
    or of objects with a detail or a title. The token never shows, even if echoed."""
    errors = _obj(data).get("errors")
    said = []
    for e in errors if isinstance(errors, list) else []:
        e = e.get("detail") or e.get("title") if isinstance(e, dict) else e
        if isinstance(e, str):
            said.append(e)
    line = " ".join(" ".join(said).split())
    return (line.replace(token, "[token]") if token else line)[:WHY_LIMIT]


def build_server(
    site: str,
    token: SecretStr,
    tools: Sequence[str] | None = None,
    http: httpx.Client | None = None,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> FastMCP:
    http = http or httpx.Client(timeout=20)
    base = f"https://api.{site}"
    mcp = FastMCP("datadog", instructions="Read the Contract's Datadog organization.")

    def api(
        method: str,
        path: str,
        params: dict[str, str] | None = None,
        body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        secret = token.get_secret_value()
        headers = {"Authorization": f"Bearer {secret}", "Accept": "application/json"}
        try:
            resp = http.request(
                method,
                base + path,
                params=params,
                json=body,
                headers=headers,
                follow_redirects=False,  # the token goes to api.<site> and nowhere else
            )
        except httpx.HTTPError as e:
            raise ToolError(f"Datadog unreachable: {type(e).__name__}") from None
        if resp.status_code == 429:  # never retried: it would spend the same limit
            reset = resp.headers.get("x-ratelimit-reset", "")
            known = reset.isascii() and reset.isdigit()  # int() would refuse a "²"
            wait = f"it resets in {int(reset)} seconds" if known else "wait a minute"
            raise ToolError(
                f"Datadog's rate limit is reached: {wait}. Don't call this tool again "
                "before then; go on with other Evidence."
            )
        try:
            data = resp.json()
        except ValueError:
            data = None
        if resp.status_code != 200:
            said = _why(data, secret) or resp.reason_phrase
            raise ToolError(f"Datadog error {resp.status_code}: {said}")
        if not isinstance(data, dict):  # a proxy's page, or a login page
            raise ToolError("Datadog error: its answer was not the API's")
        return data

    def since(minutes: int) -> tuple[datetime, datetime]:
        end = now()
        return end - timedelta(minutes=max(1, min(minutes, WEEK))), end

    def window(query: str, minutes: int) -> dict[str, str]:
        """A search's filter: Datadog's query, between two times in milliseconds."""
        start, end = since(minutes)
        ms = [str(int(t.timestamp() * 1000)) for t in (start, end)]
        return {"query": query, "from": ms[0], "to": ms[1]}

    def page(limit: int) -> dict[str, Any]:
        return {"sort": "-timestamp", "page": {"limit": max(1, min(limit, MAX_ROWS))}}

    def more(data: dict[str, Any]) -> bool:
        """Datadog has older rows than the ones it gave."""
        return bool(_obj(_obj(data.get("meta")).get("page")).get("after"))

    def partial(data: dict[str, Any]) -> dict[str, str]:
        if _obj(data.get("meta")).get("status") != "timeout":
            return {}
        return {"partial": "Datadog timed out: these are some of the rows. Narrow the query."}

    def compute(
        group_by: list[str], measure: str | None, aggregation: str
    ) -> dict[str, list[dict[str, Any]]]:
        """One number per group: a count, or one statistic of one measure."""
        if len(group_by) > FACETS:
            raise ToolError(f"group by at most {FACETS} facets")
        if aggregation != "count" and not measure:
            raise ToolError(f"{aggregation} needs a measure, such as @duration")
        metric = {"metric": measure} if aggregation != "count" else {}
        sort = {"type": "measure", "aggregation": aggregation, "order": "desc", **metric}
        return {
            "compute": [{"aggregation": aggregation, "type": "total", **metric}],
            "group_by": [{"facet": f, "limit": GROUPS, "sort": sort} for f in group_by],
        }

    def buckets(found: list[tuple[Any, Any]]) -> dict[str, Any]:
        """(by, computed) pairs as rows: each group's values and its one number."""
        rows = [
            {
                "by": {str(k)[:100]: str(v)[:200] for k, v in _obj(by).items()},
                "value": _obj(computed).get("c0"),
            }
            for by, computed in found
        ]
        return {"buckets": rows[:BUCKETS], "more": max(0, len(rows) - BUCKETS)}

    def tool(fn: Callable[..., Any]) -> Callable[..., Any]:
        if fn.__name__ in offered(tools):
            mcp.tool(annotations=READ)(fn)
        return fn

    @tool
    def search_monitors(query: str = "", limit: int = ROWS) -> dict[str, Any]:
        """Monitors of this Contract's Datadog organization with their status (Alert,
        Warn, No Data, OK). `query` is Datadog's monitor search: status:alert,
        tag:service:checkout, or words of a monitor's name. Empty lists them all."""
        params = {"page": "0", "per_page": str(max(1, min(limit, MAX_ROWS)))}
        if query.strip():
            params["query"] = query
        data = api("GET", "/api/v1/monitor/search", params=params)
        found = [
            {
                "id": m.get("id") if isinstance(m.get("id"), int) else None,
                "name": _text(m.get("name")),
                "status": _text(m.get("status"), 40),
                "type": _text(m.get("type"), 60),
                "query": _text(m.get("query"), 500),
                "tags": _strings(m.get("tags")),
                "groups": _strings(m.get("scopes"), 10),
                "last_triggered": _iso(m.get("last_triggered_ts")),
            }
            for m in _rows(data.get("monitors"))
        ]
        total = _obj(data.get("metadata")).get("total_count")
        return {"total": total if isinstance(total, int) else len(found), "monitors": found}

    @tool
    def search_logs(query: str, minutes: int = 60, limit: int = ROWS) -> dict[str, Any]:
        """Logs of the last `minutes` matching Datadog's log search, newest first:
        service:checkout status:error, @http.status_code:>=500, or quoted words of the
        message. At most 100 rows."""
        body = {"filter": window(query, minutes), **page(limit)}
        data = api("POST", "/api/v2/logs/events/search", body=body)
        logs = []
        for row in _rows(data.get("data")):
            a = _obj(row.get("attributes"))
            logs.append(
                {
                    "timestamp": _text(a.get("timestamp"), 40),
                    "status": _text(a.get("status"), 40),
                    "service": _text(a.get("service")),
                    "host": _text(a.get("host")),
                    "message": truncate(_message(a), MESSAGE_LIMIT),
                    "attributes": _compact(a.get("attributes")),
                    "tags": _strings(a.get("tags")),
                }
            )
        return {"logs": logs, "more": more(data), **partial(data)}

    @tool
    def aggregate_logs(
        query: str,
        group_by: list[str] | None = None,
        aggregation: Aggregation = "count",
        measure: str | None = None,
        minutes: int = 60,
    ) -> dict[str, Any]:
        """Count the logs of the last `minutes` matching Datadog's log search, by up
        to 2 facets (service, status, host, @http.status_code): the 20 largest groups
        of each. Or, with `aggregation` and a `measure` (such as @duration), that
        statistic of the measure instead of a count."""
        body = {"filter": window(query, minutes), **compute(group_by or [], measure, aggregation)}
        data = api("POST", "/api/v2/logs/analytics/aggregate", body=body)
        rows = _rows(_obj(data.get("data")).get("buckets"))
        found = buckets([(r.get("by"), r.get("computes")) for r in rows])
        return {**found, **partial(data)}

    @tool
    def query_metrics(query: str, minutes: int = 60) -> dict[str, Any]:
        """One Datadog metric query over the last `minutes`, such as
        avg:system.cpu.user{service:checkout} by {host}: each series' points, oldest
        first. At most 20 series."""
        start, end = since(minutes)
        params = {
            "from": str(int(start.timestamp())),
            "to": str(int(end.timestamp())),
            "query": query,
        }
        data = api("GET", "/api/v1/query", params=params)
        if data.get("status") == "error":  # a 200 that says the query is wrong
            said = " ".join(str(data.get("error") or "the query failed").split())
            raise ToolError(f"Datadog error: {said[:WHY_LIMIT]}")
        found = _rows(data.get("series"))
        series = []
        for s in found[:SERIES]:
            pointlist = s.get("pointlist")
            points = [
                [when, p[1]]
                for p in (pointlist if isinstance(pointlist, list) else [])
                if isinstance(p, list) and len(p) == 2 and (when := _iso_ms(p[0]))
            ]
            unit = _rows(s.get("unit"))
            series.append(
                {
                    "series": _text(s.get("expression"), 500) or _text(s.get("metric"), 500),
                    "scope": _text(s.get("scope"), 500),
                    "unit": _text(unit[0].get("name"), 40) if unit else None,
                    "points": points[-POINTS:],
                }
            )
        return {"series": series, "more": max(0, len(found) - SERIES)}

    @tool
    def search_metrics(name: str = "", tags: str = "", minutes: int = 60) -> dict[str, Any]:
        """Names of the metrics that reported in the last `minutes`, those containing
        `name` (system.cpu, checkout). `tags` narrows to metrics sent with those tags
        (service:checkout, env:prod AND team:shop). At most 100 names."""
        start, end = since(minutes)
        params = {
            "window[seconds]": str(int((end - start).total_seconds())),
            "page[size]": str(PAGE),
        }
        if tags.strip():
            params["filter[tags]"] = tags
        data = api("GET", "/api/v2/metrics", params=params)
        every = sorted({m["id"] for m in _rows(data.get("data")) if isinstance(m.get("id"), str)})
        found = [m[:200] for m in every if name.strip().lower() in m.lower()]
        out: dict[str, Any] = {
            "metrics": found[:METRICS],
            "more": max(0, len(found) - METRICS),
        }
        if _obj(_obj(data.get("meta")).get("pagination")).get("next_cursor"):
            out["partial"] = f"Only the first {PAGE} metrics were searched: narrow with tags."
        return out

    @tool
    def search_spans(query: str, minutes: int = 60, limit: int = ROWS) -> dict[str, Any]:
        """Spans (traces) of the last `minutes` matching Datadog's span search, newest
        first: service:checkout status:error, resource_name:"GET /cart",
        @duration:>1s. At most 100 rows."""
        attributes = {"filter": window(query, minutes), **page(limit)}
        body = {"data": {"type": "search_request", "attributes": attributes}}
        data = api("POST", "/api/v2/spans/events/search", body=body)
        spans = []
        for row in _rows(data.get("data")):
            a = _obj(row.get("attributes"))
            spans.append(
                {
                    "start": _text(a.get("start_timestamp"), 40),
                    "duration_ms": _duration_ms(a.get("start_timestamp"), a.get("end_timestamp")),
                    "service": _text(a.get("service")),
                    "resource": _text(a.get("resource_name"), 300),
                    "type": _text(a.get("type"), 40),
                    "env": _text(a.get("env"), 60),
                    "host": _text(a.get("host")),
                    "trace_id": _text(a.get("trace_id"), 64),
                    "span_id": _text(a.get("span_id"), 64),
                    "attributes": _compact(a.get("attributes")),
                    "custom": _compact(a.get("custom")),
                }
            )
        return {"spans": spans, "more": more(data), **partial(data)}

    @tool
    def aggregate_spans(
        query: str,
        group_by: list[str] | None = None,
        aggregation: Aggregation = "count",
        measure: str | None = None,
        minutes: int = 60,
    ) -> dict[str, Any]:
        """Count the spans of the last `minutes` matching Datadog's span search, by up
        to 2 facets (service, resource_name, @http.status_code): the 20 largest
        groups of each. Or, with `aggregation` and a `measure`, that statistic
        instead: pc95 of @duration (nanoseconds) by resource_name finds what is slow."""
        attributes = {
            "filter": window(query, minutes),
            **compute(group_by or [], measure, aggregation),
        }
        body = {"data": {"type": "aggregate_request", "attributes": attributes}}
        data = api("POST", "/api/v2/spans/analytics/aggregate", body=body)
        rows = [_obj(r.get("attributes")) for r in _rows(data.get("data"))]
        found = buckets([(r.get("by"), r.get("compute")) for r in rows])
        return {**found, **partial(data)}

    @tool
    def search_events(query: str = "", minutes: int = 180, limit: int = ROWS) -> dict[str, Any]:
        """Datadog events of the last `minutes`, newest first: deploys, monitor
        alerts, changes. `query` is Datadog's event search: source:kubernetes,
        service:checkout, tags:env:prod. Empty lists them all. At most 100 rows."""
        body = {"filter": window(query, minutes), **page(limit)}
        data = api("POST", "/api/v2/events/search", body=body)
        events = []
        for row in _rows(data.get("data")):
            a = _obj(row.get("attributes"))
            inner = _obj(a.get("attributes"))
            events.append(
                {
                    "timestamp": _text(a.get("timestamp"), 40),
                    "title": _text(inner.get("title"), 300),
                    "message": truncate(_message(a), MESSAGE_LIMIT),
                    "status": _text(inner.get("status"), 40),
                    "service": _text(inner.get("service")),
                    "source": _text(inner.get("source_type_name"), 100),
                    "tags": _strings(a.get("tags")),
                }
            )
        return {"events": events, "more": more(data), **partial(data)}

    return mcp
