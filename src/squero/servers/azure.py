"""Azure MCP server: the Contract's subscription, read-only (slice 22.4).
A Builtin (ADR 0007): the Hub's own code over Azure Resource Manager and the Log
Analytics query API, not Azure's MCP server.

The Hub takes a token for the Contract's app registration (client credentials) at
Microsoft's login and nowhere else. The server writes every request: the subscription
is the Contract's, and the model passes a resource group, a resource id the Hub checks,
a KQL query and a few bounded values, never a subscription, a tenant, a path, a method
or a host. Every read is a GET but the log query, a POST that can only read.

The tool names are those of Azure's own MCP server, which this replaces, where it had
the tool. No code of its is here.
"""

import json
import math
import re
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from urllib.parse import quote

import httpx
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import SecretStr

from squero.safety import truncate
from squero.servers import Access

READ = ToolAnnotations(read_only_hint=True, open_world_hint=False)
TOOLS = (
    "group_list",
    "group_resource_list",
    "resource_get",
    "monitor_activitylog_list",
    "monitor_metrics_definitions",
    "monitor_metrics_query",
    "monitor_workspace_list",
    "monitor_workspace_log_query",
    "resourcehealth_availability-status_get",
    "resourcehealth_health-events_list",
)
PROBE = "group_list"  # Health reads it: a Contract's `tools` must keep it
# The two whose names Python can't spell: the function's name, and the tool's.
HYPHENED = {
    "resourcehealth_availability_status_get": "resourcehealth_availability-status_get",
    "resourcehealth_health_events_list": "resourcehealth_health-events_list",
}
# Public Azure only: the three hosts a token is asked at or sent to.
LOGIN = "https://login.microsoftonline.com"
ARM = "https://management.azure.com"
LOGS = "https://api.loganalytics.azure.com"
ARM_SCOPE = f"{ARM}/.default"
# The query API's token is asked under its older name: the login refuses the host's own
# name in some tenants (AADSTS500011), and Microsoft's client-credentials example asks this.
LOGS_SCOPE = "https://api.loganalytics.io/.default"
RESOURCES_API = "2021-04-01"  # groups, a group's resources, a provider's API versions
ACTIVITY_API = "2015-04-01"
METRICS_API = "2023-10-01"
HEALTH_API = "2022-10-01"
WORKSPACES_API = "2023-09-01"
# What resource_get reads, and nothing else: a resource's own body differs by type, and
# these are the ones an investigation meets. None returns a key or a connection string
# on a GET (those are POSTs a Reader can't make). Functions are Microsoft.Web/sites.
TYPES = (
    "Microsoft.Web/sites",
    "Microsoft.Web/serverfarms",
    "Microsoft.App/containerApps",
    "Microsoft.ContainerService/managedClusters",
    "Microsoft.Compute/virtualMachines",
    "Microsoft.Compute/virtualMachineScaleSets",
    "Microsoft.Compute/disks",
    "Microsoft.Sql/servers",
    "Microsoft.Sql/servers/databases",
    "Microsoft.DBforPostgreSQL/flexibleServers",
    "Microsoft.DBforMySQL/flexibleServers",
    "Microsoft.DocumentDB/databaseAccounts",
    "Microsoft.Cache/redis",
    "Microsoft.Storage/storageAccounts",
    "Microsoft.ServiceBus/namespaces",
    "Microsoft.EventHub/namespaces",
)
WEEK = 7 * 24 * 60  # minutes: how far back any tool reads
ROWS, MAX_ROWS = 50, 100  # activity log entries, rows of a log query
MESSAGE_LIMIT = 1000  # chars of an activity log entry's message, or of a log query's cell
PROPERTIES_LIMIT = 4000  # chars of a resource's properties as JSON
SERIES = 20  # metric series in one answer
POINTS = 60  # points in one series
NAMES = 10  # metrics asked in one query
LISTED = 100  # resource groups, or a group's resources
DEFINITIONS = 50  # metric definitions
WORKSPACES = 50
STATUSES = 50
EVENTS = 20  # service health events
COLUMNS = 50  # of a log query's table
LABELS = 20
VALUE_LIMIT = 200
QUERY_LIMIT = 4000  # chars of a KQL query
WHY_LIMIT = 200  # chars of Azure's own error

