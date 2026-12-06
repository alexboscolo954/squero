"""Grafana MCP server: the Contract's Grafana, read-only (slice 22.2). A Builtin
(ADR 0007): the Hub's own code over Grafana's HTTP API, not Grafana's MCP server.

Loki's logs and Tempo's traces, read through Grafana's datasource proxy with the
Contract's one service account token, sent as a Bearer header to the Contract's
Grafana and nowhere else. The server writes every request, and every one is a GET:
the model passes LogQL, TraceQL and a few bounded values, never a path, a method or
a host. A datasource is one Grafana itself lists, of the type the tool reads.

`generate_deeplink` is a Link tool: its whole answer is one URL, built here from the
Contract's own Grafana address, and the only kind of link a Report may show.

The tools keep the names mcp-grafana gave them (Apache 2.0), so the guide and the
Scenarios read as before. No code of it is here.
"""

import base64
import binascii
import json
import re
from collections import Counter
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import quote, urlencode

import httpx
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import SecretStr

from squero.safety import truncate
from squero.servers import Access

READ = ToolAnnotations(read_only_hint=True, open_world_hint=False)
TOOLS = (
    "list_datasources",
    "list_loki_label_names",
    "list_loki_label_values",
    "query_loki_stats",
    "query_loki_patterns",
    "query_loki_logs",
    "search_tempo_traces",
    "get_tempo_trace",
    "list_tempo_attribute_values",
    "generate_deeplink",
)
PROBE = "list_datasources"  # Health reads it: a Contract's `tools` must keep it
LINK = "generate_deeplink"  # the Link tool: its whole answer is a URL the Hub may show
LOKI, TEMPO = "loki", "tempo"  # Grafana's own names for the two datasource types read
WEEK = 7 * 24 * 60  # minutes: how far back any tool reads
ROWS, MAX_ROWS = 50, 100  # log lines
LINE_LIMIT = 1000  # chars of one log line or one pattern
SOURCES = 100  # datasources in one answer
NAMES = 200  # label names, label values or attribute values in one answer
LABELS = 20  # labels of one log line, attributes of one span
VALUE_LIMIT = 200  # chars of one label's or attribute's value
PATTERNS = 20  # log patterns, the most frequent first
TRACES = 20  # traces one search returns
MATCHED = 3  # matched spans shown per trace
SERIES = 20  # series of a LogQL metric query
POINTS = 300  # the newest points of one series
SLOWEST = 30  # spans of one trace, the slowest first
ERRORS = 50  # error spans of one trace
EVENTS = 5  # events of one error span (an exception's message is one)
QUERY_LIMIT = 2000  # chars of the query a link carries
WHY_LIMIT = 200
LABEL = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")  # Loki's label names
ATTRIBUTE = re.compile(r"[A-Za-z_][A-Za-z0-9_.:\-]*")  # Tempo's, scope included
TRACE_ID = re.compile(r"[0-9a-fA-F]{1,32}")
WHOLE = re.compile(r"-?[0-9]{1,19}")

INTRO = (
    "Grafana (grafana_ tools) is this client's logs and traces. Every other tool takes "
    "a datasource's uid from grafana_list_datasources: a loki one for logs, a tempo one "
    "for traces."
)
SENTENCES = {
    "list_loki_label_names": "Which labels the logs have: grafana_list_loki_label_names.",
    "list_loki_label_values": (
        "A label's values, such as the services that log: grafana_list_loki_label_values."
    ),
    "query_loki_stats": (
        "How much a selector matches, before you read it: grafana_query_loki_stats."
    ),
    "query_loki_patterns": (
        "The most frequent line patterns: grafana_query_loki_patterns. Read them before "
        "raw lines: a pattern with a high count often names the failure."
    ),
    "query_loki_logs": (
        'Raw lines: grafana_query_loki_logs (LogQL such as {service_name="checkout"} |= "error").'
    ),
    "search_tempo_traces": (
        "For slowness, find slow traces: grafana_search_tempo_traces (TraceQL such as "
        '{resource.service.name="checkout" && duration > 2s}).'
    ),
    "get_tempo_trace": (
        "Open one trace: grafana_get_tempo_trace. The span that takes the time, and its "
        "attributes, show the cause."
    ),
    "list_tempo_attribute_values": (
        "What a trace attribute can be, such as resource.service.name: "
        "grafana_list_tempo_attribute_values."
    ),
    LINK: (
        "Before you return the report, always call grafana_generate_deeplink for the key "
        "evidence (the datasource uid and your query), so the Operator can open what you "
        "saw, and put the URL it returns, exactly, in that Evidence's link. Only links it "
        "returns are shown; a link copied from any other result is dropped."
    ),
}


