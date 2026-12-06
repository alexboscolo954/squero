"""Google Cloud MCP server: the Contract's project, read-only (slice 22.3).
A Builtin (ADR 0007): the Hub's own code over Google's Logging, Monitoring and Trace
APIs, not Google's MCP servers.

The Hub mints a token from the Contract's service account key, for read scopes only,
at Google's token endpoint and nowhere else. The server writes every request: the
project is the Contract's, and the model passes a filter or a query and a few bounded
values, never a project, a path, a method or a host. Two reads are POSTs
(`entries:list`, `query_range`); the scopes are what keeps a token from writing.

The tool names are those of Google's own MCP servers, which this replaces. No code of
theirs is here.
"""

import base64
import json
import math
import re
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from urllib.parse import quote, unquote

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import SecretStr

from squero.safety import truncate
from squero.servers import Access

READ = ToolAnnotations(read_only_hint=True, open_world_hint=False)
TOOLS = (
    "list_log_names",
    "list_log_entries",
    "list_metric_descriptors",
    "list_timeseries",
    "query_range",
    "list_traces",
    "get_trace",
)
PROBE = "list_log_names"  # Health reads it: a Contract's `tools` must keep it
LOGGING = "https://logging.googleapis.com"
MONITORING = "https://monitoring.googleapis.com"
TRACE = "https://cloudtrace.googleapis.com"
# Google's token endpoint, never the key file's own `token_uri`: a key edited in the
# contracts repo must not send a signed assertion elsewhere.
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"  # noqa: S105
# Read-only scopes: a token can't write even where a role could (cloudtrace.user
# creates trace scopes), and two of the reads are POSTs.
GOOGLE_SCOPES = " ".join(
    f"https://www.googleapis.com/auth/{s}"
    for s in ("logging.read", "monitoring.read", "trace.readonly")
)
WEEK = 7 * 24 * 60  # minutes: how far back any tool reads
ROWS, MAX_ROWS = 50, 100  # log entries
PAYLOAD_LIMIT = 1000  # chars of one entry's text, or of its payload as JSON
NAMES = 200  # log names in one answer
METRICS = 100  # metric descriptors in one answer
SERIES = 20  # time series in one answer
POINTS = 60  # points of one series: the window sets the step
TRACES = 20
SLOWEST = 30  # spans of one trace
ERRORS = 50
LABELS = 20  # labels of one row
FIELDS = 2  # labels one aggregation groups by
VALUE_LIMIT = 200
FILTER_LIMIT = 2000
WHY_LIMIT = 200
TRACE_ID = re.compile(r"[0-9a-fA-F]{32}")
NO_STORE = "_Trace bucket not found"  # Cloud Trace's 404 where a project stores no spans
UNSTORED = (
    "this project stores no traces: Cloud Trace has no _Trace bucket for it. "
    "Don't look for a trace here; read its logs and metrics"
)
STATUS_LABELS = ("/http/status_code", "http.status_code", "http.response.status_code")
Align = Literal["mean", "max", "min", "sum", "rate", "delta", "p50", "p95", "p99"]
Reduce = Literal["sum", "mean", "max", "min", "p50", "p95", "p99"]
ALIGNERS = {
    "mean": "ALIGN_MEAN",
    "max": "ALIGN_MAX",
    "min": "ALIGN_MIN",
    "sum": "ALIGN_SUM",
    "rate": "ALIGN_RATE",
    "delta": "ALIGN_DELTA",
    "p50": "ALIGN_PERCENTILE_50",
    "p95": "ALIGN_PERCENTILE_95",
    "p99": "ALIGN_PERCENTILE_99",
}
REDUCERS = {
    "sum": "REDUCE_SUM",
    "mean": "REDUCE_MEAN",
    "max": "REDUCE_MAX",
    "min": "REDUCE_MIN",
    "p50": "REDUCE_PERCENTILE_50",
    "p95": "REDUCE_PERCENTILE_95",
    "p99": "REDUCE_PERCENTILE_99",
}