# Azure Monitor's time grains, in minutes: the first that gives 60 points at most.
GRAINS = (
    (1, "PT1M"),
    (5, "PT5M"),
    (15, "PT15M"),
    (30, "PT30M"),
    (60, "PT1H"),
    (360, "PT6H"),  # a week is 28 of these: no window needs a longer one
)
Aggregation = Literal["total", "average", "minimum", "maximum", "count"]
GUID = re.compile(r"[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
# A resource group's or a resource's name as the Hub takes it: only characters a URL's
# path and a filter's quoted value hold as they are. Azure allows more in some names
# (spaces, other alphabets); those can't be read here.
SEGMENT = re.compile(r"[-\w.()]{1,260}", re.ASCII)
NAMESPACE = re.compile(r"[A-Za-z][A-Za-z0-9.]{0,99}")
KIND = re.compile(r"[A-Za-z][A-Za-z0-9]{0,99}")
RESOURCE_ID = re.compile(
    r"/subscriptions/(?P<subscription>[^/]+)/resourceGroups/(?P<group>[^/]+)"
    r"/providers/(?P<namespace>[^/]+)/(?P<rest>.+)",
    re.IGNORECASE,
)
METRIC = re.compile(r"[A-Za-z0-9][A-Za-z0-9 _./%()-]{0,99}")  # no comma: it separates names
DIMENSION = re.compile(r"[A-Za-z][A-Za-z0-9 _./-]{0,99}")  # no quote: it goes in a filter
# KQL that reads past the workspace: another workspace, an app, a resource, a cluster,
# or a file by URL. A query can't name where it is read from.
ELSEWHERE = re.compile(
    r"\b(workspace|app|resource|cluster|database|adx|arg)\s*\(|\bexternaldata\b|\bexternal_table\b",
    re.IGNORECASE,
)
TAG = re.compile(r"<[^>]+>")  # a service health summary is HTML
AADSTS = re.compile(r"AADSTS\d{1,9}")  # Entra's own error code, in its description

INTRO = (
    "Azure (azure_ tools) is this client's subscription: its resources, their activity "
    "log, metrics and health, and its Log Analytics workspaces. Every call reads that "
    "one subscription, so never name a subscription or a tenant."
)
SENTENCES = {
    "group_resource_list": (
        "Find a resource: azure_group_list gives the resource groups and "
        "azure_group_resource_list a group's resources, each with the id the other "
        "tools take as `resource`."
    ),
    "resource_get": "azure_resource_get reads one resource: its state, SKU and settings.",
    "monitor_metrics_query": (
        "Metrics: azure_monitor_metrics_query reads a resource's metrics by name, such "
        "as Requests and Http5xx of a web app."
    ),
    "monitor_metrics_definitions": (
        "azure_monitor_metrics_definitions lists the metric names a resource has."
    ),
    "resourcehealth_availability-status_get": (
        "Health: azure_resourcehealth_availability-status_get says whether Azure sees a "
        "resource, or each resource of a group, as available, and why not."
    ),
    "resourcehealth_health-events_list": (
        "azure_resourcehealth_health-events_list lists Azure's own service issues and "
        "maintenance for the subscription."
    ),
    "monitor_workspace_log_query": (
        "Logs: azure_monitor_workspace_log_query runs a KQL query in one Log Analytics "
        'workspace, such as AppServiceConsoleLogs | where ResultDescription has "error"; '
        "the time bound is set from `minutes`."
    ),
    "monitor_workspace_list": "azure_monitor_workspace_list gives the workspaces' ids.",
}
CHANGE = (
    "What changed (a Change): azure_monitor_activitylog_list for the failing resource "
    "(`resource`) or its group over the hours before the onset lists config writes, "
    "deployments and restarts, with who and when. It names the operation, not the new "
    "values. A write shortly before the onset is a strong lead."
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
    if "monitor_activitylog_list" in has:
        said.append(CHANGE)
    return " ".join(said) + "\n"


def _obj(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _rows(value: Any) -> list[dict[str, Any]]:
    return [r for r in value if isinstance(r, dict)] if isinstance(value, list) else []


def _text(value: Any, limit: int = VALUE_LIMIT) -> str | None:
    return value[:limit] if isinstance(value, str) and value else None


def _word(value: Any) -> str | None:
    """A name as Azure often gives one: {value, localizedValue}, or plain."""
    if isinstance(value, dict):
        return _text(value.get("value")) or _text(value.get("localizedValue"))
    return _text(value)


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _words(value: Any, limit: int = LABELS) -> list[str]:
    return [w for v in _list(value) if (w := _word(v))][:limit]


def _number(value: Any) -> int | float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return value if math.isfinite(value) else None


def _filled(value: Any) -> Any:
    """A value without its empty parts (null, "", [], {}): Azure sends many."""
    if isinstance(value, dict):
        kept = {k: f for k, v in value.items() if (f := _filled(v)) not in (None, "", [], {})}
        return kept
    if isinstance(value, list):
        return [f for v in value if (f := _filled(v)) not in (None, "", [], {})]
    return value


def _compact(value: Any, limit: int) -> str:
    """A value as one line of JSON, cut."""
    return truncate(json.dumps(value, separators=(",", ":"), default=str), limit)


def _stamp(when: datetime) -> str:
    return when.strftime("%Y-%m-%dT%H:%M:%SZ")


def _at(value: Any) -> datetime | None:
    """An ISO time of Azure's, seven decimals and all; None when it is no time."""
    if not isinstance(value, str):
        return None
    try:
        when = datetime.fromisoformat(value)
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=UTC)


def _why(data: Any, *hidden: str) -> str:
    """Why Azure refused, on one line: its error's code and its most specific message,
    or the login's error and Entra's code. A token or the client secret never shows,
    even if echoed."""
    body = _obj(data)
    error = body.get("error")
    if isinstance(error, str):  # the login's form: its description quotes the tenant
        said = body.get("error_description")  # and the app, so only its code is shown
        code = AADSTS.search(said) if isinstance(said, str) else None
        parts: list[Any] = [error, code[0] if code else None]
    else:
        error = _obj(error) or body  # Resource Manager wraps it; Azure Monitor doesn't
        parts = [error.get("code"), error.get("message")]
        inner = _obj(error.get("innererror"))
        for _ in range(5):  # a KQL error says what is wrong at the bottom
            if not inner:
                break
            parts[1] = inner.get("message") if _text(inner.get("message")) else parts[1]
            inner = _obj(inner.get("innererror"))
    line = " ".join(" ".join(p for p in parts if isinstance(p, str)).split())
    for secret in hidden:
        if secret:
            line = line.replace(secret, "[hidden]")
    return line[:WHY_LIMIT]


def _segment(value: str) -> bool:
    return bool(SEGMENT.fullmatch(value)) and set(value) != {"."}


def resource_path(subscription: str, resource: str) -> tuple[str, str]:
    """A resource id as the Hub sends it, and its type (`Microsoft.Web/sites`): only one
    of this subscription, each part checked. Azure writes the fixed words in any case
    (`resourcegroups`), so they are read that way."""
    form = (
        "a resource id as azure_group_resource_list gives it: /subscriptions/.../"
        "resourceGroups/<group>/providers/<namespace>/<type>/<name>"
    )
    found = RESOURCE_ID.fullmatch(resource.strip())
    if not found:
        raise ToolError(form)
    if found["subscription"].lower() != subscription.lower():
        raise ToolError("that resource is in another subscription: this integration reads its own")
    rest = found["rest"].split("/")
    kinds, names = rest[::2], rest[1::2]
    if (
        len(rest) % 2
        or not _segment(found["group"])
        or not NAMESPACE.fullmatch(found["namespace"])
        or not all(KIND.fullmatch(k) for k in kinds)
        or not all(_segment(n) for n in names)
    ):
        raise ToolError(form)
    path = (
        f"/subscriptions/{quote(subscription, safe='')}/resourceGroups/{found['group']}"
        f"/providers/{found['namespace']}/{'/'.join(rest)}"
    )
    return path, f"{found['namespace']}/{'/'.join(kinds)}"


def grain(minutes: int) -> str:
    """Azure Monitor's time grain for a window: the smallest that gives 60 points at most."""
    need = max(1, min(minutes, WEEK)) / POINTS
    return next(name for size, name in GRAINS if size >= need)


def event(e: dict[str, Any]) -> dict[str, Any]:
    """An activity log entry as the model reads it: when, which operation on which
    resource, its result, who asked, and what Azure said, cut. Never the caller's
    claims or the request's address: the Hub doesn't ask for them."""
    status, detail = _word(e.get("status")), _word(e.get("subStatus"))
    out: dict[str, Any] = {
        "time": _text(e.get("eventTimestamp"), 40),
        "operation": _word(e.get("operationName")),
        "status": f"{status} ({detail})" if status and detail and detail != status else status,
        "level": _text(e.get("level"), 20),
        "who": _text(e.get("caller")),
        "resource": _text(e.get("resourceId"), 300),
    }
    said = e.get("description") or _obj(e.get("properties")).get("statusMessage")
    if isinstance(said, str) and said:
        out["message"] = truncate(said, MESSAGE_LIMIT)
    return out


def availability(s: dict[str, Any]) -> dict[str, Any]:
    """A resource's availability as Azure's Resource Health sees it."""
    p = _obj(s.get("properties"))
    whose = re.split(r"/providers/Microsoft\.ResourceHealth/", str(s.get("id", "")), flags=re.I)[0]
    out = {
        "resource": _text(whose, 300),
        "state": _text(p.get("availabilityState"), 40),
        "title": _text(p.get("title")),
        "summary": _text(p.get("summary"), 500),
        "reason": _text(p.get("reasonType")),
        "since": _text(p.get("occuredTime") or p.get("occurredTime"), 40),  # Azure's spelling
        "reported": _text(p.get("reportedTime"), 40),
    }
    if detail := _text(p.get("detailedStatus"), 500):
        out["detail"] = detail
    return out


def health_event(e: dict[str, Any]) -> dict[str, Any]:
    """A service health event: what Azure says is wrong, where, and since when."""
    p = _obj(e.get("properties"))
    impact = _rows(p.get("impact"))
    regions = [
        w
        for i in impact
        for r in _rows(i.get("impactedRegions"))
        if (w := _text(r.get("impactedRegion"), 60))
    ]
    said = p.get("summary")
    summary = " ".join(TAG.sub(" ", said).split()) if isinstance(said, str) else ""
    return {
        "id": _text(e.get("name"), 60),
        "type": _text(p.get("eventType"), 40),
        "status": _text(p.get("status"), 40),
        "level": _text(p.get("eventLevel") or p.get("level"), 40),
        "title": _text(p.get("title"), 300),
        "summary": truncate(summary, MESSAGE_LIMIT) if summary else None,
        "services": [w for i in impact if (w := _text(i.get("impactedService"), 100))][:LABELS],
        "regions": list(dict.fromkeys(regions))[:LABELS],
        "start": _text(p.get("impactStartTime"), 40),
        "mitigated": _text(p.get("impactMitigationTime"), 40),
        "updated": _text(p.get("lastUpdateTime"), 40),
    }


def _cell(value: Any) -> Any:
    """A log query's cell: a number or a flag as it is, text cut, anything else as JSON."""
    if value is None or isinstance(value, bool | int | float):
        return value
    if isinstance(value, str):
        return truncate(value, MESSAGE_LIMIT)
    return _compact(value, MESSAGE_LIMIT)


def build_server(
    tenant: str,
    client_id: str,
    secret: SecretStr,
    subscription: str,
    tools: Sequence[str] | None = None,
    http: httpx.Client | None = None,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> FastMCP:
    mcp: FastMCP = FastMCP("azure")
    http = http or httpx.Client(timeout=30)
    own = f"/subscriptions/{quote(subscription, safe='')}"
    # this Contract's tokens, one for each of the two APIs, until each nears its end
    held: dict[str, tuple[str, float]] = {}
    versions: dict[str, str] = {}  # a resource type's API version, once Azure named it
    known: dict[str, str] = {}  # this subscription's workspaces, once listed: id -> name

    def token(scope: str) -> str:
        """Asked when first needed, never at load: one Contract's bad secret stops no
        other's. No secret or token in any error."""
        at = now().timestamp()
        got, until = held.get(scope, ("", 0.0))
        if got and at < until - 60:
            return got
        grant = {
            "grant_type": "client_credentials",
            "client_id": client_id,
            "client_secret": secret.get_secret_value(),
            "scope": scope,
        }
        url = f"{LOGIN}/{quote(tenant, safe='')}/oauth2/v2.0/token"
        try:
            resp = http.post(url, data=grant, follow_redirects=False)
        except httpx.HTTPError as e:
            raise ToolError(f"Microsoft's login unreachable: {type(e).__name__}") from None
        try:
            data = _obj(resp.json())
        except ValueError:
            data = {}
        fresh, lasts = data.get("access_token"), _number(data.get("expires_in"))
        if resp.status_code != 200 or not isinstance(fresh, str) or not fresh:
            said = _why(data, secret.get_secret_value()) or resp.reason_phrase
            raise ToolError(f"Azure refused the app ({resp.status_code}): {said}")
        held[scope] = (fresh, at + (lasts if lasts and lasts > 0 else 300))
        return fresh

    def api(
        url: str,
        params: dict[str, str] | None = None,
        body: dict[str, Any] | None = None,
        scope: str = ARM_SCOPE,
    ) -> dict[str, Any]:
        """One read: a GET, or the log query's POST. Redirects are not followed: a token
        goes to the API it was asked for and nowhere else."""
        bearer = token(scope)
        headers = {"Authorization": f"Bearer {bearer}", "Accept": "application/json"}
        try:
            resp = http.request(
                "POST" if body else "GET",
                url,
                params=params,
                json=body,
                headers=headers,
                follow_redirects=False,
            )
        except httpx.TimeoutException:
            raise ToolError(
                "Azure took too long to answer: narrow the query, or ask for fewer minutes"
            ) from None
        except httpx.HTTPError as e:
            raise ToolError(f"Azure unreachable: {type(e).__name__}") from None
        if resp.status_code == 401:  # a token Azure no longer takes is not kept
            held.pop(scope, None)
        try:
            data = resp.json()
        except ValueError:
            data = None
        if resp.status_code != 200:
            mine = [t for t, _ in held.values()]  # either API's, whichever is echoed
            said = _why(data, bearer, *mine, secret.get_secret_value()) or resp.reason_phrase
            raise ToolError(f"Azure error {resp.status_code}: {said}")
        if not isinstance(data, dict):  # a proxy's page, or a login page
            raise ToolError("Azure error: its answer was not the API's")
        return data

    def arm(path: str, version: str, **params: str) -> dict[str, Any]:
        return api(f"{ARM}{path}", {"api-version": version, **params})

    def since(minutes: int) -> tuple[datetime, datetime]:
        end = now()
        return end - timedelta(minutes=max(1, min(minutes, WEEK))), end

    def group(name: str) -> str:
        """A resource group of this subscription, as a path."""
        if not _segment(name) or len(name) > 90:
            raise ToolError("a resource group's name, as azure_group_list gives it")
        return f"{own}/resourceGroups/{name}"

    def version(kind: str) -> str:
        """The API version Azure reads a resource type with: its default, else its
        newest that is no preview. Asked once a type."""
        if kind not in versions:
            namespace, _, name = kind.partition("/")
            data = arm(f"{own}/providers/{namespace}", RESOURCES_API)
            for t in _rows(data.get("resourceTypes")):
                if str(t.get("resourceType", "")).lower() == name.lower():
                    listed = t.get("apiVersions")
                    named = [v for v in _list(listed) if isinstance(v, str) and v]
                    stable = [v for v in named if "preview" not in v.lower()]
                    newest = max(stable or named, default="")
                    if found := _text(t.get("defaultApiVersion"), 40) or newest:
                        versions[kind] = found
            if kind not in versions:
                raise ToolError(f"Azure names no API version for {kind}")
        return versions[kind]

    def workspaces() -> list[dict[str, Any]]:
        path = f"{own}/providers/Microsoft.OperationalInsights/workspaces"
        data = arm(path, WORKSPACES_API)
        found = []
        for w in _rows(data.get("value")):
            p = _obj(w.get("properties"))
            where = RESOURCE_ID.fullmatch(str(w.get("id", "")))
            if isinstance(p.get("customerId"), str) and GUID.fullmatch(p["customerId"]):
                found.append(
                    {
                        "id": p["customerId"].lower(),
                        "name": _text(w.get("name")),
                        "resource_group": _text(where["group"]) if where else None,
                        "location": _text(w.get("location"), 60),
                        "retention_days": _number(p.get("retentionInDays")),
                    }
                )
        known.clear()
        known.update({w["id"]: w["name"] or "" for w in found})
        return found

    def tool(fn: Callable[..., Any]) -> Callable[..., Any]:
        name = HYPHENED.get(fn.__name__, fn.__name__)
        if name in offered(tools):
            mcp.tool(name=name, annotations=READ)(fn)
        return fn

    @tool
    def group_list() -> dict[str, Any]:
        """The resource groups of this Contract's Azure subscription, with each one's
        location. At most 100."""
        data = arm(f"{own}/resourcegroups", RESOURCES_API, **{"$top": str(LISTED)})
        found = [
            {"name": _text(g.get("name")), "location": _text(g.get("location"), 60)}
            for g in _rows(data.get("value"))[:LISTED]
        ]
        return {"groups": found, "more": bool(data.get("nextLink"))}

    @tool
    def group_resource_list(resource_group: str, type: str = "") -> dict[str, Any]:
        """The resources of one resource group, each with its id (what the other tools
        take as `resource`), type, location and kind. `type` keeps one type, such as
        Microsoft.Web/sites. At most 100."""
        params = {"$top": str(LISTED)}
        if wanted := type.strip():
            namespace, _, kinds = wanted.partition("/")
            if not NAMESPACE.fullmatch(namespace) or not all(
                KIND.fullmatch(k) for k in kinds.split("/")
            ):
                raise ToolError("a type is a namespace and a name: Microsoft.Web/sites")
            params["$filter"] = f"resourceType eq '{wanted}'"
        data = arm(f"{group(resource_group.strip())}/resources", RESOURCES_API, **params)
        found = [
            {
                "id": _text(r.get("id"), 500),
                "name": _text(r.get("name")),
                "type": _text(r.get("type")),
                "location": _text(r.get("location"), 60),
                "kind": _text(r.get("kind"), 100),
            }
            for r in _rows(data.get("value"))[:LISTED]
        ]
        return {"resources": found, "more": bool(data.get("nextLink"))}

    @tool
    def resource_get(resource: str) -> dict[str, Any]:
        """One resource by its id: its name, type, location, kind, SKU and its
        properties (state, settings, endpoints) without their empty values, cut at
        4,000 characters. Reads web and function apps and their plans, container apps,
        AKS clusters, virtual machines, scale sets and disks, SQL, PostgreSQL and MySQL
        servers, Cosmos DB accounts, Redis caches, storage accounts, and Service Bus
        and Event Hubs namespaces; no other type, and never a key or an app setting."""
        path, kind = resource_path(subscription, resource)
        match = next((t for t in TYPES if t.lower() == kind.lower()), None)
        if match is None:
            raise ToolError(
                f"{kind} is not a type this tool reads: its metrics, health and "
                "activity log can still be read"
            )
        data = arm(path, version(match))
        return {
            "id": _text(data.get("id"), 500),
            "name": _text(data.get("name")),
            "type": _text(data.get("type")),
            "location": _text(data.get("location"), 60),
            "kind": _text(data.get("kind"), 100),
            "sku": _filled(_obj(data.get("sku"))) or None,
            "properties": _compact(_filled(_obj(data.get("properties"))), PROPERTIES_LIMIT),
        }

    @tool
    def monitor_activitylog_list(
        resource: str = "", resource_group: str = "", minutes: int = 60, limit: int = ROWS
    ) -> dict[str, Any]:
        """The activity log of the last `minutes`, newest first: who did what to which
        resource, when, and whether it succeeded. Config writes, deployments, restarts
        and scaling show here. Give `resource` (an id; its sub-resources count too) or
        `resource_group`, or neither for the whole subscription. At most 100 entries;
        it names the operation, not the new values."""
        start, end = since(minutes)
        within = f"eventTimestamp ge '{_stamp(start)}' and eventTimestamp le '{_stamp(end)}'"
        if resource.strip():
            path, _ = resource_path(subscription, resource)
            within += f" and resourceUri eq '{path}'"
        elif named := resource_group.strip():
            group(named)
            within += f" and resourceGroupName eq '{named}'"
        data = arm(
            f"{own}/providers/Microsoft.Insights/eventtypes/management/values",
            ACTIVITY_API,
            **{
                "$filter": within,
                # no `claims`, no `httpRequest`: who the caller is in full, and from where
                "$select": "eventTimestamp,operationName,status,subStatus,level,caller,"
                "resourceId,description,properties",
            },
        )
        rows = sorted((event(e) for e in _rows(data.get("value"))), key=_when, reverse=True)
        kept = rows[: max(1, min(limit, MAX_ROWS))]
        return {"entries": kept, "more": bool(data.get("nextLink")) or len(rows) > len(kept)}

    @tool
    def monitor_metrics_definitions(resource: str, search: str = "") -> dict[str, Any]:
        """The metrics a resource has: each one's name (what
        azure_monitor_metrics_query takes), unit, usual aggregation and dimensions.
        `search` keeps those whose name or description holds a word. At most 50."""
        path, _ = resource_path(subscription, resource)
        data = arm(f"{path}/providers/Microsoft.Insights/metricDefinitions", METRICS_API)
        word = search.strip().lower()
        found = []
        for d in _rows(data.get("value")):
            name, about = _word(d.get("name")), _text(d.get("displayDescription"), 120)
            if word and word not in f"{name} {about}".lower():
                continue
            found.append(
                {
                    "name": name,
                    "unit": _text(d.get("unit"), 40),
                    "aggregation": _text(d.get("primaryAggregationType"), 40),
                    "dimensions": _words(d.get("dimensions")),
                    "description": about,
                }
            )
        return {"metrics": found[:DEFINITIONS], "more": max(0, len(found) - DEFINITIONS)}

    @tool
    def monitor_metrics_query(
        resource: str,
        metrics: list[str],
        minutes: int = 60,
        aggregation: Aggregation = "total",
        split_by: str = "",
    ) -> dict[str, Any]:
        """A resource's metrics over the last `minutes`, by name (up to 10, as
        azure_monitor_metrics_definitions gives them), each as at most 60 points of one
        `aggregation`: total for a count, average or maximum for a level. `split_by`
        gives a series for each value of one dimension, such as Instance. At most 20
        series."""
        path, _ = resource_path(subscription, resource)
        names = [m.strip() for m in metrics]
        if not names or len(names) > NAMES or not all(METRIC.fullmatch(m) for m in names):
            raise ToolError(
                f"1 to {NAMES} metric names, as azure_monitor_metrics_definitions gives"
            )
        start, end = since(minutes)
        params = {
            "timespan": f"{_stamp(start)}/{_stamp(end)}",
            "interval": grain(minutes),
            "metricnames": ",".join(names),
            "aggregation": aggregation.capitalize(),
            "AutoAdjustTimegrain": "true",
        }
        if by := split_by.strip():
            if not DIMENSION.fullmatch(by):
                raise ToolError("a dimension's name, as azure_monitor_metrics_definitions gives")
            params |= {"$filter": f"{by} eq '*'", "top": str(SERIES)}
        data = arm(f"{path}/providers/Microsoft.Insights/metrics", METRICS_API, **params)
        series = []
        for m in _rows(data.get("value")):
            base = {"metric": _word(m.get("name")), "unit": _text(m.get("unit"), 40)}
            for ts in _rows(m.get("timeseries")) or [{}]:
                labels = {
                    k: _text(d.get("value")) or ""
                    for d in _rows(ts.get("metadatavalues"))[:LABELS]
                    if (k := _word(d.get("name")))
                }
                points = [
                    [_text(p.get("timeStamp"), 40), _number(p.get(aggregation))]
                    for p in _rows(ts.get("data"))
                ]
                series.append(base | {"labels": labels, "points": points[-POINTS:]})
        return {
            "interval": _text(data.get("interval"), 20),
            "series": series[:SERIES],
            "more": max(0, len(series) - SERIES),
        }

    @tool
    def monitor_workspace_list() -> dict[str, Any]:
        """The Log Analytics workspaces of this subscription, each with the id
        azure_monitor_workspace_log_query takes. At most 50."""
        found = workspaces()
        return {"workspaces": found[:WORKSPACES], "more": max(0, len(found) - WORKSPACES)}

    @tool
    def monitor_workspace_log_query(
        workspace: str, query: str, minutes: int = 60, limit: int = ROWS
    ) -> dict[str, Any]:
        """A KQL query over the last `minutes` of one Log Analytics workspace, by the id
        azure_monitor_workspace_list gives: AppServiceConsoleLogs | where
        ResultDescription has "error" | project TimeGenerated, ResultDescription.
        Don't bound the time: `minutes` does. The query reads that workspace only: no
        workspace(), app() or resource(). At most 100 rows; a long cell is cut."""
        wanted = workspace.strip().lower()
        if not GUID.fullmatch(wanted):
            raise ToolError("a workspace's id, as azure_monitor_workspace_list gives it")
        if wanted not in known:
            workspaces()
        if wanted not in known:
            raise ToolError("no such workspace in this subscription: azure_monitor_workspace_list")
        asked = query.strip().rstrip(";").rstrip()
        if not asked or len(asked) > QUERY_LIMIT:
            raise ToolError(f"a KQL query of at most {QUERY_LIMIT} characters")
        if ELSEWHERE.search(asked):
            raise ToolError(
                "a query reads its own workspace only: no workspace(), app(), resource(), "
                "cluster(), database(), adx(), arg() or externaldata"
            )
        rows = max(1, min(limit, MAX_ROWS))
        start, end = since(minutes)
        body = {  # a row more than asked: it says whether there are more
            "query": f"{asked}\n| take {rows + 1}",
            "timespan": f"{_stamp(start)}/{_stamp(end)}",
        }
        data = api(f"{LOGS}/v1/workspaces/{wanted}/query", body=body, scope=LOGS_SCOPE)
        table = next(iter(_rows(data.get("tables"))), {})
        found = [
            [_cell(v) for v in r[:COLUMNS]] for r in _list(table.get("rows")) if isinstance(r, list)
        ]
        out = {
            "columns": [_text(c.get("name"), 100) for c in _rows(table.get("columns"))[:COLUMNS]],
            "rows": found[:rows],
            "more": len(found) > rows,
        }
        # Azure answers 200 with what it had when a query ran out of time or room
        return out | ({"partial": said} if (said := _why(data)) else {})

    @tool
    def resourcehealth_availability_status_get(
        resource: str = "", resource_group: str = ""
    ) -> dict[str, Any]:
        """Whether Azure's Resource Health sees a resource as Available, Degraded or
        Unavailable, since when, and its reason. Give `resource` (an id) for one, or
        `resource_group` for each resource of a group, or neither for the whole
        subscription; those not available come first. At most 50."""
        if resource.strip():
            path, _ = resource_path(subscription, resource)
            url = f"{path}/providers/Microsoft.ResourceHealth/availabilityStatuses/current"
            return {"statuses": [availability(arm(url, HEALTH_API))], "more": False}
        scope = group(resource_group.strip()) if resource_group.strip() else own
        data = arm(f"{scope}/providers/Microsoft.ResourceHealth/availabilityStatuses", HEALTH_API)
        found = [availability(s) for s in _rows(data.get("value"))]
        found.sort(key=lambda s: s["state"] == "Available")
        return {
            "statuses": found[:STATUSES],
            "more": bool(data.get("nextLink")) or len(found) > STATUSES,
        }

    @tool
    def resourcehealth_health_events_list(minutes: int = 24 * 60) -> dict[str, Any]:
        """Azure's own service issues, planned maintenance and advisories for this
        subscription, updated in the last `minutes`: each one's type, status, title,
        services, regions and times. At most 20."""
        start, _ = since(minutes)
        data = arm(
            f"{own}/providers/Microsoft.ResourceHealth/events",
            HEALTH_API,
            queryStartTime=f"{start.month}/{start.day}/{start.year}",  # Azure takes a day
        )
        found = [
            health_event(e)
            for e in _rows(data.get("value"))
            if (at := _at(_obj(e.get("properties")).get("lastUpdateTime"))) is None or at >= start
        ]
        return {
            "events": found[:EVENTS],
            "more": bool(data.get("nextLink")) or len(found) > EVENTS,
        }

    return mcp


def _when(row: dict[str, Any]) -> str:
    return row["time"] or ""