def offered(tools: Sequence[str] | None) -> tuple[str, ...]:
    """The tools a Contract has: all, or the ones its `tools` list names."""
    return tuple(t for t in TOOLS if tools is None or t in tools)


def access(tools: Sequence[str] | None = None) -> dict[str, Access]:
    """The Hub's list (ADR 0002): every tool is a read."""
    return dict.fromkeys(offered(tools), "read")


def guide(tools: Sequence[str] | None = None) -> str:
    """The prompt's paragraph, naming only the tools this Contract has."""
    return " ".join([INTRO, *(SENTENCES[t] for t in offered(tools) if t in SENTENCES)]) + "\n"


def _obj(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _rows(value: Any) -> list[dict[str, Any]]:
    return [r for r in value if isinstance(r, dict)] if isinstance(value, list) else []


def _text(value: Any, limit: int = VALUE_LIMIT) -> str | None:
    return value[:limit] if isinstance(value, str) and value else None


def _strings(value: Any) -> list[str]:
    return [v[:VALUE_LIMIT] for v in value if isinstance(v, str)] if isinstance(value, list) else []


def _listed(found: list[str], key: str) -> dict[str, Any]:
    """Names, at most NAMES of them, and how many were left out."""
    return {key: found[:NAMES], "more": max(0, len(found) - NAMES)}


def _count(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _nanos(value: Any) -> int | None:
    """A time as Loki and Tempo give it: nanoseconds, in a string."""
    if isinstance(value, str) and value.isascii() and value.isdigit():
        return int(value)
    return _count(value)


def _iso(nanos: int | None) -> str | None:
    if nanos is None:
        return None
    try:
        whole = datetime.fromtimestamp(nanos // 1_000_000_000, UTC)
    except (ValueError, OverflowError, OSError):  # not a time: a third party's number
        return None
    return f"{whole:%FT%T}.{nanos // 1_000_000 % 1000:03d}Z"


def _ms(nanos: int) -> float:
    return round(nanos / 1_000_000, 3)


def _labels(value: Any) -> dict[str, str]:
    """A log stream's labels: at most LABELS, each value cut."""
    found = {str(k)[:100]: str(v)[:VALUE_LIMIT] for k, v in _obj(value).items()}
    return dict(list(found.items())[:LABELS])


def _value(value: Any) -> Any:
    """One OpenTelemetry attribute value: text cut, a whole number as a number (the
    JSON carries it as a string), anything nested as one line of JSON, cut."""
    v = _obj(value)
    for key in ("stringValue", "intValue", "doubleValue", "boolValue"):
        found = v.get(key)
        if isinstance(found, str):
            whole = key == "intValue" and WHOLE.fullmatch(found)
            return int(found) if whole else found[:VALUE_LIMIT]
        if isinstance(found, bool | int | float):
            return found
    return json.dumps(v, default=str)[:VALUE_LIMIT] if v else None


def _attributes(value: Any) -> dict[str, Any]:
    """OpenTelemetry attributes ([{key, value}]) as a mapping: at most LABELS."""
    found = {a["key"][:100]: _value(a.get("value")) for a in _rows(value) if _text(a.get("key"))}
    return dict(list(found.items())[:LABELS])


def _attribute(value: Any, key: str) -> Any:
    """One attribute by its key, however many there are."""
    return next((_value(a.get("value")) for a in _rows(value) if a.get("key") == key), None)


def _span_id(value: Any) -> str | None:
    """A span's id as hex. Tempo's trace JSON gives it in base64, its search in hex:
    16 hex digits are no 8 bytes of base64, so they stay as they are."""
    if not isinstance(value, str) or not value:
        return None
    try:
        raw = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError):
        return value[:64]
    return raw.hex() if len(raw) == 8 else value[:64]


def _segment(value: str) -> str:
    """A name as one path segment, whatever is in it: it never adds a segment, and
    never climbs one."""
    if value in ("", ".", ".."):
        raise ToolError(f"{value!r} can't be read: it is not a name")
    return quote(value, safe="")


def _why(resp: httpx.Response, token: str) -> str:
    """Why a read was refused, on one line: Grafana's own `message`, or what the
    datasource behind it said (Loki and Tempo answer in plain text). A proxy's page
    is not quoted, and the token never shows, even if echoed."""
    try:
        data = resp.json()
    except ValueError:
        data = None
    if isinstance(data, dict):
        said = data.get("message") or data.get("error")
        said = said if isinstance(said, str) else ""
    elif "html" in resp.headers.get("content-type", ""):
        said = ""
    else:
        said = resp.text
    line = " ".join(said.split())
    return (line.replace(token, "[token]") if token else line)[:WHY_LIMIT]


def _spans(data: dict[str, Any]) -> list[dict[str, Any]]:
    """Every span of a trace as Tempo gives it (OpenTelemetry's JSON, under `batches`
    or `resourceSpans`, alone or inside `trace`), with its service and its times."""
    trace = _obj(data.get("trace")) or data
    found = []
    for batch in _rows(trace.get("batches") or trace.get("resourceSpans")):
        service = _attribute(_obj(batch.get("resource")).get("attributes"), "service.name")
        for scope in _rows(batch.get("scopeSpans")):
            for s in _rows(scope.get("spans")):
                start, end = _nanos(s.get("startTimeUnixNano")), _nanos(s.get("endTimeUnixNano"))
                if start is None or end is None:  # nowhere to place it
                    continue
                status = _obj(s.get("status"))
                found.append(
                    {
                        "id": _span_id(s.get("spanId")),
                        "parent": _span_id(s.get("parentSpanId")),
                        "service": service if isinstance(service, str) else None,
                        "name": _text(s.get("name"), 300),
                        "start": start,
                        "took": max(0, end - start),
                        "end": end,
                        "failed": status.get("code") in ("STATUS_CODE_ERROR", 2),
                        "message": _text(status.get("message"), 300),
                        "attributes": _attributes(s.get("attributes")),
                        "events": [
                            {
                                "name": _text(e.get("name")),
                                "attributes": _attributes(e.get("attributes")),
                            }
                            for e in _rows(s.get("events"))[:EVENTS]
                        ],
                    }
                )
    return found


def summary(trace_id: str, data: dict[str, Any]) -> dict[str, Any]:
    """A trace as the model reads it: its root, its total time, each service's span
    count, the slowest spans and every error span (to a bound), never every span."""
    spans = _spans(data)
    if not spans:
        raise ToolError(f"trace {trace_id} has no spans in Tempo's answer")
    began = min(s["start"] for s in spans)
    names = {s["id"]: s["name"] for s in spans if s["id"]}

    def row(s: dict[str, Any]) -> dict[str, Any]:
        out = {
            "span_id": s["id"],
            "service": s["service"],
            "name": s["name"],
            "parent": names.get(s["parent"]),
            "start_ms": _ms(s["start"] - began),
            "duration_ms": _ms(s["took"]),
            "attributes": s["attributes"],
        }
        if s["failed"]:
            out |= {"error": s["message"] or "error", "events": s["events"]}
        return out

    roots = sorted((s for s in spans if not s["parent"]), key=lambda s: s["start"])
    failed = sorted((s for s in spans if s["failed"]), key=lambda s: s["start"])
    slowest = sorted(spans, key=lambda s: s["took"], reverse=True)
    services = Counter(s["service"] or "unknown" for s in spans)
    root = {"service": roots[0]["service"], "name": roots[0]["name"]} if roots else None
    return {
        "trace_id": trace_id,
        "root": root,
        "start": _iso(began),
        "duration_ms": _ms(max(s["end"] for s in spans) - began),
        "spans": len(spans),
        "services": dict(services.most_common(LABELS)),
        "slowest": [row(s) for s in slowest[:SLOWEST]],
        "errors": [row(s) for s in failed[:ERRORS]],
        "more_errors": max(0, len(failed) - ERRORS),
    }


def build_server(
    url: str,
    token: SecretStr,
    org_id: int | None = None,
    tools: Sequence[str] | None = None,
    http: httpx.Client | None = None,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> FastMCP:
    http = http or httpx.Client(timeout=30)
    base = url.rstrip("/")
    mcp = FastMCP("grafana", instructions="Read the Contract's Grafana: logs and traces.")

    def api(path: str, params: dict[str, str] | None = None, missing: str | None = None) -> Any:
        secret = token.get_secret_value()
        headers = {"Authorization": f"Bearer {secret}", "Accept": "application/json"}
        if org_id is not None:
            headers["X-Grafana-Org-Id"] = str(org_id)
        try:
            resp = http.get(
                base + path,
                params=params,
                headers=headers,
                follow_redirects=False,  # the token goes to this Grafana and nowhere else
            )
        except httpx.TimeoutException:
            raise ToolError(
                "Grafana took too long to answer: narrow the query, or ask for fewer minutes"
            ) from None
        except httpx.HTTPError as e:
            raise ToolError(f"Grafana unreachable: {type(e).__name__}") from None
        if resp.status_code == 404 and missing:
            raise ToolError(missing)
        if resp.status_code != 200:
            said = _why(resp, secret) or resp.reason_phrase
            raise ToolError(f"Grafana error {resp.status_code}: {said}")
        try:
            return resp.json()
        except ValueError:  # a proxy's page, or a login page
            raise ToolError("Grafana error: its answer was not the API's") from None

    def source(uid: str, *types: str) -> dict[str, Any]:
        """The datasource with this uid, from Grafana's own list, if it is of a type
        the tool reads. Asked on every call: a uid is never trusted from the model."""
        found = next((d for d in _rows(api("/api/datasources")) if d.get("uid") == uid), None)
        if found is None:
            raise ToolError(
                f"no datasource {uid[:60]!r} in this Grafana: take a uid from "
                "grafana_list_datasources"
            )
        if found.get("type") not in types:
            raise ToolError(
                f"datasource {uid[:60]!r} is {str(found.get('type'))[:60]}, and this tool "
                f"reads {' or '.join(types)}: take a uid from grafana_list_datasources"
            )
        return found

    def proxied(
        uid: str,
        kind: str,
        path: str,
        params: dict[str, str],
        missing: str | None = None,
    ) -> dict[str, Any]:
        """One GET to a datasource, through Grafana's proxy for it."""
        source(uid, kind)
        data = api(f"/api/datasources/proxy/uid/{_segment(uid)}{path}", params, missing)
        if not isinstance(data, dict):
            raise ToolError("Grafana error: its answer was not the API's")
        return data

    def since(minutes: int) -> tuple[datetime, datetime]:
        end = now()
        return end - timedelta(minutes=max(1, min(minutes, WEEK))), end

    def seconds(minutes: int) -> dict[str, str]:
        """Tempo's time range."""
        start, end = since(minutes)
        return {"start": str(int(start.timestamp())), "end": str(int(end.timestamp()))}

    def nanos(minutes: int) -> dict[str, str]:
        """Loki's time range: the same whole seconds, written in nanoseconds."""
        return {k: f"{v}000000000" for k, v in seconds(minutes).items()}

    def tool(fn: Callable[..., Any]) -> Callable[..., Any]:
        if fn.__name__ in offered(tools):
            mcp.tool(annotations=READ)(fn)
        return fn

    @tool
    def list_datasources(datasource_type: str = "", name: str = "") -> dict[str, Any]:
        """The datasources of this Contract's Grafana: each one's uid, name and type.
        The other tools take a uid from here: a `loki` one for logs, a `tempo` one for
        traces. `datasource_type` keeps one type; `name` keeps the names containing it.
        At most 100."""
        only, part = datasource_type.strip().lower(), name.strip().lower()
        kept = [
            {
                "uid": _text(d.get("uid")),
                "name": _text(d.get("name")),
                "type": _text(d.get("type")),
                "default": d.get("isDefault") is True,
            }
            for d in _rows(api("/api/datasources"))
            if (not only or d.get("type") == only) and part in str(d.get("name") or "").lower()
        ]
        return {"datasources": kept[:SOURCES], "more": max(0, len(kept) - SOURCES)}

    @tool
    def list_loki_label_names(datasource_uid: str, minutes: int = 60) -> dict[str, Any]:
        """The label names of the logs a Loki datasource took in the last `minutes`,
        such as service_name, namespace or pod. At most 200."""
        data = proxied(datasource_uid, LOKI, "/loki/api/v1/labels", nanos(minutes))
        return _listed(_strings(data.get("data")), "labels")

    @tool
    def list_loki_label_values(
        datasource_uid: str, label: str, minutes: int = 60
    ) -> dict[str, Any]:
        """The values one label had in a Loki datasource in the last `minutes`: for
        service_name, the services that logged. At most 200."""
        if not LABEL.fullmatch(label):
            raise ToolError(f"{label[:60]!r} is not a label name: letters, digits and _")
        path = f"/loki/api/v1/label/{_segment(label)}/values"
        data = proxied(datasource_uid, LOKI, path, nanos(minutes))
        return _listed(_strings(data.get("data")), "values")

    @tool
    def query_loki_stats(datasource_uid: str, logql: str, minutes: int = 60) -> dict[str, Any]:
        """How much a Loki stream selector matches in the last `minutes`: streams,
        chunks, entries and bytes, from Loki's index. `logql` is a selector only, such
        as {service_name="checkout"}: no filters. An estimate, and it leaves out the
        last few minutes, which Loki has not written to its store yet."""
        params = {"query": logql, **nanos(minutes)}
        data = proxied(datasource_uid, LOKI, "/loki/api/v1/index/stats", params)
        return {k: _count(data.get(k)) for k in ("streams", "chunks", "entries", "bytes")}

    @tool
    def query_loki_patterns(datasource_uid: str, logql: str, minutes: int = 60) -> dict[str, Any]:
        """The line patterns Loki detected in the last `minutes` for a stream selector
        such as {service_name="checkout"} (no filters), with how many lines each has:
        the 20 most frequent. <_> stands for the part that changes. Read this before
        raw lines."""
        params = {"query": logql, **nanos(minutes)}
        off = (
            "this Loki has no log patterns: its pattern ingester is off. Read lines with "
            "grafana_query_loki_logs instead."
        )
        data = proxied(datasource_uid, LOKI, "/loki/api/v1/patterns", params, missing=off)
        found = []
        for p in _rows(data.get("data")):
            samples = p.get("samples")
            counts = [
                s[1]
                for s in (samples if isinstance(samples, list) else [])
                if isinstance(s, list) and len(s) == 2 and _count(s[1]) is not None
            ]
            if isinstance(p.get("pattern"), str):
                row = {"pattern": truncate(p["pattern"], LINE_LIMIT), "count": sum(counts)}
                found.append(row | ({"level": p["level"][:40]} if _text(p.get("level")) else {}))
        found.sort(key=lambda p: p["count"], reverse=True)
        return {"patterns": found[:PATTERNS], "more": max(0, len(found) - PATTERNS)}

    @tool
    def query_loki_logs(
        datasource_uid: str, logql: str, minutes: int = 60, limit: int = ROWS
    ) -> dict[str, Any]:
        """Log lines of the last `minutes` matching a LogQL query, newest first, each
        with its stream's labels: {service_name="checkout"} |= "error". At most 100
        lines. A metric query, such as
        sum by (level) (count_over_time({service_name="checkout"}[5m])), gives its
        series instead: at most 20, each one's points oldest first."""
        params = {
            "query": logql,
            "limit": str(max(1, min(limit, MAX_ROWS))),
            "direction": "backward",
            **nanos(minutes),
        }
        data = _obj(proxied(datasource_uid, LOKI, "/loki/api/v1/query_range", params).get("data"))
        result = _rows(data.get("result"))
        if data.get("resultType") == "matrix":
            series = []
            for s in result[:SERIES]:
                values = s.get("values")
                points = [
                    [when, v[1]]
                    for v in (values if isinstance(values, list) else [])
                    if isinstance(v, list)
                    and len(v) == 2
                    and isinstance(v[0], int | float)
                    and not isinstance(v[0], bool)
                    and isinstance(v[1], str)
                    and (when := _iso(int(v[0] * 1_000_000_000)))
                ]
                series.append({"labels": _labels(s.get("metric")), "points": points[-POINTS:]})
            return {"series": series, "more": max(0, len(result) - SERIES)}
        if data.get("resultType") != "streams":
            raise ToolError("Grafana error: Loki's answer was neither log lines nor series")
        lines = []
        for stream in result:
            labels, values = _labels(stream.get("stream")), stream.get("values")
            for v in values if isinstance(values, list) else []:
                if (
                    isinstance(v, list)
                    and len(v) >= 2
                    and isinstance(v[1], str)
                    and (at := _nanos(v[0])) is not None
                ):
                    lines.append((at, v[1], labels))
        lines.sort(key=lambda line: line[0], reverse=True)
        return {
            "logs": [
                {"timestamp": _iso(at), "line": truncate(line, LINE_LIMIT), "labels": labels}
                for at, line, labels in lines[: max(1, min(limit, MAX_ROWS))]
            ]
        }

    @tool
    def search_tempo_traces(datasource_uid: str, query: str, minutes: int = 60) -> dict[str, Any]:
        """Traces of the last `minutes` matching a TraceQL query in a Tempo
        datasource: {resource.service.name="checkout" && duration > 2s}, or
        {status = error}. Each trace's id, root, total time, span count per service,
        and up to 3 of the spans that matched. At most 20 traces: open one with
        grafana_get_tempo_trace."""
        params = {"q": query, "limit": str(TRACES), "spss": str(MATCHED), **seconds(minutes)}
        data = proxied(datasource_uid, TEMPO, "/api/search", params)
        traces = []
        for t in _rows(data.get("traces"))[:TRACES]:
            sets = _rows(t.get("spanSets")) or _rows([t.get("spanSet")])
            matched = [s for found in sets for s in _rows(found.get("spans"))]
            stats = _obj(t.get("serviceStats"))
            traces.append(
                {
                    "trace_id": _text(t.get("traceID"), 64),
                    "root_service": _text(t.get("rootServiceName")),
                    "root_name": _text(t.get("rootTraceName"), 300),
                    "start": _iso(_nanos(t.get("startTimeUnixNano"))),
                    "duration_ms": _count(t.get("durationMs")),
                    "services": {
                        str(k)[:100]: _count(_obj(v).get("spanCount"))
                        for k, v in list(stats.items())[:LABELS]
                    },
                    "matched": [
                        {
                            "span_id": _span_id(s.get("spanID")),
                            "duration_ms": _ms(took)
                            if (took := _nanos(s.get("durationNanos"))) is not None
                            else None,
                            "attributes": _attributes(s.get("attributes")),
                        }
                        for s in matched[:MATCHED]
                    ],
                }
            )
        return {"traces": traces}

    @tool
    def get_tempo_trace(datasource_uid: str, trace_id: str) -> dict[str, Any]:
        """One trace of a Tempo datasource by its id, summarized: its root, its total
        time, the span count per service, its 30 slowest spans (each with its parent's
        name, when it started after the trace began, and its attributes) and its error
        spans with what they say. A long span whose parent is as long is where the
        time went."""
        if not TRACE_ID.fullmatch(trace_id):
            raise ToolError(f"{trace_id[:60]!r} is not a trace id: up to 32 hex digits")
        gone = f"no trace {trace_id} in this Tempo: take an id from grafana_search_tempo_traces"
        path = f"/api/traces/{_segment(trace_id)}"
        return summary(trace_id, proxied(datasource_uid, TEMPO, path, {}, missing=gone))

    @tool
    def list_tempo_attribute_values(
        datasource_uid: str, name: str, minutes: int = 60
    ) -> dict[str, Any]:
        """The values one trace attribute had in a Tempo datasource in the last
        `minutes`. `name` carries its scope: resource.service.name, span.http.route,
        span.db.system. At most 200."""
        if not ATTRIBUTE.fullmatch(name):
            raise ToolError(
                f"{name[:60]!r} is not an attribute name: write it with its scope, such "
                "as resource.service.name"
            )
        path = f"/api/v2/search/tag/{_segment(name)}/values"
        data = proxied(datasource_uid, TEMPO, path, seconds(minutes))
        values = data.get("tagValues")
        found = [
            v.get("value") if isinstance(v, dict) else v
            for v in (values if isinstance(values, list) else [])
        ]
        return _listed(_strings(found), "values")

    @tool
    def generate_deeplink(datasource_uid: str, query: str, minutes: int = 60) -> str:
        """A link that opens a query in this Contract's Grafana (Explore) over the
        last `minutes`, for an Evidence's link: the uid of a loki or tempo datasource,
        and the LogQL or TraceQL you ran. For a Tempo datasource, a trace's id as the
        query opens that trace. The answer is the URL alone."""
        if not query.strip() or len(query) > QUERY_LIMIT:
            raise ToolError(f"a link needs a query of at most {QUERY_LIMIT} characters")
        kind = source(datasource_uid, LOKI, TEMPO)["type"]
        asked = {"expr": query} if kind == LOKI else {"queryType": "traceql", "query": query}
        start, end = since(minutes)
        pane = {
            "datasource": datasource_uid,
            "queries": [
                {"refId": "A", "datasource": {"type": kind, "uid": datasource_uid}, **asked}
            ],
            "range": {
                "from": str(int(start.timestamp()) * 1000),
                "to": str(int(end.timestamp()) * 1000),
            },
        }
        params = {"schemaVersion": "1", "panes": json.dumps({"a": pane}, separators=(",", ":"))}
        if org_id is not None:
            params["orgId"] = str(org_id)
        return f"{base}/explore?{urlencode(params)}"

    return mcp