INTRO = (
    "Google Cloud (gcp_ tools) is this client's project: its logs, metrics and traces. "
    "Every call reads that one project, so never name a project."
)
SENTENCES = {
    "list_log_entries": (
        "Logs: gcp_list_log_entries with a filter in Logging's query language, such as "
        'severity>=ERROR AND resource.type="cloud_run_revision"; the time bound is set '
        "from `minutes`. gcp_list_log_names gives the ids for log_id(...)."
    ),
    "query_range": (
        "Metrics: gcp_query_range with PromQL, where a metric name's dots and slash "
        "become underscores and a colon, and a Cloud Run one needs its resource: "
        'run_googleapis_com:request_count{monitored_resource="cloud_run_revision"}.'
    ),
    "list_timeseries": (
        "Or gcp_list_timeseries with a filter such as "
        'metric.type="run.googleapis.com/request_count"; gcp_list_metric_descriptors '
        "finds a metric's type."
    ),
    "list_traces": (
        "Traces: gcp_list_traces gives the slowest of a time window, then gcp_get_trace reads one."
    ),
}
CHANGE = (
    "What changed (a Change): the audit log, gcp_list_log_entries with "
    'log_id("cloudaudit.googleapis.com/activity") over a window before the onset, '
    "lists deploys and config changes with who and when. A change shortly before the "
    "onset is a strong lead."
)


def offered(tools: Sequence[str] | None) -> tuple[str, ...]:
    """The tools a Contract has: all, or the ones its `tools` list names."""
    return tuple(t for t in TOOLS if tools is None or t in tools)


def access(tools: Sequence[str] | None = None) -> dict[str, Access]:
    """The Hub's list (ADR 0002): every tool is a read."""
    return dict.fromkeys(offered(tools), "read")


def guide(tools: Sequence[str] | None = None) -> str:
    """The prompt's paragraph, naming only the tools this Contract has."""
    has = offered(tools)
    said = [INTRO, *(SENTENCES[t] for t in has if t in SENTENCES)]
    if "list_log_entries" in has:
        said.append(CHANGE)
    return " ".join(said) + "\n"


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


class GoogleKey:
    """A service account key as the Hub uses it: it signs the assertion a token is
    asked with (OAuth 2 JWT bearer, RFC 7523), for the scopes given. The key never
    leaves the Hub. The Bill and Google Managed Prometheus sign with it too, each for
    its own scope."""

    def __init__(self, key: str, scopes: str = GOOGLE_SCOPES) -> None:
        self.scopes = scopes
        info = json.loads(key)
        self.email, self.key_id = info["client_email"], info["private_key_id"]
        private = serialization.load_pem_private_key(info["private_key"].encode(), None)
        if not isinstance(private, rsa.RSAPrivateKey):
            raise ValueError("a Google service account key is RSA")
        self.private = private

    def assertion(self, now: int) -> str:
        header = {"alg": "RS256", "typ": "JWT", "kid": self.key_id}
        claims = {
            "iss": self.email,
            "scope": self.scopes,
            "aud": GOOGLE_TOKEN_URL,
            "iat": now,
            "exp": now + 600,
        }
        signed = ".".join(_b64(json.dumps(p).encode()) for p in (header, claims))
        signature = self.private.sign(signed.encode(), padding.PKCS1v15(), hashes.SHA256())
        return f"{signed}.{_b64(signature)}"


def _obj(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _rows(value: Any) -> list[dict[str, Any]]:
    return [r for r in value if isinstance(r, dict)] if isinstance(value, list) else []


def _text(value: Any, limit: int = VALUE_LIMIT) -> str | None:
    return value[:limit] if isinstance(value, str) and value else None


def _labels(value: Any) -> dict[str, str]:
    found = {str(k)[:100]: str(v)[:VALUE_LIMIT] for k, v in _obj(value).items()}
    return dict(list(found.items())[:LABELS])


def _compact(value: Any) -> str:
    """A payload as one line of JSON, cut."""
    return truncate(json.dumps(value, separators=(",", ":"), default=str), PAYLOAD_LIMIT)


def _number(value: Any) -> int | float | None:
    """A number as Google gives it: plain, or an int64 in a string."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return value if math.isfinite(value) else None
    if isinstance(value, str) and value.isascii() and value.lstrip("-").isdigit():
        return int(value)
    return None


def _at(value: Any) -> int | None:
    """An RFC 3339 time as microseconds since the epoch; None when it is no time."""
    if not isinstance(value, str):
        return None
    try:
        when = datetime.fromisoformat(value)
    except ValueError:
        return None
    if when.tzinfo is None:
        return None
    return (when - datetime(1970, 1, 1, tzinfo=UTC)) // timedelta(microseconds=1)


def _ms(micros: int) -> float:
    return round(micros / 1000, 3)


def _stamp(when: datetime) -> str:
    return when.strftime("%Y-%m-%dT%H:%M:%SZ")


def _why(data: Any, token: str) -> str:
    """Why Google refused, on one line: its error's status and message. The token
    never shows, even if echoed."""
    error = _obj(data).get("error")
    if isinstance(error, dict):
        parts = [error.get("status"), error.get("message")]
    else:  # the token endpoint's form
        parts = [error, _obj(data).get("error_description")]
    line = " ".join(" ".join(p for p in parts if isinstance(p, str)).split())
    return (line.replace(token, "[token]") if token else line)[:WHY_LIMIT]


def _log(name: Any, prefix: str) -> str | None:
    """A log's id as log_id(...) takes it: without the project, decoded."""
    if not isinstance(name, str) or not name:
        return None
    return unquote(name.removeprefix(prefix))[:VALUE_LIMIT]


def _status(value: Any) -> str:
    """An audit entry's result: ok, or the error's code and message."""
    status = _obj(value)
    code, said = status.get("code"), _text(status.get("message"))
    if not code and not said:
        return "ok"
    return " ".join(str(p) for p in (code, said) if p)[:VALUE_LIMIT]


def entry(e: dict[str, Any], prefix: str) -> dict[str, Any]:
    """A log entry as the model reads it: when, how severe, which log and resource,
    and its payload cut. An audit entry becomes who did what to which resource, the
    result and the start of what was sent (or, without it, of what came back)."""
    resource = _obj(e.get("resource"))
    out: dict[str, Any] = {
        "timestamp": _text(e.get("timestamp"), 40),
        "severity": _text(e.get("severity"), 20),
        "log": _log(e.get("logName"), prefix),
        "resource": {
            "type": _text(resource.get("type")),
            "labels": _labels(resource.get("labels")),
        },
    }
    if trace := _text(e.get("trace")):
        out["trace"] = trace.rsplit("/", 1)[-1]
    if isinstance(e.get("textPayload"), str):
        out["text"] = truncate(e["textPayload"], PAYLOAD_LIMIT)
    if _obj(e.get("jsonPayload")):
        out["json"] = _compact(e["jsonPayload"])
    if http := _obj(e.get("httpRequest")):
        out["http"] = {
            "method": _text(http.get("requestMethod"), 20),
            "url": _text(http.get("requestUrl"), 300),
            "status": _number(http.get("status")),
            "latency": _text(http.get("latency"), 40),
        }
    proto = _obj(e.get("protoPayload"))
    if str(proto.get("@type", "")).endswith("AuditLog"):
        audit = {
            "who": _text(_obj(proto.get("authenticationInfo")).get("principalEmail")),
            "method": _text(proto.get("methodName")),
            "service": _text(proto.get("serviceName")),
            "resource": _text(proto.get("resourceName"), 300),
            "status": _status(proto.get("status")),
        }
        for part in ("request", "response"):
            if _obj(proto.get(part)):
                audit[part] = _compact(proto[part])
                break
        out["audit"] = audit
    elif proto:
        out["proto"] = _compact(proto)
    return out


def _point(value: Any) -> Any:
    """A point's value: a number, a flag, a word, or a distribution's count and mean."""
    v = _obj(value)
    if isinstance(v.get("boolValue"), bool):
        return v["boolValue"]
    for key in ("doubleValue", "int64Value"):
        if (n := _number(v.get(key))) is not None:
            return n
    if dist := _obj(v.get("distributionValue")):
        return {"count": _number(dist.get("count")), "mean": _number(dist.get("mean"))}
    return _text(v.get("stringValue"))


def _failed(labels: dict[str, str]) -> str | None:
    """Why a span counts as failed, from its labels: Cloud Trace's own error labels,
    or an HTTP status of 500 and over. None when it didn't fail."""
    for key in ("/error/message", "/error/name"):
        if key in labels:
            return labels[key] or "error"
    for key in STATUS_LABELS:
        code = labels.get(key, "")
        if code.isascii() and code.isdigit() and int(code) >= 500:
            return f"HTTP {int(code)}"
    return None


def _spans(data: dict[str, Any]) -> list[dict[str, Any]]:
    """A trace's spans with what the summary needs. A span without both times is
    left out: it has no place in the trace's time."""
    found = []
    for s in _rows(data.get("spans")):
        start, end = _at(s.get("startTime")), _at(s.get("endTime"))
        if start is None or end is None:
            continue
        labels = _labels(s.get("labels"))
        found.append(
            {
                "id": _text(s.get("spanId"), 40),
                "parent": _text(s.get("parentSpanId"), 40),
                "name": _text(s.get("name")),
                "kind": _text(s.get("kind"), 40),
                "start": start,
                "end": end,
                "took": max(0, end - start),
                "labels": labels,
                "failed": _failed(labels),
            }
        )
    return found


def summary(trace_id: str, data: dict[str, Any]) -> dict[str, Any]:
    """A trace as the model reads it: its root, its total time, the slowest spans
    and every failed span (to a bound), never every span."""
    spans = _spans(data)
    if not spans:
        raise ToolError(f"trace {trace_id} has no spans in Google Cloud's answer")
    began = min(s["start"] for s in spans)
    names = {s["id"]: s["name"] for s in spans if s["id"]}

    def row(s: dict[str, Any]) -> dict[str, Any]:
        out = {
            "span_id": s["id"],
            "name": s["name"],
            "parent": names.get(s["parent"]),
            "kind": s["kind"],
            "start_ms": _ms(s["start"] - began),
            "duration_ms": _ms(s["took"]),
            "labels": s["labels"],
        }
        return out | ({"error": s["failed"]} if s["failed"] else {})

    roots = sorted((s for s in spans if not s["parent"]), key=lambda s: s["start"])
    failed = sorted((s for s in spans if s["failed"]), key=lambda s: s["start"])
    slowest = sorted(spans, key=lambda s: s["took"], reverse=True)
    return {
        "trace_id": trace_id,
        "root": roots[0]["name"] if roots else None,
        "start": _stamp(datetime.fromtimestamp(began // 1_000_000, UTC)),
        "duration_ms": _ms(max(s["end"] for s in spans) - began),
        "spans": len(spans),
        "slowest": [row(s) for s in slowest[:SLOWEST]],
        "errors": [row(s) for s in failed[:ERRORS]],
        "more_errors": max(0, len(failed) - ERRORS),
    }


def build_server(
    project: str,
    key: SecretStr,
    tools: Sequence[str] | None = None,
    http: httpx.Client | None = None,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> FastMCP:
    mcp: FastMCP = FastMCP("gcp")
    http = http or httpx.Client(timeout=30)
    parent = f"projects/{project}"
    # this Contract's token, until it nears its end
    held: dict[str, Any] = {"token": "", "expires": 0.0}

    def token() -> str:
        """Minted when first asked, never at load: one Contract's bad key stops no
        other's. No key, assertion or token in any error."""
        at = now().timestamp()
        if held["token"] and at < held["expires"] - 60:
            return str(held["token"])
        try:
            signed = GoogleKey(key.get_secret_value()).assertion(int(at))
        except (ValueError, KeyError, TypeError, AttributeError):  # never its words: they quote it
            raise ToolError("the gcp integration's key isn't a service account key") from None
        grant = {"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": signed}
        try:
            resp = http.post(GOOGLE_TOKEN_URL, data=grant, follow_redirects=False)
        except httpx.HTTPError as e:
            raise ToolError(f"Google unreachable: {type(e).__name__}") from None
        try:
            data = _obj(resp.json())
        except ValueError:
            data = {}
        got, lasts = data.get("access_token"), _number(data.get("expires_in"))
        if resp.status_code != 200 or not isinstance(got, str) or not got:
            said = _why(data, "") or resp.reason_phrase
            raise ToolError(f"Google refused the key ({resp.status_code}): {said}")
        held["token"], held["expires"] = got, at + (lasts if lasts and lasts > 0 else 300)
        return got

    def api(
        method: str,
        url: str,
        params: dict[str, Any] | None = None,
        body: dict[str, Any] | None = None,
        missing: str | None = None,
    ) -> dict[str, Any]:
        """One read of this project. Redirects are not followed: the token goes to
        Google's three APIs and nowhere else."""
        secret = token()
        headers = {"Authorization": f"Bearer {secret}", "Accept": "application/json"}
        try:
            resp = http.request(
                method, url, params=params, json=body, headers=headers, follow_redirects=False
            )
        except httpx.TimeoutException:
            raise ToolError(
                "Google Cloud took too long to answer: narrow the filter, or ask for fewer minutes"
            ) from None
        except httpx.HTTPError as e:
            raise ToolError(f"Google Cloud unreachable: {type(e).__name__}") from None
        if resp.status_code == 401:  # a token Google no longer takes is not kept
            held["token"] = ""
        try:
            data = resp.json()
        except ValueError:
            data = None
        if resp.status_code == 404 and missing:
            raise ToolError(UNSTORED if NO_STORE in _why(data, secret) else missing)
        if resp.status_code != 200:
            said = _why(data, secret) or resp.reason_phrase
            raise ToolError(f"Google Cloud error {resp.status_code}: {said}")
        if not isinstance(data, dict):  # a proxy's page, or a login page
            raise ToolError("Google Cloud error: its answer was not the API's")
        return data

    def since(minutes: int) -> tuple[datetime, datetime]:
        end = now()
        return end - timedelta(minutes=max(1, min(minutes, WEEK))), end

    def step(minutes: int) -> int:
        """Seconds between two points: whole minutes, so a window gives 60 at most."""
        return 60 * max(1, math.ceil(max(1, min(minutes, WEEK)) / POINTS))

    def bounded(filter: str) -> str:
        if len(filter) > FILTER_LIMIT:
            raise ToolError(f"a filter of at most {FILTER_LIMIT} characters")
        return filter.strip()

    def tool(fn: Callable[..., Any]) -> Callable[..., Any]:
        if fn.__name__ in offered(tools):
            mcp.tool(annotations=READ)(fn)
        return fn

    @tool
    def list_log_names() -> dict[str, Any]:
        """The logs of this Contract's Google Cloud project, as ids for a filter's
        log_id("..."): cloudaudit.googleapis.com/activity, run.googleapis.com/stdout."""
        data = api("GET", f"{LOGGING}/v2/{parent}/logs", params={"pageSize": str(NAMES)})
        names = [n for n in data.get("logNames") or [] if isinstance(n, str)]
        found = [_log(n, f"{parent}/logs/") for n in names[:NAMES]]
        return {"logs": found, "more": bool(data.get("nextPageToken"))}

    @tool
    def list_log_entries(filter: str = "", minutes: int = 60, limit: int = ROWS) -> dict[str, Any]:
        """Log entries of the last `minutes`, newest first, matching a filter in
        Logging's query language: severity>=ERROR, resource.type="cloud_run_revision",
        resource.labels.service_name="checkout", log_id("run.googleapis.com/stdout"),
        or quoted words. Don't bound the time: `minutes` does. At most 100 entries;
        a long payload is cut, and an audit entry is who did what, with its result."""
        start, end = since(minutes)
        within = f'timestamp>="{_stamp(start)}" AND timestamp<="{_stamp(end)}"'
        asked = bounded(filter)
        body = {
            "resourceNames": [parent],
            "filter": f"{within} AND ({asked})" if asked else within,
            "orderBy": "timestamp desc",
            "pageSize": max(1, min(limit, MAX_ROWS)),
        }
        data = api("POST", f"{LOGGING}/v2/entries:list", body=body)
        found = [entry(e, f"{parent}/logs/") for e in _rows(data.get("entries"))[:MAX_ROWS]]
        return {"entries": found, "more": bool(data.get("nextPageToken"))}

    @tool
    def list_metric_descriptors(filter: str = "") -> dict[str, Any]:
        """The metrics this project has, with each one's type, kind, unit and label
        names. `filter` narrows them, such as
        metric.type = starts_with("run.googleapis.com/"). At most 100."""
        params = {"pageSize": str(METRICS)}
        if asked := bounded(filter):
            params["filter"] = asked
        data = api("GET", f"{MONITORING}/v3/{parent}/metricDescriptors", params=params)
        found = [
            {
                "type": _text(d.get("type")),
                "kind": _text(d.get("metricKind"), 40),
                "value": _text(d.get("valueType"), 40),
                "unit": _text(d.get("unit"), 40),
                "description": _text(d.get("description")),
                "labels": [k for x in _rows(d.get("labels")) if (k := _text(x.get("key"), 100))][
                    :LABELS
                ],
            }
            for d in _rows(data.get("metricDescriptors"))[:METRICS]
        ]
        return {"metrics": found, "more": bool(data.get("nextPageToken"))}

    @tool
    def list_timeseries(
        filter: str,
        minutes: int = 60,
        align: Align = "mean",
        group_by: list[str] | None = None,
        reduce: Reduce = "sum",
    ) -> dict[str, Any]:
        """Time series of the last `minutes` for a Monitoring filter, such as
        metric.type="run.googleapis.com/request_count" AND
        resource.labels.service_name="checkout". Each series is aligned to at most 60
        points with `align` (rate or delta for a counter, p50, p95 or p99 for a
        distribution). With `group_by`, up to 2 labels such as
        metric.labels.response_code_class, the series of a group are combined with
        `reduce`. At most 20 series."""
        fields = group_by or []
        if len(fields) > FIELDS:
            raise ToolError(f"group by at most {FIELDS} labels")
        if not (asked := bounded(filter)):
            raise ToolError('a filter names a metric: metric.type="..."')
        start, end = since(minutes)
        params: dict[str, Any] = {
            "filter": asked,
            "interval.startTime": _stamp(start),
            "interval.endTime": _stamp(end),
            "aggregation.alignmentPeriod": f"{step(minutes)}s",
            "aggregation.perSeriesAligner": ALIGNERS[align],
            "pageSize": str(SERIES * POINTS),
        }
        if fields:
            params["aggregation.crossSeriesReducer"] = REDUCERS[reduce]
            params["aggregation.groupByFields"] = fields
        data = api("GET", f"{MONITORING}/v3/{parent}/timeSeries", params=params)
        rows = _rows(data.get("timeSeries"))
        series = []
        for row in rows[:SERIES]:
            metric, resource = _obj(row.get("metric")), _obj(row.get("resource"))
            points = [
                [_text(_obj(p.get("interval")).get("endTime"), 40), _point(p.get("value"))]
                for p in _rows(row.get("points"))[:POINTS]
            ]
            series.append(
                {
                    "metric": _text(metric.get("type")),
                    "resource": _text(resource.get("type")),
                    "labels": _labels(_obj(resource.get("labels")) | _obj(metric.get("labels"))),
                    "points": points[::-1],  # Google gives the newest first
                }
            )
        more = max(0, len(rows) - SERIES)
        return {"series": series, "unit": _text(data.get("unit"), 40), "more": more} | (
            {"partial": "Google Cloud has more points than these: narrow the filter."}
            if data.get("nextPageToken")
            else {}
        )

    @tool
    def query_range(query: str, minutes: int = 60) -> dict[str, Any]:
        """A PromQL query over the last `minutes` of this project's Cloud Monitoring
        metrics, at most 60 points a series and 20 series. A metric's name has its
        dots and slash as underscores and a colon:
        run_googleapis_com:request_count{monitored_resource="cloud_run_revision"}."""
        if not query.strip() or len(query) > FILTER_LIMIT:
            raise ToolError(f"a query of at most {FILTER_LIMIT} characters")
        start, end = since(minutes)
        body = {
            "query": query,
            "start": _stamp(start),
            "end": _stamp(end),
            "step": f"{step(minutes)}s",
        }
        url = f"{MONITORING}/v1/{parent}/location/global/prometheus/api/v1/query_range"
        data = api("POST", url, body=body)
        if data.get("status") != "success":
            said = _text(data.get("error")) or "no result"
            raise ToolError(f"Google Cloud error: {' '.join(said.split())}")
        rows = _rows(_obj(data.get("data")).get("result"))
        series = []
        for row in rows[:SERIES]:
            points = []
            values = row.get("values")
            for p in values if isinstance(values, list) else []:
                if isinstance(p, list) and len(p) == 2 and (at := _number(p[0])) is not None:
                    when = datetime.fromtimestamp(at, UTC) if abs(at) < 1e11 else None
                    points.append([_stamp(when) if when else None, _text(p[1], 40)])
            series.append({"labels": _labels(row.get("metric")), "points": points[-POINTS:]})
        return {"series": series, "more": max(0, len(rows) - SERIES)}

    @tool
    def list_traces(
        filter: str = "", minutes: int = 60, order: Literal["slowest", "newest"] = "slowest"
    ) -> dict[str, Any]:
        """Traces of the last `minutes` with their root span and total time, the
        slowest first (or the newest). `filter` is Cloud Trace's: latency:500ms,
        root:/checkout, /http/status_code:503, or a span's name. At most 20."""
        start, end = since(minutes)
        params = {
            "startTime": _stamp(start),
            "endTime": _stamp(end),
            "view": "ROOTSPAN",
            "pageSize": str(TRACES),
            "orderBy": "duration desc" if order == "slowest" else "start desc",
        }
        if asked := bounded(filter):
            params["filter"] = asked
        data = api("GET", f"{TRACE}/v1/{parent}/traces", params=params)
        found = []
        for t in _rows(data.get("traces"))[:TRACES]:
            spans = _spans(t)
            root = min(spans, key=lambda s: s["start"]) if spans else None
            found.append(
                {
                    "trace_id": _text(t.get("traceId"), 40),
                    "root": root["name"] if root else None,
                    "start": _stamp(datetime.fromtimestamp(root["start"] // 1_000_000, UTC))
                    if root
                    else None,
                    "duration_ms": _ms(root["took"]) if root else None,
                    "labels": root["labels"] if root else {},
                }
            )
        return {"traces": found, "more": bool(data.get("nextPageToken"))}

    @tool
    def get_trace(trace_id: str) -> dict[str, Any]:
        """One trace by the id gcp_list_traces or a log entry gave: its root, its
        total time, its 30 slowest spans with each one's parent, and its failed
        spans. Not every span."""
        if not TRACE_ID.fullmatch(trace_id):
            raise ToolError("a trace id is 32 hexadecimal characters")
        missing = f"no trace {trace_id} in this project: take an id from gcp_list_traces"
        url = f"{TRACE}/v1/{parent}/traces/{quote(trace_id, safe='')}"
        return summary(trace_id, api("GET", url, missing=missing))

    return mcp
