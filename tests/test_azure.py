"""The Azure Builtin (slice 22.4): the Contract's subscription as Evidence, its resources,
activity log, metrics, health and logs read from Azure's own APIs by the Hub's code
(ADR 0007), with a token the Hub takes for the Contract's app registration. Answers
are synthetic, in the shapes Azure's REST reference documents."""

import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, get_args
from urllib.parse import parse_qs

import anyio
import httpx
import pytest
import yaml
from fastmcp import Client
from fastmcp.exceptions import ToolError
from langchain.mcp import MCPAdapter
from pydantic import SecretStr

from squero import agent, cli, contracts, evals
from squero.config import Settings
from squero.servers import azure

TENANT = "0a1b2c3d-0000-4000-8000-00000000000a"
APP = "0a1b2c3d-0000-4000-8000-00000000000b"
SUB = "0a1b2c3d-0000-4000-8000-00000000000c"
SECRET = "azure~client~secret~0001"
TOKEN, LOG_TOKEN = "eyJ0.synthetic-arm-token", "eyJ0.synthetic-logs-token"
NOW = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
LOGIN, ARM, LOGS = "login.microsoftonline.com", "management.azure.com", "api.loganalytics.azure.com"
LOGS_SCOPE = "https://api.loganalytics.io/.default"  # the query API's older name, not its host
OWN = f"/subscriptions/{SUB}"
RG = "shop-prod-rg"
GROUP = f"{OWN}/resourceGroups/{RG}"
SITE = f"{GROUP}/providers/Microsoft.Web/sites/shop-web"
PLAN = f"{GROUP}/providers/Microsoft.Web/serverFarms/shop-plan"
WORKSPACE = "9d8c7b6a-0000-4000-8000-000000000001"
INSIGHTS, HEALTH = "/providers/Microsoft.Insights", "/providers/Microsoft.ResourceHealth"
INTEGRATION = {
    "name": "azure",
    "tenant": TENANT,
    "client_id": APP,
    "subscription": SUB,
    "client_secret_secret": "az",
}
WITHIN = "eventTimestamp ge '2026-12-07T11:00:00Z' and eventTimestamp le '2026-12-07T12:00:00Z'"
HOUR = "2026-12-07T11:00:00Z/2026-12-07T12:00:00Z"
SELECT = (
    "eventTimestamp,operationName,status,subStatus,level,caller,resourceId,description,properties"
)
NEW_FIELDS = "azure is a Builtin.*`tenant`.*`client_id`.*`subscription`.*`client_secret_secret`"

GROUPS = {
    "value": [
        {
            "id": GROUP,
            "name": RG,
            "type": "Microsoft.Resources/resourceGroups",
            "location": "westeurope",
            "tags": {"env": "prod"},
            "properties": {"provisioningState": "Succeeded"},
        }
    ]
}
RESOURCES = {
    "value": [
        {
            "id": PLAN,
            "name": "shop-plan",
            "type": "Microsoft.Web/serverFarms",
            "kind": "linux",
            "location": "westeurope",
            "sku": {"name": "B1", "tier": "Basic"},
        },
        {
            "id": SITE,
            "name": "shop-web",
            "type": "Microsoft.Web/sites",
            "kind": "app,linux",
            "location": "westeurope",
        },
    ]
}
PROVIDER = {
    "id": f"{OWN}/providers/Microsoft.Web",
    "namespace": "Microsoft.Web",
    "resourceTypes": [
        {"resourceType": "sites/config", "apiVersions": ["2023-01-01"]},
        {
            "resourceType": "sites",
            "apiVersions": ["2025-03-01-preview", "2024-11-01", "2024-04-01"],
            "defaultApiVersion": "2024-04-01",
        },
    ],
}
WEBAPP = {
    "id": SITE,
    "name": "shop-web",
    "type": "Microsoft.Web/sites",
    "kind": "app,linux",
    "location": "West Europe",
    "tags": {"env": "prod"},
    "identity": None,
    "properties": {
        "state": "Running",
        "hostNames": ["shop-web.azurewebsites.net"],
        "enabled": True,
        "siteConfig": None,
        "hostNameSslStates": [],
        "slotSwapStatus": {},
        "clientCertEnabled": False,
        "dailyMemoryTimeQuota": 0,
        "lastModifiedTimeUtc": "2026-12-07T11:50:55.88",
        "serverFarmId": PLAN,
    },
}
CONFIG_WRITE = {
    "caller": "oncall@example.com",
    "claims": {"ipaddr": "198.51.100.7", "name": "On Call"},  # never asked for, never shown
    "httpRequest": {"clientIpAddress": "198.51.100.7"},
    "description": "",
    "eventTimestamp": "2026-12-07T11:50:56.2686962Z",
    "level": "Informational",
    "operationName": {
        "value": "Microsoft.Web/sites/config/write",
        "localizedValue": "Update web sites config",
    },
    "properties": {"statusCode": "OK", "message": "Microsoft.Web/sites/config/write"},
    "resourceId": f"{SITE}/config/web",
    "status": {"value": "Succeeded", "localizedValue": "Succeeded"},
    "subStatus": {"value": "OK", "localizedValue": "OK (HTTP Status Code: 200)"},
}
RESTART = {
    "caller": "oncall@example.com",
    "eventTimestamp": "2026-12-07T11:54:36.7323824Z",
    "level": "Error",
    "operationName": {"value": "Microsoft.Web/sites/restart/action"},
    "properties": {"statusMessage": '{"error":{"code":"Conflict","message":"site is stopping"}}'},
    "resourceId": SITE.replace("resourceGroups", "resourcegroups"),
    "status": {"value": "Failed"},
    "subStatus": {"value": "Conflict"},
}
ACTIVITY = {"value": [CONFIG_WRITE, RESTART]}
DEFINITIONS = {
    "value": [
        {
            "name": {"value": "Http5xx", "localizedValue": "Http Server Errors"},
            "displayDescription": "The count of requests resulting in an HTTP status code >= 500.",
            "unit": "Count",
            "primaryAggregationType": "Total",
            "supportedAggregationTypes": ["Total", "Average"],
            "dimensions": [{"value": "Instance", "localizedValue": "Instance"}],
        },
        {
            "name": {"value": "CpuTime", "localizedValue": "CPU Time"},
            "displayDescription": "The amount of CPU consumed by the app, in seconds.",
            "unit": "Seconds",
            "primaryAggregationType": "Total",
        },
    ]
}


def series(name: str, values: list[Any], **dimensions: str) -> dict[str, Any]:
    start = datetime(2026, 12, 7, 11, 0, tzinfo=UTC)
    return {
        "name": {"value": name, "localizedValue": name},
        "unit": "Count",
        "errorCode": "Success",
        "timeseries": [
            {
                "metadatavalues": [
                    {"name": {"value": k, "localizedValue": k}, "value": v}
                    for k, v in dimensions.items()
                ],
                "data": [
                    {"timeStamp": f"{start + timedelta(minutes=i):%Y-%m-%dT%H:%M:%SZ}"}
                    | ({} if v is None else {"total": v})
                    for i, v in enumerate(values)
                ],
            }
        ],
    }


METRICS = {
    "cost": 59,
    "timespan": HOUR,
    "interval": "PT1M",
    "namespace": "Microsoft.Web/sites",
    "resourceregion": "westeurope",
    "value": [series("Requests", [20.0, 110.0, None]), series("Http5xx", [0.0, 61.0, 84.0])],
}
STATUS = {
    "id": f"{SITE}{HEALTH}/availabilityStatuses/current",
    "name": "current",
    "type": "Microsoft.ResourceHealth/AvailabilityStatuses",
    "location": "westeurope",
    "properties": {
        "availabilityState": "Unavailable",
        "title": "Unavailable",
        "summary": "Your web app is not responding.",
        "detailedStatus": "The site failed to start.",
        "reasonType": "Customer Initiated",
        "occuredTime": "2026-12-07T11:51:21Z",
        "reportedTime": "2026-12-07T11:56:00.95Z",
    },
}
PLAN_STATUS = {
    "id": f"{PLAN.lower()}{HEALTH}/availabilityStatuses/current",
    "properties": {
        "availabilityState": "Available",
        "title": "Available",
        "summary": "The App Service plan is running normally.",
        "reasonType": "",
        "occurredTime": "2026-12-07T09:00:00Z",
        "reportedTime": "2026-12-07T11:56:00Z",
    },
}
STATUSES = {"value": [PLAN_STATUS, STATUS]}
ISSUE = {
    "id": f"{HEALTH}/events/BC_1-FXZ",
    "name": "BC_1-FXZ",
    "type": f"{HEALTH}/events",
    "properties": {
        "eventType": "ServiceIssue",
        "eventSource": "ServiceHealth",
        "status": "Active",
        "eventLevel": "Warning",
        "level": "Critical",
        "title": "App Service: failures in West Europe",
        "summary": "<p><strong>Impact:</strong> apps may\nfail to start.</p>",
        "impact": [
            {
                "impactedService": "App Service",
                "impactedRegions": [
                    {"impactedRegion": "West Europe", "status": "Active"},
                    {"impactedRegion": "North Europe"},
                ],
            },
            {
                "impactedService": "Functions",
                "impactedRegions": [{"impactedRegion": "West Europe"}],
            },
        ],
        "impactStartTime": "2026-12-07T10:45:48Z",
        "impactMitigationTime": "2026-12-07T13:00:00Z",
        "lastUpdateTime": "2026-12-07T11:43:48.1203530Z",
    },
}
EVENTS = {"value": [ISSUE]}
WORKSPACES = {
    "value": [
        {
            "id": f"{GROUP.lower()}/providers/microsoft.operationalinsights/workspaces/shop-logs",
            "name": "shop-logs",
            "type": "Microsoft.OperationalInsights/workspaces",
            "location": "westeurope",
            "properties": {
                "customerId": WORKSPACE.upper(),
                "provisioningState": "Succeeded",
                "retentionInDays": 30,
                "sku": {"name": "PerGB2018"},
            },
        }
    ]
}
TABLE = {
    "tables": [
        {
            "name": "PrimaryResult",
            "columns": [
                {"name": "TimeGenerated", "type": "datetime"},
                {"name": "ResultDescription", "type": "string"},
                {"name": "Count", "type": "long"},
            ],
            "rows": [
                ["2026-12-07T11:51:02Z", "Error: Cannot find module '/home/site/missing.js'", 3],
                ["2026-12-07T11:50:58Z", "npm start", 1],
            ],
        }
    ]
}
ANSWERS: dict[str, Any] = {
    "groups": GROUPS,
    "resources": RESOURCES,
    "provider": PROVIDER,
    "resource": WEBAPP,
    "activity": ACTIVITY,
    "definitions": DEFINITIONS,
    "metrics": METRICS,
    "status": STATUS,
    "statuses": STATUSES,
    "events": EVENTS,
    "workspaces": WORKSPACES,
    "logs": TABLE,
}
QUERY = "AppServiceConsoleLogs | project TimeGenerated, ResultDescription"
CALLS: dict[str, dict[str, Any]] = {
    "group_list": {},
    "group_resource_list": {"resource_group": RG},
    "resource_get": {"resource": SITE},
    "monitor_activitylog_list": {"resource": SITE},
    "monitor_metrics_definitions": {"resource": SITE},
    "monitor_metrics_query": {"resource": SITE, "metrics": ["Requests", "Http5xx"]},
    "monitor_workspace_list": {},
    "monitor_workspace_log_query": {"workspace": WORKSPACE, "query": QUERY},
    "resourcehealth_availability-status_get": {"resource": SITE},
    "resourcehealth_health-events_list": {},
}
WORKSPACES_PATH = f"{OWN}/providers/Microsoft.OperationalInsights/workspaces"
# every read a tool makes, in order: (method, host, path)
READS: dict[str, list[tuple[str, str, str]]] = {
    "group_list": [("GET", ARM, f"{OWN}/resourcegroups")],
    "group_resource_list": [("GET", ARM, f"{GROUP}/resources")],
    "resource_get": [("GET", ARM, f"{OWN}/providers/Microsoft.Web"), ("GET", ARM, SITE)],
    "monitor_activitylog_list": [("GET", ARM, f"{OWN}{INSIGHTS}/eventtypes/management/values")],
    "monitor_metrics_definitions": [("GET", ARM, f"{SITE}{INSIGHTS}/metricDefinitions")],
    "monitor_metrics_query": [("GET", ARM, f"{SITE}{INSIGHTS}/metrics")],
    "monitor_workspace_list": [("GET", ARM, WORKSPACES_PATH)],
    "monitor_workspace_log_query": [
        ("GET", ARM, WORKSPACES_PATH),
        ("POST", LOGS, f"/v1/workspaces/{WORKSPACE}/query"),
    ],
    "resourcehealth_availability-status_get": [
        ("GET", ARM, f"{SITE}{HEALTH}/availabilityStatuses/current")
    ],
    "resourcehealth_health-events_list": [("GET", ARM, f"{OWN}{HEALTH}/events")],
}


def kind(request: httpx.Request) -> str:
    if request.url.host == LOGIN:
        return "token"
    if request.url.host == LOGS:
        return "logs"
    path = request.url.path.lower()
    for end, name in (
        ("/resourcegroups", "groups"),
        ("/resources", "resources"),
        ("/eventtypes/management/values", "activity"),
        ("/metricdefinitions", "definitions"),
        ("/providers/microsoft.insights/metrics", "metrics"),
        ("/availabilitystatuses/current", "status"),
        ("/availabilitystatuses", "statuses"),
        ("/providers/microsoft.resourcehealth/events", "events"),
        ("/providers/microsoft.operationalinsights/workspaces", "workspaces"),
    ):
        if path.endswith(end):
            return name
    return "provider" if re.fullmatch(r"/subscriptions/[^/]+/providers/[^/]+", path) else "resource"


def scope(request: httpx.Request) -> str:
    return parse_qs(request.content.decode())["scope"][0]


class Azure:
    """A fake Azure: records every request, gives one token for each of the two APIs
    and answers each read with its real shape, whatever was asked. `answers` replaces
    one by its kind."""

    def __init__(self, **answers: Any) -> None:
        self.requests: list[httpx.Request] = []
        self.answers = ANSWERS | answers
        self.at = NOW

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if kind(request) == "token" and "token" not in self.answers:
            got = LOG_TOKEN if scope(request) == LOGS_SCOPE else TOKEN
            return httpx.Response(200, json={"access_token": got, "expires_in": 3600})
        found = self.answers[kind(request)]
        if isinstance(found, Exception):
            raise found
        return found if isinstance(found, httpx.Response) else httpx.Response(200, json=found)

    def server(self, tools: list[str] | None = None) -> Any:
        # its client would follow a redirect: the server must say not to
        http = httpx.Client(transport=httpx.MockTransport(self), follow_redirects=True)
        return azure.build_server(
            TENANT, APP, SecretStr(SECRET), SUB, tools, http, now=lambda: self.at
        )

    @property
    def asked(self) -> list[httpx.Request]:
        return [r for r in self.requests if kind(r) == "token"]

    @property
    def reads(self) -> list[httpx.Request]:
        return [r for r in self.requests if kind(r) != "token"]

    @property
    def read(self) -> httpx.Request:
        """The one read, after its token was asked."""
        token, read = self.requests
        assert kind(token) == "token"
        return read


async def ask(fake: Azure, tool: str, **args: Any) -> dict[str, Any]:
    async with Client(fake.server()) as c:
        result = await c.call_tool(tool, args)
    for hidden in (TOKEN, LOG_TOKEN, SECRET):
        assert hidden not in str(result)
    return dict(result.structured_content)


async def refused(fake: Azure, tool: str, **args: Any) -> str:
    async with Client(fake.server()) as c:
        result = await c.call_tool(tool, args, raise_on_error=False)
    assert result.is_error
    for hidden in (TOKEN, LOG_TOKEN, SECRET):
        assert hidden not in str(result)
    return str(result.content[0].text)


def params(request: httpx.Request) -> dict[str, str]:
    return dict(request.url.params)


@pytest.mark.anyio
async def test_ten_tools_and_every_one_claims_to_be_a_read() -> None:
    """A tool that doesn't claim read-only is interrupted for approval."""
    async with Client(Azure().server()) as c:
        tools = {t.name: t.annotations.read_only_hint for t in await c.list_tools()}
    assert tools == dict.fromkeys(azure.TOOLS, True)
    assert azure.access() == dict.fromkeys(azure.TOOLS, "read")
    assert set(CALLS) == set(READS) == set(azure.TOOLS) and len(azure.TOOLS) == 10
    assert azure.PROBE == "group_list"
    assert set(azure.HYPHENED.values()) == {t for t in azure.TOOLS if "-" in t}


@pytest.mark.parametrize("tool", azure.TOOLS)
@pytest.mark.anyio
async def test_every_read_is_written_by_the_hub_for_the_contracts_subscription(tool: str) -> None:
    """Resource Manager or the log query API over https, the Contract's subscription,
    and each API's own token in the Authorization header only."""
    fake = Azure()
    await ask(fake, tool, **CALLS[tool])
    assert [(r.method, r.url.host, r.url.path) for r in fake.reads] == READS[tool]
    for read in fake.reads:
        assert (read.url.scheme, read.url.port) == ("https", None)
        mine = LOG_TOKEN if read.url.host == LOGS else TOKEN
        assert read.headers["authorization"] == f"Bearer {mine}"
        assert read.headers["accept"] == "application/json"
        sent = str(read.url) + read.content.decode()
        for hidden in (TOKEN, LOG_TOKEN, SECRET, TENANT, APP):
            assert hidden not in sent
        if read.method == "GET":
            assert read.content == b"" and "api-version" in params(read)
    assert {r.url.host for r in fake.asked} == {LOGIN}


@pytest.mark.anyio
async def test_the_token_is_asked_at_microsofts_login_for_the_app_and_one_api() -> None:
    fake = Azure()
    await ask(fake, "group_list")
    (asked,) = fake.asked
    assert (asked.method, str(asked.url)) == ("POST", f"https://{LOGIN}/{TENANT}/oauth2/v2.0/token")
    assert parse_qs(asked.content.decode()) == {
        "grant_type": ["client_credentials"],
        "client_id": [APP],
        "client_secret": [SECRET],
        "scope": [f"https://{ARM}/.default"],
    }
    assert "authorization" not in asked.headers
    for r in fake.requests:  # the secret only in the body of what the login is asked
        assert SECRET not in str(r.url) and SECRET not in str(r.headers)
        assert (SECRET in r.content.decode()) == (r.url.host == LOGIN)


@pytest.mark.anyio
async def test_a_tenant_or_a_subscription_cant_change_the_path_it_is_put_in() -> None:
    """The Contract's block takes GUIDs only; the server quotes what it is given anyway."""
    fake = Azure()
    http = httpx.Client(transport=httpx.MockTransport(fake))
    server = azure.build_server("a/../b?c#d", APP, SecretStr(SECRET), "x/../y?z", None, http)
    async with Client(server) as c:
        await c.call_tool("group_list", {})
    token, read = fake.requests
    assert token.url.host == LOGIN and token.url.query == b""
    assert token.url.raw_path == b"/a%2F..%2Fb%3Fc%23d/oauth2/v2.0/token"
    assert read.url.raw_path.startswith(b"/subscriptions/x%2F..%2Fy%3Fz/resourcegroups?")


@pytest.mark.anyio
async def test_each_api_has_its_own_token_kept_until_a_minute_before_it_ends() -> None:
    fake = Azure()
    async with Client(fake.server()) as c:
        await c.call_tool("group_list", {})
        await c.call_tool("monitor_workspace_log_query", CALLS["monitor_workspace_log_query"])
        await c.call_tool("monitor_workspace_log_query", CALLS["monitor_workspace_log_query"])
        assert [scope(r) for r in fake.asked] == [
            f"https://{ARM}/.default",
            LOGS_SCOPE,
        ]
        fake.at = NOW + timedelta(seconds=3600 - 60)  # a minute before, to the second: asked again
        await c.call_tool("group_list", {})
        assert len(fake.asked) == 3
        fake.at = NOW + timedelta(seconds=3600 - 59)  # the one of a second ago is still good
        await c.call_tool("group_list", {})
        assert len(fake.asked) == 3
    assert [r.url.host for r in fake.reads if r.headers["authorization"] != f"Bearer {TOKEN}"] == [
        LOGS,
        LOGS,
    ]


@pytest.mark.parametrize("lasts", [None, "soon", 0, -5, True])
@pytest.mark.anyio
async def test_a_token_without_a_lifetime_is_kept_five_minutes(lasts: Any) -> None:
    reply = {"access_token": TOKEN} | ({} if lasts is None else {"expires_in": lasts})
    fake = Azure(token=reply)
    async with Client(fake.server()) as c:
        await c.call_tool("group_list", {})
        fake.at = NOW + timedelta(seconds=239)
        await c.call_tool("group_list", {})
        assert len(fake.asked) == 1
        fake.at = NOW + timedelta(seconds=240)
        await c.call_tool("group_list", {})
        assert len(fake.asked) == 2


@pytest.mark.anyio
async def test_a_token_azure_no_longer_takes_is_not_kept() -> None:
    fake = Azure(groups=httpx.Response(401, json={"error": {"code": "ExpiredAuthenticationToken"}}))
    async with Client(fake.server()) as c:
        first = await c.call_tool("group_list", {}, raise_on_error=False)
        assert first.content[0].text == "Azure error 401: ExpiredAuthenticationToken"
        fake.answers["groups"] = GROUPS
        await c.call_tool("group_list", {})
        assert len(fake.asked) == 2  # a new one, not the refused one again
        fake.answers["groups"] = httpx.Response(
            403, json={"error": {"code": "AuthorizationFailed"}}
        )
        await c.call_tool("group_list", {}, raise_on_error=False)
        fake.answers["groups"] = GROUPS
        await c.call_tool("group_list", {})
        assert len(fake.asked) == 2  # a 403 is the role's, not the token's


@pytest.mark.anyio
async def test_a_refused_token_of_one_api_leaves_the_others() -> None:
    fake = Azure()
    query = {"workspace": WORKSPACE, "query": "AppServiceConsoleLogs"}
    async with Client(fake.server()) as c:
        await c.call_tool("monitor_workspace_log_query", query)
        assert len(fake.asked) == 2  # one for each API
        fake.answers["groups"] = httpx.Response(401, json={"error": {"code": "Expired"}})
        await c.call_tool("group_list", {}, raise_on_error=False)
        await c.call_tool("monitor_workspace_log_query", query)
        assert len(fake.asked) == 2  # the logs' token is still its own
        fake.answers["groups"] = GROUPS
        await c.call_tool("group_list", {})
        assert len(fake.asked) == 3 and scope(fake.asked[2]) == f"https://{ARM}/.default"


# As Entra words it: the description quotes the app and the tenant.
AADSTS = (
    "AADSTS7000215: Invalid client secret provided. Ensure the secret being sent in the "
    f"request is the client secret value, not the client secret ID, for a secret added to "
    f"app '{APP}'.\r\nTrace ID: 1f2e\r\nCorrelation ID: 3d4c\r\n"
    "Timestamp: 2026-12-07 12:00:00Z"
)
UNKNOWN = f"AADSTS90002: Tenant '{TENANT}' not found. Check the tenant ID."


@pytest.mark.parametrize(
    ("reply", "said"),
    [
        (
            httpx.Response(401, json={"error": "invalid_client", "error_description": AADSTS}),
            "Azure refused the app (401): invalid_client AADSTS7000215",
        ),
        (
            httpx.Response(400, json={"error": "invalid_request", "error_description": UNKNOWN}),
            "Azure refused the app (400): invalid_request AADSTS90002",
        ),
        (
            httpx.Response(400, json={"error": "bad", "error_description": f"got {SECRET} here"}),
            "Azure refused the app (400): bad",
        ),
        (
            httpx.Response(400, json={"error": "bad", "error_description": "Error AADSTS50034."}),
            "Azure refused the app (400): bad AADSTS50034",
        ),
        (
            httpx.Response(400, json={"error": f"bad {SECRET}", "error_description": 7}),
            "Azure refused the app (400): bad [hidden]",
        ),
        (httpx.Response(200, json={"token_type": "Bearer"}), "Azure refused the app (200): OK"),
        (httpx.Response(200, json={"access_token": ""}), "Azure refused the app (200): OK"),
        (httpx.Response(200, json={"access_token": 7}), "Azure refused the app (200): OK"),
        (httpx.Response(200, json=[TOKEN]), "Azure refused the app (200): OK"),
        (
            httpx.Response(500, json={"access_token": TOKEN}),  # no token from a failed login
            "Azure refused the app (500): Internal Server Error",
        ),
        (httpx.Response(502, text="<html>bad gateway</html>"), "(502): Bad Gateway"),
        (
            httpx.Response(302, headers={"location": "https://elsewhere.example/token"}),
            "Azure refused the app (302): Found",
        ),
        (
            httpx.ConnectError(f"no route with {SECRET}"),
            "Microsoft's login unreachable: ConnectError",
        ),
        (httpx.ReadTimeout("slow"), "Microsoft's login unreachable: ReadTimeout"),
    ],
)
@pytest.mark.anyio
async def test_a_refused_app_says_why_without_the_secret_and_reads_nothing(
    reply: Any, said: str
) -> None:
    fake = Azure(token=reply)
    error = await refused(fake, "group_list")
    assert error.endswith(said) and "\n" not in error
    assert not any(x in error for x in (APP, TENANT, SECRET, "Trace ID"))  # Entra's words
    assert len(fake.asked) == 1 and fake.reads == []  # not retried, a redirect not followed
    assert "elsewhere.example" not in {r.url.host for r in fake.requests}


@pytest.mark.anyio
async def test_resource_groups_are_listed_with_their_location() -> None:
    fake = Azure()
    assert await ask(fake, "group_list") == {
        "groups": [{"name": RG, "location": "westeurope"}],
        "more": False,
    }
    assert params(fake.read) == {"api-version": "2021-04-01", "$top": "100"}


@pytest.mark.anyio
async def test_at_most_100_groups_and_odd_ones_kept_empty() -> None:
    many = [{"name": f"rg-{i}", "location": "westeurope"} for i in range(130)]
    rows = [{"name": 7}, "x", None, *many]
    fake = Azure(groups={"value": rows, "nextLink": f"https://{ARM}/next"})
    found = await ask(fake, "group_list")
    assert len(found["groups"]) == 100 and found["more"] is True
    assert found["groups"][:2] == [
        {"name": None, "location": None},
        {"name": "rg-0", "location": "westeurope"},
    ]
    assert len(fake.reads) == 1  # the next page is said, not followed
    assert await ask(Azure(groups={"value": "x"}), "group_list") == {"groups": [], "more": False}


@pytest.mark.anyio
async def test_a_groups_resources_come_with_the_id_the_other_tools_take() -> None:
    fake = Azure()
    assert await ask(fake, "group_resource_list", resource_group=f" {RG} ") == {
        "resources": [
            {
                "id": PLAN,
                "name": "shop-plan",
                "type": "Microsoft.Web/serverFarms",
                "location": "westeurope",
                "kind": "linux",
            },
            {
                "id": SITE,
                "name": "shop-web",
                "type": "Microsoft.Web/sites",
                "location": "westeurope",
                "kind": "app,linux",
            },
        ],
        "more": False,
    }
    assert fake.read.url.path == f"{GROUP}/resources"
    assert params(fake.read) == {"api-version": "2021-04-01", "$top": "100"}
    typed = Azure(resources={"value": [{"id": 7}, *[{"name": "x"}] * 120], "nextLink": "n"})
    found = await ask(typed, "group_resource_list", resource_group=RG, type=" Microsoft.Web/sites ")
    assert params(typed.read)["$filter"] == "resourceType eq 'Microsoft.Web/sites'"
    assert len(found["resources"]) == 100 and found["more"] is True
    assert found["resources"][0] == dict.fromkeys(("id", "name", "type", "location", "kind"))
    nested = Azure()
    await ask(
        nested, "group_resource_list", resource_group=RG, type="Microsoft.Sql/servers/databases"
    )
    assert params(nested.read)["$filter"] == "resourceType eq 'Microsoft.Sql/servers/databases'"


@pytest.mark.parametrize(
    "type_",
    ["sites", "Microsoft.Web/", "Microsoft.Web/sites'", "Microsoft.Web/si tes", "/sites", "a b/c",
     "Microsoft.Web/sites/", "Microsoft.Web//sites", "Microsoft.Web/sites' or name eq 'x"],
)  # fmt: skip
@pytest.mark.anyio
async def test_a_type_that_could_change_the_filter_is_refused(type_: str) -> None:
    fake = Azure()
    error = await refused(fake, "group_resource_list", resource_group=RG, type=type_)
    assert error == "a type is a namespace and a name: Microsoft.Web/sites"
    assert fake.requests == []


BAD_GROUPS = ["", "  ", "a/b", "..", ".", "a b", "rg'x", "rg?x", "rg#x", "rg%2Fx", "x" * 91, "grüp"]


@pytest.mark.parametrize("name", BAD_GROUPS)
@pytest.mark.parametrize(
    "tool",
    ["group_resource_list", "monitor_activitylog_list", "resourcehealth_availability-status_get"],
)
@pytest.mark.anyio
async def test_a_group_name_that_is_no_name_is_refused(tool: str, name: str) -> None:
    fake = Azure()
    if tool != "group_resource_list" and not name.strip():
        await ask(fake, tool, resource_group=name)  # no group: the whole subscription
        assert fake.reads[0].url.path.startswith(f"{OWN}/providers/")
        return
    error = await refused(fake, tool, resource_group=name)
    assert error == "a resource group's name, as azure_group_list gives it"
    assert fake.requests == []


@pytest.mark.parametrize("name", ["a", "x" * 90, "rg-1_(old).v2", "RG"])
@pytest.mark.anyio
async def test_a_group_name_goes_into_the_path_as_it_is(name: str) -> None:
    fake = Azure()
    await ask(fake, "group_resource_list", resource_group=name)
    assert (
        fake.read.url.raw_path.split(b"?")[0] == f"{OWN}/resourceGroups/{name}/resources".encode()
    )


DATABASE = f"{GROUP}/providers/Microsoft.Sql/servers/shop-sql/databases/orders_(v2).db"
GOOD_IDS = [
    (SITE, SITE, "Microsoft.Web/sites"),
    (f"  {SITE}\n", SITE, "Microsoft.Web/sites"),
    # as the activity log writes one: the fixed words in lower case
    (SITE.replace("resourceGroups", "resourcegroups"), SITE, "Microsoft.Web/sites"),
    (SITE.replace("/subscriptions/", "/SUBSCRIPTIONS/").replace("/providers/", "/Providers/"),
     SITE, "Microsoft.Web/sites"),
    (SITE.replace(SUB, SUB.upper()), SITE, "Microsoft.Web/sites"),
    (DATABASE, DATABASE, "Microsoft.Sql/servers/databases"),
]  # fmt: skip


@pytest.mark.parametrize(("given", "path", "type_"), GOOD_IDS)
def test_a_resource_id_of_this_subscription_becomes_the_path_the_hub_sends(
    given: str, path: str, type_: str
) -> None:
    assert azure.resource_path(SUB, given) == (path, type_)


OTHER_SUB = "0a1b2c3d-0000-4000-8000-0000000000ff"
FORM = (
    "a resource id as azure_group_resource_list gives it: /subscriptions/.../"
    "resourceGroups/<group>/providers/<namespace>/<type>/<name>"
)
ELSEWHERE = "that resource is in another subscription: this integration reads its own"
BAD_IDS = [
    ("", FORM),
    ("shop-web", FORM),
    (SITE.removeprefix("/"), FORM),
    (f"https://{ARM}{SITE}", FORM),
    (f"{GROUP}", FORM),
    (f"{GROUP}/providers/Microsoft.Web", FORM),
    (f"{GROUP}/providers/Microsoft.Web/sites", FORM),  # a type without a name
    (f"{SITE}/config", FORM),
    (f"{SITE}/", FORM),
    (f"{SITE}?api-version=1", FORM),
    (f"{SITE}#x", FORM),
    (f"{SITE}%2Fconfig", FORM),
    (f"{GROUP}/providers/Microsoft.Web/sites/..", FORM),
    (f"{GROUP}/providers/Microsoft.Web/sites/.", FORM),
    (f"{GROUP}/providers/Microsoft.Web/sites/shop web", FORM),
    (f"{GROUP}/providers/Microsoft.Web/sites/shop'web", FORM),
    (f"{GROUP}/providers/Microsoft.Web/si-tes/shop-web", FORM),
    (f"{GROUP}/providers/Micro soft.Web/sites/shop-web", FORM),
    (f"{GROUP}/providers/9Web/sites/shop-web", FORM),
    (f"{OWN}/resourceGroups/../providers/Microsoft.Web/sites/shop-web", FORM),
    (f"{OWN}/resourceGroups/a b/providers/Microsoft.Web/sites/shop-web", FORM),
    (f"{OWN}/providers/Microsoft.Web/sites/shop-web", FORM),
    (f"/subscriptions/{SUB}/x{SITE.removeprefix(OWN)}", FORM),
    (SITE.replace(SUB, OTHER_SUB), ELSEWHERE),
    (SITE.replace(SUB, SUB[:-1]), ELSEWHERE),
    (SITE.replace(SUB, f"{SUB}x"), ELSEWHERE),
]
BY_ID = [
    "resource_get",
    "monitor_activitylog_list",
    "monitor_metrics_definitions",
    "monitor_metrics_query",
    "resourcehealth_availability-status_get",
]


@pytest.mark.parametrize(("given", "said"), BAD_IDS)
@pytest.mark.parametrize("tool", BY_ID)
@pytest.mark.anyio
async def test_any_other_resource_id_is_refused_and_nothing_is_asked(
    tool: str, given: str, said: str
) -> None:
    fake = Azure()
    if not given and tool in ("monitor_activitylog_list", "resourcehealth_availability-status_get"):
        return  # no resource: the whole subscription (tested with the tool)
    error = await refused(fake, tool, **CALLS[tool] | {"resource": given})
    assert error == said
    assert fake.requests == []


@pytest.mark.anyio
async def test_a_resource_is_read_with_the_version_azure_names_and_comes_trimmed() -> None:
    fake = Azure()
    found = await ask(
        fake, "resource_get", resource=SITE.replace("resourceGroups", "RESOURCEGROUPS")
    )
    assert found == {
        "id": SITE,
        "name": "shop-web",
        "type": "Microsoft.Web/sites",
        "location": "West Europe",
        "kind": "app,linux",
        "sku": None,
        "properties": (
            '{"state":"Running","hostNames":["shop-web.azurewebsites.net"],"enabled":true,'
            '"clientCertEnabled":false,"dailyMemoryTimeQuota":0,'
            '"lastModifiedTimeUtc":"2026-12-07T11:50:55.88",'
            f'"serverFarmId":"{PLAN}"}}'
        ),
    }
    provider, read = fake.reads
    assert provider.url.path == f"{OWN}/providers/Microsoft.Web"
    assert params(provider) == {"api-version": "2021-04-01"}
    assert read.url.path == SITE and params(read) == {"api-version": "2024-04-01"}


VERSIONS = [
    ({"apiVersions": ["2025-03-01-preview", "2024-11-01", "2024-04-01"]}, "2024-11-01"),
    ({"apiVersions": ["2023-01-01", "2024-11-01", "2025-03-01-Preview"]}, "2024-11-01"),
    ({"apiVersions": ["2025-01-01-preview", "2025-03-01-preview"]}, "2025-03-01-preview"),
    ({"apiVersions": ["2024-04-01"], "defaultApiVersion": "2022-03-01"}, "2022-03-01"),
    ({"apiVersions": ["2024-04-01", 7, "", None], "defaultApiVersion": ""}, "2024-04-01"),
    ({"apiVersions": ["2024-04-01"], "defaultApiVersion": 7}, "2024-04-01"),
]


@pytest.mark.parametrize(("named", "sent"), VERSIONS)
@pytest.mark.anyio
async def test_the_version_is_azures_default_else_its_newest_that_is_no_preview(
    named: dict[str, Any], sent: str
) -> None:
    types = [{"resourceType": "serverFarms", "apiVersions": ["1999-01-01"]}, None, "x"]
    fake = Azure(provider={"resourceTypes": [*types, {"resourceType": "SITES", **named}]})
    await ask(fake, "resource_get", resource=SITE)
    assert params(fake.reads[1]) == {"api-version": sent}


@pytest.mark.parametrize(
    "provider",
    [
        {},
        {"resourceTypes": "x"},
        {"resourceTypes": [{"resourceType": "serverFarms", "apiVersions": ["2024-04-01"]}]},
        {"resourceTypes": [{"resourceType": "sites"}]},
        {"resourceTypes": [{"resourceType": "sites", "apiVersions": []}]},
        {"resourceTypes": [{"resourceType": "sites", "apiVersions": "2024-04-01"}]},
        {"resourceTypes": [{"apiVersions": ["2024-04-01"]}]},
    ],
)
@pytest.mark.anyio
async def test_a_type_azure_names_no_version_for_is_not_read(provider: dict[str, Any]) -> None:
    fake = Azure(provider=provider)
    error = await refused(fake, "resource_get", resource=SITE)
    assert error == "Azure names no API version for Microsoft.Web/sites"
    assert len(fake.reads) == 1


@pytest.mark.anyio
async def test_a_types_version_is_asked_once_and_a_sub_type_has_its_own() -> None:
    sql = {
        "resourceTypes": [
            {"resourceType": "servers", "apiVersions": ["2021-11-01"]},
            {"resourceType": "servers/databases", "apiVersions": ["2023-08-01"]},
        ]
    }
    fake = Azure(provider=sql)
    server = f"{GROUP}/providers/Microsoft.Sql/servers/shop-sql"
    async with Client(fake.server()) as c:
        for resource in (DATABASE, DATABASE, server, server.replace("servers", "SERVERS")):
            await c.call_tool("resource_get", {"resource": resource})
    asked = [(kind(r), r.url.path, params(r)["api-version"]) for r in fake.reads]
    assert asked == [
        ("provider", f"{OWN}/providers/Microsoft.Sql", "2021-04-01"),
        ("resource", DATABASE, "2023-08-01"),
        ("resource", DATABASE, "2023-08-01"),
        ("provider", f"{OWN}/providers/Microsoft.Sql", "2021-04-01"),
        ("resource", server, "2021-11-01"),
        ("resource", server.replace("servers", "SERVERS"), "2021-11-01"),
    ]


def of_type(type_: str) -> str:
    namespace, _, kinds = type_.partition("/")
    names = "/".join(f"{k}/n{i}" for i, k in enumerate(kinds.split("/")))
    return f"{GROUP}/providers/{namespace}/{names}"


@pytest.mark.parametrize("type_", azure.TYPES)
@pytest.mark.anyio
async def test_each_listed_type_is_read(type_: str) -> None:
    namespace, _, name = type_.partition("/")
    fake = Azure(
        provider={"resourceTypes": [{"resourceType": name, "apiVersions": ["2024-01-01"]}]}
    )
    await ask(fake, "resource_get", resource=of_type(type_).lower().replace(OWN.lower(), OWN))
    provider, read = fake.reads
    assert provider.url.path == f"{OWN}/providers/{namespace}"  # as the list spells it
    assert params(read) == {"api-version": "2024-01-01"}


@pytest.mark.parametrize(
    "type_",
    [
        "Microsoft.KeyVault/vaults",
        "Microsoft.KeyVault/vaults/secrets",
        "Microsoft.Web/sites/config",  # app settings live under it
        "Microsoft.Web/sites/slots",
        "Microsoft.Storage/storageAccounts/blobServices",
        "Microsoft.Authorization/roleAssignments",
        "Microsoft.Network/virtualNetworks",
        "Microsoft.Web/site",
        "Microsoft.Webx/sites",
    ],
)
@pytest.mark.anyio
async def test_a_type_off_the_list_is_refused_and_nothing_is_asked(type_: str) -> None:
    fake = Azure()
    error = await refused(fake, "resource_get", resource=of_type(type_))
    assert error == (
        f"{type_} is not a type this tool reads: its metrics, health and activity log "
        "can still be read"
    )
    assert fake.requests == []
    assert len(azure.TYPES) == 16 and len({t.lower() for t in azure.TYPES}) == 16


@pytest.mark.anyio
async def test_a_resources_properties_are_cut_at_4000_and_odd_ones_kept_bare() -> None:
    big = {"properties": {"a": "x" * 5000}, "sku": {"name": "B1", "tier": "", "capacity": 1}}
    found = await ask(Azure(resource=big), "resource_get", resource=SITE)
    assert found["properties"].startswith('{"a":"xxx') and len(found["properties"]) < 4100
    assert found["properties"].endswith("\n...[truncated 1008 chars]...\n")
    assert found["sku"] == {"name": "B1", "capacity": 1}
    odd = {"id": 7, "name": ["x"], "properties": "x", "sku": "B1", "kind": "k" * 300}
    assert await ask(Azure(resource=odd), "resource_get", resource=SITE) == {
        "id": None,
        "name": None,
        "type": None,
        "location": None,
        "kind": "k" * 100,
        "sku": None,
        "properties": "{}",
    }


def test_empty_parts_are_dropped_at_any_depth_and_zero_and_false_are_kept() -> None:
    assert azure._filled(
        {
            "a": None,
            "b": "",
            "c": [],
            "d": {},
            "e": 0,
            "f": False,
            "g": {"h": None, "i": [None, {}]},
        }
    ) == {"e": 0, "f": False}
    assert azure._filled([{"a": None}, [""], 0.0, "x", {"k": [1, None, {"z": ""}]}]) == [
        0.0,
        "x",
        {"k": [1]},
    ]


@pytest.mark.anyio
async def test_the_activity_log_is_asked_for_the_window_without_claims_or_requests() -> None:
    fake = Azure()
    found = await ask(fake, "monitor_activitylog_list")
    assert fake.read.url.path == f"{OWN}{INSIGHTS}/eventtypes/management/values"
    assert params(fake.read) == {"api-version": "2015-04-01", "$filter": WITHIN, "$select": SELECT}
    assert "claims" not in SELECT and "httpRequest" not in SELECT
    assert found == {
        "entries": [  # newest first, whatever Azure's order
            {
                "time": "2026-12-07T11:54:36.7323824Z",
                "operation": "Microsoft.Web/sites/restart/action",
                "status": "Failed (Conflict)",
                "level": "Error",
                "who": "oncall@example.com",
                "resource": SITE.replace("resourceGroups", "resourcegroups"),
                "message": '{"error":{"code":"Conflict","message":"site is stopping"}}',
            },
            {
                "time": "2026-12-07T11:50:56.2686962Z",
                "operation": "Microsoft.Web/sites/config/write",
                "status": "Succeeded (OK)",
                "level": "Informational",
                "who": "oncall@example.com",
                "resource": f"{SITE}/config/web",
            },
        ],
        "more": False,
    }
    assert "198.51.100.7" not in str(found) and "On Call" not in str(found)


@pytest.mark.anyio
async def test_the_activity_log_is_of_a_resource_or_a_group_or_the_subscription() -> None:
    one = Azure()
    lower = SITE.replace("resourceGroups", "resourcegroups")
    await ask(one, "monitor_activitylog_list", resource=lower, resource_group="other-rg")
    assert params(one.read)["$filter"] == f"{WITHIN} and resourceUri eq '{SITE}'"
    grouped = Azure()
    await ask(grouped, "monitor_activitylog_list", resource=" ", resource_group=f" {RG} ")
    assert params(grouped.read)["$filter"] == f"{WITHIN} and resourceGroupName eq '{RG}'"
    assert (
        grouped.read.url.path
        == one.read.url.path
        == f"{OWN}{INSIGHTS}/eventtypes/management/values"
    )


@pytest.mark.parametrize(
    ("limit", "kept", "more"),
    [(0, 1, True), (-3, 1, True), (2, 2, True), (3, 3, False), (100, 3, False), (5000, 3, False)],
)
@pytest.mark.anyio
async def test_at_most_the_limit_of_entries_and_the_rest_is_said(
    limit: int, kept: int, more: bool
) -> None:
    rows = [RESTART | {"eventTimestamp": f"2026-12-07T11:5{i}:00Z"} for i in (1, 3, 2)]
    found = await ask(Azure(activity={"value": rows}), "monitor_activitylog_list", limit=limit)
    assert [e["time"][14:16] for e in found["entries"]] == ["53", "52", "51"][:kept]
    assert found["more"] is more


@pytest.mark.anyio
async def test_at_most_100_entries_by_default_50_and_a_next_page_is_said() -> None:
    rows = [RESTART] * 130
    assert (
        len((await ask(Azure(activity={"value": rows}), "monitor_activitylog_list"))["entries"])
        == 50
    )
    fake = Azure(activity={"value": rows, "nextLink": f"https://{ARM}/next"})
    found = await ask(fake, "monitor_activitylog_list", limit=1000)
    assert len(found["entries"]) == 100 and found["more"] is True
    paged = Azure(activity={"value": [RESTART], "nextLink": f"https://{ARM}/next"})
    assert (await ask(paged, "monitor_activitylog_list"))["more"] is True
    assert len(paged.reads) == 1  # said, not followed


@pytest.mark.anyio
async def test_an_entrys_message_is_cut_and_odd_entries_are_kept_bare() -> None:
    rows = [
        {"eventTimestamp": "2026-12-07T11:59:00Z", "description": "d" * 1500,
         "properties": {"statusMessage": "not shown: the description comes first"}},
        {"eventTimestamp": "2026-12-07T11:58:00Z", "status": "Started", "subStatus": {"value": ""},
         "operationName": {"localizedValue": "Restart"}, "properties": {"statusMessage": 7}},
        {"eventTimestamp": "2026-12-07T11:57:00Z", "status": {"value": "Failed"},
         "subStatus": {"value": "Failed"}, "properties": "x", "description": 7},
        {"status": {"value": 7}, "subStatus": {"value": "Conflict"}, "caller": "c" * 300,
         "resourceId": "r" * 400, "level": "l" * 30},
        "x",
    ]  # fmt: skip
    found = (await ask(Azure(activity={"value": rows}), "monitor_activitylog_list"))["entries"]
    assert found[0]["message"] == "d" * 1000 + "\n...[truncated 500 chars]...\n"
    assert found[1] == {
        "time": "2026-12-07T11:58:00Z",
        "operation": "Restart",
        "status": "Started",
        "level": None,
        "who": None,
        "resource": None,
    }
    assert found[2]["status"] == "Failed" and "message" not in found[2]
    assert found[3] == {
        "time": None,
        "operation": None,
        "status": None,
        "level": "l" * 20,
        "who": "c" * 200,
        "resource": "r" * 300,
    }
    assert len(found) == 4


WINDOWS = [
    (60, "2026-12-07T11:00:00Z"),
    (1, "2026-12-07T11:59:00Z"),
    (0, "2026-12-07T11:59:00Z"),
    (-10, "2026-12-07T11:59:00Z"),
    (10080, "2026-11-30T12:00:00Z"),
    (10081, "2026-11-30T12:00:00Z"),
    (999999, "2026-11-30T12:00:00Z"),
]


@pytest.mark.parametrize(("minutes", "start"), WINDOWS)
@pytest.mark.anyio
async def test_a_read_stays_within_7_days(minutes: int, start: str) -> None:
    fake = Azure()
    async with Client(fake.server()) as c:
        await c.call_tool("monitor_activitylog_list", {"minutes": minutes})
        await c.call_tool(
            "monitor_metrics_query", CALLS["monitor_metrics_query"] | {"minutes": minutes}
        )
        await c.call_tool(
            "monitor_workspace_log_query",
            CALLS["monitor_workspace_log_query"] | {"minutes": minutes},
        )
    log, metrics, _, query = fake.reads
    assert params(log)["$filter"].startswith(f"eventTimestamp ge '{start}' and eventTimestamp le '")
    assert params(metrics)["timespan"] == f"{start}/2026-12-07T12:00:00Z"
    assert json.loads(query.content)["timespan"] == f"{start}/2026-12-07T12:00:00Z"


@pytest.mark.anyio
async def test_metric_definitions_give_each_name_unit_aggregation_and_dimensions() -> None:
    fake = Azure()
    assert await ask(fake, "monitor_metrics_definitions", resource=SITE) == {
        "metrics": [
            {
                "name": "Http5xx",
                "unit": "Count",
                "aggregation": "Total",
                "dimensions": ["Instance"],
                "description": "The count of requests resulting in an HTTP status code >= 500.",
            },
            {
                "name": "CpuTime",
                "unit": "Seconds",
                "aggregation": "Total",
                "dimensions": [],
                "description": "The amount of CPU consumed by the app, in seconds.",
            },
        ],
        "more": 0,
    }
    assert fake.read.url.path == f"{SITE}{INSIGHTS}/metricDefinitions"
    assert params(fake.read) == {"api-version": "2023-10-01"}


@pytest.mark.parametrize(
    ("search", "names"),
    [
        ("cpu", ["CpuTime"]),
        (" HTTP ", ["Http5xx"]),
        (" seconds. ", ["CpuTime"]),  # the spaces around a word are not part of it
        ("status code", ["Http5xx"]),  # a description's word
        ("", ["Http5xx", "CpuTime"]),
        ("memory", []),
    ],
)
@pytest.mark.anyio
async def test_a_search_keeps_the_metrics_whose_name_or_description_has_the_word(
    search: str, names: list[str]
) -> None:
    found = await ask(Azure(), "monitor_metrics_definitions", resource=SITE, search=search)
    assert [m["name"] for m in found["metrics"]] == names


@pytest.mark.anyio
async def test_at_most_50_metrics_each_cut_and_odd_ones_kept_empty() -> None:
    rows = [
        {
            "name": "Plain",
            "displayDescription": "d" * 300,
            "dimensions": [{"value": 7}, "Instance"],
        },
        "x",
        {"dimensions": [{"value": f"d{i}"} for i in range(30)]},
        *[{"name": {"value": f"m{i}"}} for i in range(70)],
    ]
    found = await ask(
        Azure(definitions={"value": rows}), "monitor_metrics_definitions", resource=SITE
    )
    assert len(found["metrics"]) == 50 and found["more"] == 22
    assert found["metrics"][0] == {
        "name": "Plain",
        "unit": None,
        "aggregation": None,
        "dimensions": ["Instance"],
        "description": "d" * 120,
    }
    assert found["metrics"][1]["dimensions"] == [f"d{i}" for i in range(20)]
    assert found["metrics"][1]["name"] is None
    odd = await ask(Azure(definitions={"value": 7}), "monitor_metrics_definitions", resource=SITE)
    assert odd == {"metrics": [], "more": 0}


@pytest.mark.anyio
async def test_metrics_are_asked_by_name_for_the_window_and_come_as_series_of_points() -> None:
    fake = Azure()
    found = await ask(
        fake, "monitor_metrics_query", resource=SITE, metrics=[" Requests", "Http5xx "]
    )
    assert fake.read.url.path == f"{SITE}{INSIGHTS}/metrics"
    assert params(fake.read) == {
        "api-version": "2023-10-01",
        "timespan": HOUR,
        "interval": "PT1M",
        "metricnames": "Requests,Http5xx",
        "aggregation": "Total",
        "AutoAdjustTimegrain": "true",
    }
    assert found == {
        "interval": "PT1M",
        "series": [
            {
                "metric": "Requests",
                "unit": "Count",
                "labels": {},
                "points": [
                    ["2026-12-07T11:00:00Z", 20.0],
                    ["2026-12-07T11:01:00Z", 110.0],
                    ["2026-12-07T11:02:00Z", None],  # a minute Azure has no value for
                ],
            },
            {
                "metric": "Http5xx",
                "unit": "Count",
                "labels": {},
                "points": [
                    ["2026-12-07T11:00:00Z", 0.0],
                    ["2026-12-07T11:01:00Z", 61.0],
                    ["2026-12-07T11:02:00Z", 84.0],
                ],
            },
        ],
        "more": 0,
    }


@pytest.mark.parametrize("aggregation", get_args(azure.Aggregation))
@pytest.mark.anyio
async def test_each_aggregation_is_asked_by_azures_name_and_read_from_its_own_key(
    aggregation: str,
) -> None:
    every = {"total": 1.0, "average": 2.0, "minimum": 3.0, "maximum": 4.0, "count": 5}
    data = [{"timeStamp": "2026-12-07T11:00:00Z", **every}]
    answer = {"value": [{"name": {"value": "Requests"}, "timeseries": [{"data": data}]}]}
    fake = Azure(metrics=answer)
    found = await ask(
        fake, "monitor_metrics_query", resource=SITE, metrics=["Requests"], aggregation=aggregation
    )
    assert params(fake.read)["aggregation"] == aggregation.capitalize()
    assert found["series"][0]["points"] == [["2026-12-07T11:00:00Z", every[aggregation]]]
    assert len(get_args(azure.Aggregation)) == 5


@pytest.mark.anyio
async def test_an_aggregation_azure_has_not_is_refused_by_the_schema() -> None:
    fake = Azure()
    error = await refused(
        fake, "monitor_metrics_query", resource=SITE, metrics=["Requests"], aggregation="p99"
    )
    assert "validation error" in error.lower() and fake.requests == []


GRAINS = [
    (-5, "PT1M"), (0, "PT1M"), (1, "PT1M"), (60, "PT1M"), (61, "PT5M"), (300, "PT5M"),
    (301, "PT15M"), (900, "PT15M"), (901, "PT30M"), (1800, "PT30M"), (1801, "PT1H"),
    (3600, "PT1H"), (3601, "PT6H"), (10080, "PT6H"), (999999, "PT6H"),
]  # fmt: skip


@pytest.mark.parametrize(("minutes", "interval"), GRAINS)
@pytest.mark.anyio
async def test_a_window_gives_at_most_60_points(minutes: int, interval: str) -> None:
    fake = Azure()
    await ask(fake, "monitor_metrics_query", **CALLS["monitor_metrics_query"], minutes=minutes)
    assert params(fake.read)["interval"] == interval
    assert azure.grain(minutes) == interval


@pytest.mark.anyio
async def test_a_dimension_gives_a_series_for_each_of_its_values() -> None:
    split = {
        "interval": "PT5M",
        "value": [
            {
                "name": {"value": "Http5xx"},
                "unit": "Count",
                "timeseries": [
                    series("x", [1.0], Instance="i-1")["timeseries"][0],
                    series("x", [2.0], Instance="i-2")["timeseries"][0],
                ],
            }
        ],
    }
    fake = Azure(metrics=split)
    found = await ask(
        fake, "monitor_metrics_query", resource=SITE, metrics=["Http5xx"], split_by=" Instance "
    )
    assert params(fake.read) | {"$filter": "Instance eq '*'", "top": "20"} == params(fake.read)
    assert found["interval"] == "PT5M"
    assert [(s["metric"], s["labels"], s["points"][0][1]) for s in found["series"]] == [
        ("Http5xx", {"Instance": "i-1"}, 1.0),
        ("Http5xx", {"Instance": "i-2"}, 2.0),
    ]
    plain = Azure()
    await ask(plain, "monitor_metrics_query", **CALLS["monitor_metrics_query"], split_by="  ")
    assert "$filter" not in params(plain.read) and "top" not in params(plain.read)


@pytest.mark.parametrize(
    "metrics",
    [[], [""], ["  "], ["a,b"], ["Requests", "x'y"], ["m"] * 11, ["x" * 101], ["a\nb"], ["ünits"]],
)
@pytest.mark.anyio
async def test_one_to_ten_metric_names_and_none_that_could_change_the_request(
    metrics: list[str],
) -> None:
    fake = Azure()
    error = await refused(fake, "monitor_metrics_query", resource=SITE, metrics=metrics)
    assert error == "1 to 10 metric names, as azure_monitor_metrics_definitions gives"
    assert fake.requests == []


@pytest.mark.parametrize(
    "names",
    [
        ["m"] * 10,
        ["Percentage CPU"],
        ["cpu_percent", "Http5xx"],
        ["Disk Read Bytes/sec", "x" * 100, "CPU Credits (used) %"],
    ],
)
@pytest.mark.anyio
async def test_metric_names_as_azure_spells_them_are_sent_joined(names: list[str]) -> None:
    fake = Azure()
    await ask(fake, "monitor_metrics_query", resource=SITE, metrics=names)
    assert params(fake.read)["metricnames"] == ",".join(names)


@pytest.mark.parametrize("dimension", ["x'y", "a eq '*' or b", "9x", "x" * 101, "a,b", "a\nb", "é"])
@pytest.mark.anyio
async def test_a_dimension_that_could_change_the_filter_is_refused(dimension: str) -> None:
    fake = Azure()
    error = await refused(
        fake, "monitor_metrics_query", **CALLS["monitor_metrics_query"], split_by=dimension
    )
    assert error == "a dimension's name, as azure_monitor_metrics_definitions gives"
    assert fake.requests == []


@pytest.mark.anyio
async def test_at_most_20_series_their_newest_60_points_and_odd_ones_kept_empty() -> None:
    long = series("Requests", [float(i) for i in range(75)])
    odd = {
        "name": 7,
        "unit": "u" * 60,
        "timeseries": [
            {
                "metadatavalues": [{"name": {"value": "Instance"}, "value": 7}, {"value": "x"}],
                "data": [
                    {"timeStamp": 7, "total": "many"},
                    {"total": None},
                    "x",
                    {"timeStamp": "t", "total": True},
                ],
            },
            "x",
        ],
    }
    none = {"name": {"value": "Http4xx"}, "unit": "Count", "timeseries": []}
    many = [series(f"m{i}", [1.0]) for i in range(25)]
    answer = {"interval": 7, "value": [long, odd, none, "x", *many]}
    found = await ask(
        Azure(metrics=answer), "monitor_metrics_query", **CALLS["monitor_metrics_query"]
    )
    assert found["interval"] is None
    assert len(found["series"]) == 20 and found["more"] == 8
    first, second, third = found["series"][:3]
    assert len(first["points"]) == 60 and first["points"][-1] == ["2026-12-07T12:14:00Z", 74.0]
    assert second == {
        "metric": None,
        "unit": "u" * 40,
        "labels": {"Instance": ""},
        "points": [[None, None], [None, None], ["t", None]],
    }
    # a metric Azure has no series for is still there, empty: its name was right
    assert third == {"metric": "Http4xx", "unit": "Count", "labels": {}, "points": []}
    assert await ask(
        Azure(metrics={}), "monitor_metrics_query", **CALLS["monitor_metrics_query"]
    ) == {
        "interval": None,
        "series": [],
        "more": 0,
    }


@pytest.mark.anyio
async def test_workspaces_are_listed_with_the_id_a_query_takes() -> None:
    fake = Azure()
    assert await ask(fake, "monitor_workspace_list") == {
        "workspaces": [
            {
                "id": WORKSPACE,
                "name": "shop-logs",
                "resource_group": RG,
                "location": "westeurope",
                "retention_days": 30,
            }
        ],
        "more": 0,
    }
    assert fake.read.url.path == WORKSPACES_PATH
    assert params(fake.read) == {"api-version": "2023-09-01"}


@pytest.mark.anyio
async def test_at_most_50_workspaces_and_one_without_an_id_is_left_out() -> None:
    def workspace(i: int) -> dict[str, Any]:
        return {"name": f"w{i}", "properties": {"customerId": f"9d8c7b6a-0000-4000-8000-{i:012d}"}}

    rows = [
        {"name": "no-id", "properties": {}},
        {"name": "odd-id", "properties": {"customerId": "not-a-guid"}},
        {"name": "number", "properties": {"customerId": 7}},
        {"name": "bare"},
        "x",
        *[workspace(i) for i in range(60)],
    ]
    found = await ask(Azure(workspaces={"value": rows}), "monitor_workspace_list")
    assert len(found["workspaces"]) == 50 and found["more"] == 10
    assert found["workspaces"][0] == {
        "id": "9d8c7b6a-0000-4000-8000-000000000000",
        "name": "w0",
        "resource_group": None,
        "location": None,
        "retention_days": None,
    }
    assert await ask(Azure(workspaces={}), "monitor_workspace_list") == {
        "workspaces": [],
        "more": 0,
    }


@pytest.mark.anyio
async def test_a_log_query_is_sent_to_one_workspace_with_the_window_and_a_row_cap() -> None:
    fake = Azure()
    found = await ask(
        fake,
        "monitor_workspace_log_query",
        workspace=f" {WORKSPACE.upper()} ",
        query=f" {QUERY} ;\n",
    )
    listed, query = fake.reads
    assert (listed.url.host, listed.url.path) == (ARM, WORKSPACES_PATH)
    assert (query.method, str(query.url)) == (
        "POST",
        f"https://{LOGS}/v1/workspaces/{WORKSPACE}/query",
    )
    assert json.loads(query.content) == {"query": f"{QUERY}\n| take 51", "timespan": HOUR}
    assert query.headers["authorization"] == f"Bearer {LOG_TOKEN}"
    assert query.headers["content-type"] == "application/json"
    assert found == {
        "columns": ["TimeGenerated", "ResultDescription", "Count"],
        "rows": [
            ["2026-12-07T11:51:02Z", "Error: Cannot find module '/home/site/missing.js'", 3],
            ["2026-12-07T11:50:58Z", "npm start", 1],
        ],
        "more": False,
    }


@pytest.mark.parametrize(
    ("limit", "take", "kept", "more"),
    [(0, 2, 1, True), (-4, 2, 1, True), (2, 3, 2, True), (3, 4, 3, False), (100, 101, 3, False),
     (5000, 101, 3, False)],
)  # fmt: skip
@pytest.mark.anyio
async def test_a_row_more_than_the_limit_is_asked_to_say_whether_there_are_more(
    limit: int, take: int, kept: int, more: bool
) -> None:
    table = {"tables": [{"columns": [{"name": "n"}], "rows": [[1], [2], [3]]}]}
    fake = Azure(logs=table)
    found = await ask(
        fake, "monitor_workspace_log_query", workspace=WORKSPACE, query="T", limit=limit
    )
    assert json.loads(fake.reads[-1].content)["query"] == f"T\n| take {take}"
    assert found["rows"] == [[1], [2], [3]][:kept] and found["more"] is more


@pytest.mark.parametrize("workspace", ["", "shop-logs", WORKSPACE[:-1], f"{WORKSPACE}/x", "../x"])
@pytest.mark.anyio
async def test_a_workspace_is_named_by_its_id(workspace: str) -> None:
    fake = Azure()
    error = await refused(fake, "monitor_workspace_log_query", workspace=workspace, query=QUERY)
    assert error == "a workspace's id, as azure_monitor_workspace_list gives it"
    assert fake.requests == []


@pytest.mark.anyio
async def test_a_workspace_of_another_subscription_is_never_queried() -> None:
    """The log query API takes any workspace the app can read: the Hub asks only for
    one this subscription lists."""
    fake = Azure()
    other = "9d8c7b6a-0000-4000-8000-0000000000ff"
    async with Client(fake.server()) as c:
        for _ in range(2):
            result = await c.call_tool(
                "monitor_workspace_log_query",
                {"workspace": other, "query": QUERY},
                raise_on_error=False,
            )
            assert result.content[0].text == (
                "no such workspace in this subscription: azure_monitor_workspace_list"
            )
        assert [r.url.host for r in fake.requests] == [
            LOGIN,
            ARM,
            ARM,
        ]  # listed again: it may be new
        for _ in range(2):
            await c.call_tool(
                "monitor_workspace_log_query", {"workspace": WORKSPACE, "query": QUERY}
            )
    # a known one is not listed again, and the list tool feeds the same memory
    assert [r.url.host for r in fake.requests[3:]] == [LOGIN, LOGS, LOGS]
    listed = Azure()
    async with Client(listed.server()) as c:
        await c.call_tool("monitor_workspace_list", {})
        await c.call_tool("monitor_workspace_log_query", {"workspace": WORKSPACE, "query": QUERY})
        listed.answers["workspaces"] = {"value": []}  # deleted since: gone at the next listing
        await c.call_tool("monitor_workspace_list", {})
        gone = await c.call_tool(
            "monitor_workspace_log_query",
            {"workspace": WORKSPACE, "query": QUERY},
            raise_on_error=False,
        )
    assert gone.is_error and [kind(r) for r in listed.reads] == [
        "workspaces",
        "logs",
        "workspaces",
        "workspaces",
    ]


ELSEWHERE_KQL = [
    'workspace("other").Heartbeat',
    "union Heartbeat, workspace('9d8c7b6a-0000-4000-8000-0000000000ff').Heartbeat",
    "WORKSPACE ('x').T",
    'workspace\n\t("x").T',
    'app("shop-insights").requests',
    "resource('/subscriptions/x').AzureActivity",
    'cluster("help").database("Samples").StormEvents',
    'database("x").T',
    'adx("https://help.kusto.windows.net/Samples").StormEvents',
    'arg("").Resources',
    "externaldata(x:string)[@'https://elsewhere.example/x.csv']",
    "T | join (ExternalData (y:int) ['https://x.example']) on $left.a == $right.y",
    "external_table('t')",
]


@pytest.mark.parametrize("query", ELSEWHERE_KQL)
@pytest.mark.anyio
async def test_a_query_that_reads_past_its_workspace_is_refused(query: str) -> None:
    fake = Azure()
    error = await refused(fake, "monitor_workspace_log_query", workspace=WORKSPACE, query=query)
    assert error == (
        "a query reads its own workspace only: no workspace(), app(), resource(), "
        "cluster(), database(), adx(), arg() or externaldata"
    )
    assert LOGS not in {r.url.host for r in fake.requests}


@pytest.mark.parametrize(
    "query",
    [
        'AppRequests | where AppRoleName == "shop" | summarize count() by ResultCode',
        "AzureActivity | extend workspace = 1, app = 2, resource = _ResourceId | take 5",
        "Heartbeat | summarize arg_max(TimeGenerated, *) by Computer",  # not arg(
        "AppServiceHTTPLogs | where CsHost has 'my-app' | project resourceId = _ResourceId",
        "let myworkspace = (x:int) { x }; print myworkspace(1)",
        "x" * 4000,
    ],
)
@pytest.mark.anyio
async def test_a_query_of_its_own_workspace_is_sent_as_written(query: str) -> None:
    fake = Azure()
    await ask(fake, "monitor_workspace_log_query", workspace=WORKSPACE, query=query)
    assert json.loads(fake.reads[-1].content)["query"] == f"{query}\n| take 51"


@pytest.mark.parametrize("query", ["", "   ", " ;\n", "x" * 4001])
@pytest.mark.anyio
async def test_a_query_is_not_empty_and_at_most_4000_characters(query: str) -> None:
    fake = Azure()
    error = await refused(fake, "monitor_workspace_log_query", workspace=WORKSPACE, query=query)
    assert error == "a KQL query of at most 4000 characters"
    assert LOGS not in {r.url.host for r in fake.requests}


@pytest.mark.anyio
async def test_cells_are_cut_columns_capped_and_odd_tables_kept_empty() -> None:
    wide = {
        "tables": [
            {
                "columns": [{"name": f"c{i}"} for i in range(60)] + ["x", {"name": 7}],
                "rows": [
                    ["t" * 1500, {"a": [1, 2]}, None, True, 1.5, ["x"], *range(60)],
                    "x",
                    [{"big": "y" * 2000}],
                ],
            },
            {"columns": [{"name": "second"}], "rows": [["never shown"]]},
        ]
    }
    found = await ask(
        Azure(logs=wide), "monitor_workspace_log_query", **CALLS["monitor_workspace_log_query"]
    )
    assert found["columns"] == [f"c{i}" for i in range(50)]
    first, second = found["rows"]
    assert first[:6] == [
        "t" * 1000 + "\n...[truncated 500 chars]...\n",
        '{"a":[1,2]}',
        None,
        True,
        1.5,
        '["x"]',
    ]
    assert len(first) == 50
    assert second[0].startswith('{"big":"yyy') and second[0].endswith("[truncated 1010 chars]...\n")
    for odd in ({}, {"tables": []}, {"tables": "x"}, {"tables": [{"rows": "x", "columns": 7}]}):
        got = await ask(
            Azure(logs=odd), "monitor_workspace_log_query", **CALLS["monitor_workspace_log_query"]
        )
        assert got == {"columns": [], "rows": [], "more": False}


@pytest.mark.anyio
async def test_an_answer_azure_cut_short_says_so() -> None:
    partial = TABLE | {
        "error": {
            "code": "PartialError",
            "message": "There were some errors when processing your request.",
            "details": [{"code": "EngineError"}],
            "innererror": {"code": "QueryLimit", "message": "The query ran\nout of time."},
        }
    }
    found = await ask(
        Azure(logs=partial), "monitor_workspace_log_query", **CALLS["monitor_workspace_log_query"]
    )
    assert found["partial"] == "PartialError The query ran out of time."
    assert len(found["rows"]) == 2


@pytest.mark.anyio
async def test_availability_is_of_one_resource_a_group_or_the_subscription() -> None:
    one = Azure()
    assert await ask(one, "resourcehealth_availability-status_get", resource=SITE) == {
        "statuses": [
            {
                "resource": SITE,
                "state": "Unavailable",
                "title": "Unavailable",
                "summary": "Your web app is not responding.",
                "reason": "Customer Initiated",
                "since": "2026-12-07T11:51:21Z",
                "reported": "2026-12-07T11:56:00.95Z",
                "detail": "The site failed to start.",
            }
        ],
        "more": False,
    }
    assert one.read.url.path == f"{SITE}{HEALTH}/availabilityStatuses/current"
    assert params(one.read) == {"api-version": "2022-10-01"}
    grouped = Azure()
    found = await ask(grouped, "resourcehealth_availability-status_get", resource_group=f" {RG} ")
    assert grouped.read.url.path == f"{GROUP}{HEALTH}/availabilityStatuses"
    assert params(grouped.read) == {"api-version": "2022-10-01"}
    assert [(s["resource"], s["state"]) for s in found["statuses"]] == [
        (SITE, "Unavailable"),  # what is not available comes first
        (PLAN.lower(), "Available"),
    ]
    assert found["statuses"][1] == {
        "resource": PLAN.lower(),
        "state": "Available",
        "title": "Available",
        "summary": "The App Service plan is running normally.",
        "reason": None,
        "since": "2026-12-07T09:00:00Z",  # the other spelling of the same field
        "reported": "2026-12-07T11:56:00Z",
    }
    for blank in ({}, {"resource": "  ", "resource_group": " "}):
        whole = Azure()
        await ask(whole, "resourcehealth_availability-status_get", **blank)
        assert whole.read.url.path == f"{OWN}{HEALTH}/availabilityStatuses"
    both = Azure()
    await ask(both, "resourcehealth_availability-status_get", resource=SITE, resource_group="x y")
    assert kind(both.read) == "status"  # the resource, and its group is not looked at


@pytest.mark.anyio
async def test_at_most_50_statuses_the_unavailable_first_and_odd_ones_kept_bare() -> None:
    ok = [PLAN_STATUS] * 60
    degraded = {"id": 7, "properties": {"availabilityState": "Degraded", "summary": "s" * 600}}
    rows = [*ok, degraded, {"properties": "x"}, "x", STATUS]
    found = await ask(Azure(statuses={"value": rows}), "resourcehealth_availability-status_get")
    assert len(found["statuses"]) == 50 and found["more"] is True
    assert [s["state"] for s in found["statuses"][:4]] == [
        "Degraded",
        None,
        "Unavailable",
        "Available",
    ]
    assert found["statuses"][0] == {
        "resource": "7",
        "state": "Degraded",
        "title": None,
        "summary": "s" * 500,
        "reason": None,
        "since": None,
        "reported": None,
    }
    few = Azure(statuses={"value": [STATUS], "nextLink": f"https://{ARM}/next"})
    assert (await ask(few, "resourcehealth_availability-status_get"))["more"] is True
    assert len(few.reads) == 1
    none = await ask(Azure(statuses={}), "resourcehealth_availability-status_get")
    assert none == {"statuses": [], "more": False}


def test_a_status_names_its_resource_however_azure_spells_the_provider() -> None:
    for spelt in ("Microsoft.ResourceHealth", "microsoft.resourcehealth"):
        status = {"id": f"{SITE}/providers/{spelt}/availabilityStatuses/current"}
        assert azure.availability(status)["resource"] == SITE
    assert azure.availability({"id": SITE})["resource"] == SITE


@pytest.mark.anyio
async def test_service_health_events_are_asked_from_the_windows_day_and_come_trimmed() -> None:
    fake = Azure()
    assert await ask(fake, "resourcehealth_health-events_list") == {
        "events": [
            {
                "id": "BC_1-FXZ",
                "type": "ServiceIssue",
                "status": "Active",
                "level": "Warning",
                "title": "App Service: failures in West Europe",
                "summary": "Impact: apps may fail to start.",
                "services": ["App Service", "Functions"],
                "regions": ["West Europe", "North Europe"],
                "start": "2026-12-07T10:45:48Z",
                "mitigated": "2026-12-07T13:00:00Z",
                "updated": "2026-12-07T11:43:48.1203530Z",
            }
        ],
        "more": False,
    }
    assert fake.read.url.path == f"{OWN}{HEALTH}/events"
    assert params(fake.read) == {"api-version": "2022-10-01", "queryStartTime": "12/6/2026"}


@pytest.mark.parametrize(
    ("minutes", "day"),
    [(60, "12/7/2026"), (721, "12/6/2026"), (10080, "11/30/2026"), (999999, "11/30/2026")],
)
@pytest.mark.anyio
async def test_the_events_day_is_the_one_the_window_starts_in(minutes: int, day: str) -> None:
    fake = Azure()
    await ask(fake, "resourcehealth_health-events_list", minutes=minutes)
    assert params(fake.read)["queryStartTime"] == day


def updated(when: Any, name: str) -> dict[str, Any]:
    return {"name": name, "properties": {"lastUpdateTime": when, "level": "Critical"}}


@pytest.mark.anyio
async def test_events_older_than_the_window_are_left_out_and_at_most_20_kept() -> None:
    rows = [
        updated("2026-12-07T11:00:00Z", "on the edge"),
        updated("2026-12-07T10:59:59.9999999Z", "just before"),
        updated("2026-12-07T13:00:00+02:00", "edge elsewhere"),
        updated("2026-12-07T11:30:00", "no zone: UTC"),
        updated("2026-12-07T10:30:00", "no zone, before"),
        updated("yesterday", "no time: kept"),
        updated(None, "none: kept"),
        {"name": "bare"},
        "x",
    ]
    found = await ask(
        Azure(events={"value": rows}), "resourcehealth_health-events_list", minutes=60
    )
    assert [e["id"] for e in found["events"]] == [
        "on the edge",
        "edge elsewhere",
        "no zone: UTC",
        "no time: kept",
        "none: kept",
        "bare",
    ]
    assert found["events"][0] == {
        "id": "on the edge",
        "type": None,
        "status": None,
        "level": "Critical",  # the older field, where the newer is missing
        "title": None,
        "summary": None,
        "services": [],
        "regions": [],
        "start": None,
        "mitigated": None,
        "updated": "2026-12-07T11:00:00Z",
    }
    many = {"value": [ISSUE] * 25}
    cut = await ask(Azure(events=many), "resourcehealth_health-events_list")
    assert len(cut["events"]) == 20 and cut["more"] is True
    paged = Azure(events={"value": [ISSUE], "nextLink": f"https://{ARM}/next"})
    assert (await ask(paged, "resourcehealth_health-events_list"))["more"] is True
    assert await ask(Azure(events={}), "resourcehealth_health-events_list") == {
        "events": [],
        "more": False,
    }


@pytest.mark.anyio
async def test_an_events_summary_is_text_cut_and_its_lists_are_capped() -> None:
    regions = [{"impactedRegion": f"r{i}"} for i in range(30)]
    big = {
        "name": "n" * 80,
        "properties": {
            "summary": "<div>" + "w " * 800 + "</div>",
            "impact": [
                {"impactedService": 7, "impactedRegions": [*regions, {"impactedRegion": 7}, "x"]},
                {"impactedService": "s", "impactedRegions": [{"impactedRegion": "r0"}]},
                "x",
            ],
        },
    }
    (found,) = (await ask(Azure(events={"value": [big]}), "resourcehealth_health-events_list"))[
        "events"
    ]
    assert found["id"] == "n" * 60
    assert found["summary"].startswith("w w w") and found["summary"].endswith("chars]...\n")
    assert len(found["summary"]) < 1100 and "<" not in found["summary"]
    assert found["services"] == ["s"]
    assert found["regions"] == [f"r{i}" for i in range(20)]  # each once
    odd = {"name": "x", "properties": {"summary": 7, "impact": "x"}}
    (bare,) = (await ask(Azure(events={"value": [odd]}), "resourcehealth_health-events_list"))[
        "events"
    ]
    assert bare["summary"] is None and bare["services"] == [] and bare["regions"] == []


@pytest.mark.anyio
async def test_the_log_apis_own_token_never_shows_and_an_empty_secret_hides_nothing() -> None:
    echo = httpx.Response(400, json={"error": {"code": "C", "message": f"token {LOG_TOKEN}"}})
    error = await refused(
        Azure(logs=echo), "monitor_workspace_log_query", workspace=WORKSPACE, query="T"
    )
    assert error == "Azure error 400: C token [hidden]"
    assert azure._why({"error": {"message": "as it is"}}, "", "it") == "as [hidden] is"
    assert azure._why("x") == azure._why(None) == azure._why({"error": 7}) == ""


def test_a_number_is_finite_and_no_flag() -> None:
    assert [azure._number(v) for v in (1, 2.5, 0, True, "7", None, float("nan"), float("inf"))] == [
        1,
        2.5,
        0,
        None,
        None,
        None,
        None,
        None,
    ]


def test_a_time_of_azures_is_read_with_its_seven_decimals() -> None:
    assert azure._at("2026-12-07T11:43:48.1203530Z") == datetime(
        2026, 12, 7, 11, 43, 48, 120353, tzinfo=UTC
    )
    assert azure._at("2026-12-07T11:43:48") == datetime(2026, 12, 7, 11, 43, 48, tzinfo=UTC)
    assert azure._at("12/7/2026") is None and azure._at(7) is None and azure._at("") is None


DENIED = {
    "error": {
        "code": "AuthorizationFailed",
        "message": "The client 'x' does not have authorization\nto perform action 'read'.",
    }
}
KQL = {
    "error": {
        "message": "The request had some invalid properties",
        "code": "BadArgumentError",
        "innererror": {
            "code": "SemanticError",
            "message": "A semantic error occurred.",
            "innererror": {
                "code": "SEM0100",
                "message": "'where' operator: Failed to resolve scalar expression named 'Foo'",
            },
        },
    }
}
DEEP: dict[str, Any] = {"message": "the last one"}
for depth in range(8):
    DEEP = {"message": f"level {depth}", "innererror": DEEP}
ERRORS = [
    (
        httpx.Response(403, json=DENIED),
        "Azure error 403: AuthorizationFailed The client 'x' does not have authorization "
        "to perform action 'read'.",
    ),
    (  # Azure Monitor's own form: not wrapped
        httpx.Response(400, json={"code": "BadRequest", "message": "Failed to find metric"}),
        "Azure error 400: BadRequest Failed to find metric",
    ),
    (
        httpx.Response(400, json=KQL),
        "Azure error 400: BadArgumentError 'where' operator: Failed to resolve scalar "
        "expression named 'Foo'",
    ),
    (  # an inner error without words of its own keeps the one above it
        httpx.Response(
            400, json={"error": {"code": "C", "message": "outer", "innererror": {"x": 1}}}
        ),
        "Azure error 400: C outer",
    ),
    (
        httpx.Response(400, json={"error": {"code": "C", "message": "m", "innererror": DEEP}}),
        "Azure error 400: C level 3",  # five levels down and no further
    ),
    (
        httpx.Response(400, json={"error": {"message": f"bad token {TOKEN} here"}}),
        "Azure error 400: bad token [hidden] here",  # the log API echoing the other API's too
    ),
    (
        httpx.Response(400, json={"error": {"message": f"secret {SECRET} echoed"}}),
        "Azure error 400: secret [hidden] echoed",
    ),
    (
        httpx.Response(
            409, json={"error": {"code": "ResourceProviderNotRegistered", "message": 7}}
        ),
        "Azure error 409: ResourceProviderNotRegistered",
    ),
    (
        httpx.Response(400, json={"error": "invalid", "error_description": "odd form"}),
        "Azure error 400: invalid",
    ),
    (httpx.Response(500, json={"error": {"message": "x" * 500}}), "Azure error 500: " + "x" * 200),
    (httpx.Response(500, json={"error": {}}), "Azure error 500: Internal Server Error"),
    (httpx.Response(500, json=["x"]), "Azure error 500: Internal Server Error"),
    (httpx.Response(404, json={"error": {"code": "ResourceNotFound"}}), "404: ResourceNotFound"),
    (httpx.Response(503, text="<html>down</html>"), "Azure error 503: Service Unavailable"),
    (httpx.Response(204), "Azure error 204: No Content"),
    (
        httpx.Response(302, headers={"location": "https://elsewhere.example/"}),
        "Azure error 302: Found",
    ),
    (httpx.Response(200, text="<html>login</html>"), "Azure error: its answer was not the API's"),
    (httpx.Response(200, json=["x"]), "Azure error: its answer was not the API's"),
    (
        httpx.ReadTimeout("slow"),
        "Azure took too long to answer: narrow the query, or ask for fewer minutes",
    ),
    (httpx.ConnectError(f"no route with {TOKEN}"), "Azure unreachable: ConnectError"),
]


@pytest.mark.parametrize(("answer", "said"), ERRORS)
@pytest.mark.parametrize(
    "tool", ["monitor_activitylog_list", "monitor_metrics_query", "monitor_workspace_log_query"]
)
@pytest.mark.anyio
async def test_an_error_is_one_line_asked_once_and_never_shows_a_token_or_the_secret(
    tool: str, answer: Any, said: str
) -> None:
    fake = Azure(activity=answer, metrics=answer, logs=answer)
    error = await refused(fake, tool, **CALLS[tool])
    assert error.endswith(said) and "\n" not in error and len(error) < 260
    asked = [r for r in fake.reads if kind(r) != "workspaces"]
    assert len(asked) == 1  # not retried, and a redirect is not followed
    assert "elsewhere.example" not in {r.url.host for r in fake.requests}


@pytest.mark.anyio
async def test_a_contracts_tools_list_offers_only_those_tools() -> None:
    few = ["group_list", "resourcehealth_availability-status_get"]
    async with Client(Azure().server(few)) as c:
        assert sorted(t.name for t in await c.list_tools()) == few
        missing = await c.call_tool("resource_get", {"resource": SITE}, raise_on_error=False)
        spelled = await c.call_tool(
            "resourcehealth_availability_status_get", {}, raise_on_error=False
        )  # the function's name is no tool's
    assert missing.is_error and "Unknown tool" in missing.content[0].text
    assert spelled.is_error and "Unknown tool" in spelled.content[0].text
    assert azure.access(few) == dict.fromkeys(few, "read")
    assert azure.offered(None) == azure.TOOLS and azure.offered([]) == ()
    assert azure.offered(["resource_get", "group_list"]) == ("group_list", "resource_get")


def test_the_guide_names_only_the_tools_the_contract_has() -> None:
    whole = azure.guide()
    for tool in azure.TOOLS:
        assert f"azure_{tool}" in whole
    assert whole.startswith("Azure (azure_ tools) is this client's subscription")
    assert "never name a subscription or a tenant" in whole and whole.endswith("strong lead.\n")
    assert "What changed (a Change): azure_monitor_activitylog_list" in whole
    assert SUB not in whole and TENANT not in whole  # the Hub's to write, not the model's
    few = azure.guide(["group_list", "monitor_metrics_query"])
    assert "azure_monitor_metrics_query" in few
    for gone in azure.TOOLS:
        if gone not in ("group_list", "monitor_metrics_query"):
            assert f"azure_{gone}" not in few, gone
    assert "a Change" not in few
    assert azure.guide(["group_list"]) == azure.INTRO + "\n"
    assert set(azure.SENTENCES) < set(azure.TOOLS)
    # a sentence names its own tool, and beside it only the one every Contract has
    for tool, sentence in azure.SENTENCES.items():
        named = set(re.findall(r"azure_([a-z_-]+[a-z])", sentence))
        assert named - {azure.PROBE} == {tool}, tool


def build(**over: Any) -> contracts.Contract:
    return contracts.build({"id": "a", "name": "a", "integrations": [{**INTEGRATION, **over}]})


def test_the_contract_names_a_tenant_an_app_a_subscription_a_secret_and_maybe_fewer_tools() -> None:
    (block,) = build().integrations
    assert isinstance(block, contracts.Azure)
    assert (block.tenant, block.client_id, block.subscription) == (TENANT, APP, SUB)
    assert (block.client_secret_secret, block.tools) == ("az", None)
    few = build(tools=["group_list", "resourcehealth_health-events_list"]).integrations[0]
    assert few.tools == ["group_list", "resourcehealth_health-events_list"]
    assert build().secret_refs() == {"az"}
    assert set(get_args(contracts.AzureTool)) == set(azure.TOOLS)
    assert "azure" in contracts.BUILTINS
    for missing in ("tenant", "client_id", "subscription", "client_secret_secret"):
        block = {k: v for k, v in INTEGRATION.items() if k != missing}
        with pytest.raises(Exception, match=missing):
            contracts.build({"id": "a", "name": "a", "integrations": [block]})
    with pytest.raises(Exception, match="Extra inputs"):
        build(cloud="AzureUSGovernment")
    with pytest.raises(Exception, match="Extra inputs"):
        build(client_secret="plain")


@pytest.mark.parametrize("field", ["tenant", "client_id", "subscription"])
@pytest.mark.parametrize(
    "value",
    [
        "",
        "common",
        "acme.onmicrosoft.com",
        TENANT[:-1],
        TENANT + "0",
        TENANT.replace("-", ""),
        TENANT.replace("a", "g"),
        f"{TENANT}/x",
        f"{TENANT}\n",
        f" {TENANT}",
        "a/../b?c#d",
    ],
)
def test_an_id_is_a_guid_and_nothing_else(field: str, value: str) -> None:
    with pytest.raises(Exception, match=field):
        build(**{field: value})
    assert build(**{field: TENANT.upper()}).integrations[0]  # as the portal may show one


def test_a_tools_list_names_real_tools_once_and_keeps_the_health_check() -> None:
    with pytest.raises(Exception, match="tools must keep group_list: the Health check reads it"):
        build(tools=["resource_get"])
    with pytest.raises(Exception, match="tools must keep group_list"):
        build(tools=[])
    with pytest.raises(Exception, match="tools: a tool is listed twice"):
        build(tools=["group_list", "resource_get", "resource_get"])
    for unknown in ("keyvault_secret_get", "appservice_webapp_get", "subscription_list"):
        with pytest.raises(Exception, match="tools"):
            build(tools=["group_list", unknown])
    with pytest.raises(Exception, match="tools"):  # the vendor block's form
        build(tools={"group_list": "read"})


OLD = {
    "name": "azure",
    "vendor": "azure",
    "env": {"AZURE_TENANT_ID": TENANT, "AZURE_CLIENT_ID": APP, "AZURE_SUBSCRIPTION_ID": SUB},
    "env_secrets": {"AZURE_CLIENT_SECRET": "az"},
    "tools": {"group_list": "read"},
}


@pytest.mark.parametrize(
    "old",
    [
        OLD,
        {**INTEGRATION, "vendor": "azure"},
        {**INTEGRATION, "env": {"AZURE_SUBSCRIPTION_ID": SUB}},
        {**INTEGRATION, "env_secrets": {"AZURE_CLIENT_SECRET": "az"}},
        {**OLD, "name": "az"},
    ],
)
def test_a_vendor_block_for_azure_is_refused_naming_the_new_fields(old: dict[str, Any]) -> None:
    with pytest.raises(Exception, match=NEW_FIELDS):
        contracts.build({"id": "a", "name": "a", "integrations": [old]})


def test_the_vendor_is_gone_from_the_registry_the_image_and_the_snapshots() -> None:
    from squero.servers import vendors

    assert vendors.VENDORS == {}  # the last one: 22.5 removes the registry
    assert not hasattr(vendors, "AZURE_TOOLS")
    assert not (vendors.SNAPSHOTS / "azure.json").exists()
    root = Path(__file__).parent.parent
    for file in ("Makefile", "Dockerfile", "demo/hub-smoke.sh"):
        text = (root / file).read_text()
        assert "azmcp" not in text and "snapshot azure" not in text, file


def test_a_contract_has_one_azure_and_its_ids_name_the_client() -> None:
    with pytest.raises(Exception, match="azure"):
        contracts.build({"id": "a", "name": "a", "integrations": [INTEGRATION, INTEGRATION]})
    found = contracts.identifiers(build())
    assert found[SUB] == "Azure subscription"
    assert found[TENANT] == "Azure tenant" and found[APP] == "Azure app"
    one = build()
    assert one.azure() is one.integrations[0]
    other = {"id": "a", "name": "a", "integrations": [{"name": "runbooks"}]}
    assert contracts.build(other).azure() is None


def contract(cid: str = "a", secret: str = SECRET, **over: Any) -> contracts.Contract:
    return contracts.build(
        {"id": cid, "name": cid, "integrations": [{**INTEGRATION, **over}]},
        secrets={"az": SecretStr(secret)},
    )


@pytest.mark.anyio
async def test_the_hub_lists_every_tool_as_a_read_and_none_needs_approval(
    settings: Settings,
) -> None:
    toolbox = agent.build_mcp(contract(), settings)
    assert toolbox.access == {f"azure_{t}": "read" for t in azure.TOOLS}
    assert toolbox.link_tools == set()  # no links in a Report from Azure
    async with MCPAdapter(toolbox.mcp) as adapter:
        tools = await agent.load_tools(adapter, toolbox.access)
    assert sorted(t.name for t in tools) == sorted(toolbox.access)
    assert agent.gated(tools, toolbox.access) == set()


def test_azure_has_a_health_check_and_a_guide_only_when_present(settings: Settings) -> None:
    c = contract()
    assert agent.probes(c) == [("azure", "azure_group_list", {})]
    toolbox = agent.build_mcp(c, settings)
    assert agent.prompt("triage", toolbox) == agent.SYSTEM_PROMPT + "\n" + azure.guide()
    assert agent.prompt("question", toolbox) == agent.QUESTION_PROMPT + "\n" + azure.guide()
    few = contract(tools=["group_list", "monitor_metrics_query"])
    assert agent.probes(few) == [("azure", "azure_group_list", {})]
    narrowed = agent.build_mcp(few, settings)
    assert narrowed.access == {"azure_group_list": "read", "azure_monitor_metrics_query": "read"}
    # and the server itself has no other tool: the Hub's list is not the only guard
    assert sorted(t.name for t in anyio.run(narrowed.mcp.list_tools)) == sorted(narrowed.access)
    said = agent.prompt("triage", narrowed)
    assert said == agent.SYSTEM_PROMPT + "\n" + azure.guide(["group_list", "monitor_metrics_query"])
    assert "azure_resource_get" not in said
    without = contracts.build({"id": "b", "name": "b", "integrations": [{"name": "runbooks"}]})
    assert "azure_" not in agent.prompt("triage", agent.build_mcp(without, settings))


@pytest.mark.anyio
async def test_the_health_check_is_one_authenticated_read_of_the_resource_groups(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Listing tools needs no credential: without this read a revoked secret would
    show as healthy. And the secret is asked for when a tool first needs a token,
    never at load: a Contract with a refused one still builds."""
    fake = Azure()
    real = httpx.Client
    monkeypatch.setattr(
        azure.httpx, "Client", lambda **_: real(transport=httpx.MockTransport(fake))
    )
    c = contract()
    assert fake.requests == []
    ((_, tool, args),) = agent.probes(c)
    async with Client(agent.build_mcp(c, settings).mcp) as tools:
        await tools.call_tool(tool, args)
        assert fake.read.url.path == f"{OWN}/resourcegroups"
        assert fake.read.headers["authorization"] == f"Bearer {TOKEN}"
        fake.answers["token"] = httpx.Response(401, json={"error": "invalid_client"})
        fake.at = NOW + timedelta(hours=2)
    bad = Azure(token=httpx.Response(401, json={"error": "invalid_client"}))
    monkeypatch.setattr(azure.httpx, "Client", lambda **_: real(transport=httpx.MockTransport(bad)))
    async with Client(agent.build_mcp(contract(), settings).mcp) as tools:
        result = await tools.call_tool(tool, args, raise_on_error=False)
    assert result.content[0].text == "Azure refused the app (401): invalid_client"
    assert bad.reads == []


@pytest.mark.anyio
async def test_each_contracts_app_reads_its_own_subscription_only(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Isolation: two Contracts, built as the Hub builds them. Each one's secret goes
    to its own tenant's login with its own app, each token goes with its own
    subscription only, on every tool, and neither Contract's client is the other's."""
    theirs = {
        "shop": ("5a000000-0000-4000-8000-000000000001", "5a000000-0000-4000-8000-000000000002",
                 "5a000000-0000-4000-8000-000000000003", "shop~secret"),
        "bank": ("ba000000-0000-4000-8000-000000000001", "ba000000-0000-4000-8000-000000000002",
                 "ba000000-0000-4000-8000-000000000003", "bank~secret"),
    }  # fmt: skip
    seen: list[tuple[str, str, str]] = []
    made: list[dict[str, Any]] = []
    fake = Azure()

    def handler(request: httpx.Request) -> httpx.Response:
        if kind(request) == "token":
            form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
            (who,) = (c for c, (_, app, _, _) in theirs.items() if app == form["client_id"])
            tenant, _, _, secret = theirs[who]
            assert request.url.path == f"/{tenant}/oauth2/v2.0/token"
            assert form["client_secret"] == secret
            api = "logs" if form["scope"] == LOGS_SCOPE else "arm"
            return httpx.Response(200, json={"access_token": f"token-of-{who}-{api}"})
        seen.append((request.headers["authorization"], request.url.host, request.url.path))
        return fake(request)

    real = httpx.Client  # the patch below replaces it for the whole module

    def client(**kwargs: Any) -> httpx.Client:
        made.append(kwargs)
        return real(transport=httpx.MockTransport(handler))

    monkeypatch.setattr(azure.httpx, "Client", client)
    for cid, (tenant, app, subscription, secret) in theirs.items():
        c = contract(cid, secret, tenant=tenant, client_id=app, subscription=subscription)
        async with Client(agent.build_mcp(c, settings).mcp) as tools:
            for tool, args in CALLS.items():
                args = {
                    k: v.replace(SUB, subscription) if k == "resource" else v
                    for k, v in args.items()
                }
                found = await tools.call_tool(f"azure_{tool}", args)
                assert "token-of" not in str(found) and "secret" not in str(found)
            other = await tools.call_tool(  # the other Contract's resource, by its id
                "azure_resource_get", {"resource": SITE}, raise_on_error=False
            )
            assert other.is_error and "another subscription" in other.content[0].text
    assert made == [{"timeout": 30}, {"timeout": 30}]  # no redirects, no shared login
    reads = sum(len(r) for r in READS.values()) - 1  # the workspaces, listed just before
    assert len(seen) == 2 * reads
    for who, mine in (("shop", seen[:reads]), ("bank", seen[reads:])):
        other = "bank" if who == "shop" else "shop"
        for token, host, path in mine:
            if host == LOGS:
                assert token == f"Bearer token-of-{who}-logs"
            else:
                assert token == f"Bearer token-of-{who}-arm" and host == ARM
                assert path.startswith(f"/subscriptions/{theirs[who][2]}/")
            assert theirs[other][2] not in path and SUB not in path


def test_the_server_runs_on_its_own(monkeypatch: pytest.MonkeyPatch) -> None:
    """`squero mcp azure --contract a`, as for the other Builtins."""
    ran: list[tuple[Any, ...]] = []
    monkeypatch.setattr(cli, "run_mcp", lambda *a: ran.append(a) or 0)
    assert cli.main(["mcp", "azure", "--contract", "a"]) == 0
    assert ran == [("azure", "a", "stdio", "127.0.0.1", 8765)]


@pytest.mark.parametrize("tools", [None, ["group_list", "monitor_activitylog_list"]])
@pytest.mark.anyio
async def test_a_saved_azure_investigation_replays_with_the_same_tools(
    settings: Settings, tools: list[str] | None, tmp_path: Any
) -> None:
    """Save as Scenario names the Builtin, and its tools when the Contract has fewer.
    Replay offers those tools from a placeholder Contract: no tenant, app or secret."""
    from squero.models import Investigation, TriageReport
    from tests.conftest import REPORT

    c = contract(**({"tools": tools} if tools else {}))
    t = Investigation(
        id="s", contract_id="a", title="t", started=0, status="done", kind="triage",
        input={"status": "firing", "alerts": []}, report=TriageReport(**REPORT),
    )  # fmt: skip
    args = {"resource_group": RG}
    row = {"tool": "azure_monitor_activitylog_list", "args": args, "result": "{}"}
    scenario = yaml.safe_load(evals.scenario_yaml(t, c, [{**row, "is_error": False}], []))
    saved = "azure" if tools is None else {"name": "azure", "tools": tools}
    assert scenario["integrations"] == [saved]
    for own in (TENANT, APP, SUB, SECRET):
        assert own not in str(scenario)
    again = evals.scenario_contract("shop", False, tmp_path, {}, scenario["integrations"])
    block = again.integrations[0]
    assert isinstance(block, contracts.Azure)
    assert {block.tenant, block.client_id, block.subscription} == {
        "0" * 8 + "-0000" * 3 + "-" + "0" * 12
    }
    replay = evals.replay_server(again, settings, scenario["tools"])
    assert set(replay.access) == {f"azure_{name}" for name in tools or azure.TOOLS}
    async with Client(replay.mcp) as client:
        found = await client.call_tool("azure_monitor_activitylog_list", args)
        bad = await client.call_tool(
            "azure_monitor_activitylog_list", {"minutes": "many"}, raise_on_error=False
        )
    assert found.structured_content == {}  # from the recording: Azure is never reached
    assert bad.is_error and "Input validation error" in bad.content[0].text


def test_a_scenario_from_before_the_builtin_says_what_changed(tmp_path: Any) -> None:
    old = {"name": "azure", "vendor": "azure", "tools": {"group_list": "read"}}
    with pytest.raises(Exception, match=NEW_FIELDS):
        evals.scenario_contract("shop", False, tmp_path, {}, [old])


SCENARIOS = Path(__file__).parent.parent / "evals" / "scenarios"


@pytest.mark.anyio
async def test_the_recorded_scenario_replays_through_the_builtins_own_tools(
    settings: Settings, tmp_path: Any
) -> None:
    """Every recorded call is a tool the Contract has, with arguments its schema
    takes, and no recorded answer holds a token or what the Builtin never asks for."""
    scenario = yaml.safe_load((SCENARIOS / "azure-appservice-bad-startup.yaml").read_text())
    (block,) = scenario["integrations"]
    assert block["name"] == "azure" and "vendor" not in block and "env" not in block
    c = evals.scenario_contract("", False, tmp_path, scenario["clusters"], scenario["integrations"])
    replay = evals.replay_server(c, settings, scenario["tools"])
    assert set(scenario["tools"]) <= set(replay.access)
    async with Client(replay.mcp) as client:
        for tool, cases in scenario["tools"].items():
            for case in cases:
                args = CALLS[tool.removeprefix("azure_")] | case["match"]
                found = await client.call_tool(tool, args)
                assert found.structured_content == case["result"], tool
    for never in ("eyJ0", "claims", "httpRequest", "clientIpAddress", "client_secret"):
        assert never not in str(scenario), never
    minute = scenario["expect"]["keywords"][1]
    assert re.fullmatch(r"\d\d:\d\d", minute) and f"T{minute}" in str(scenario["tools"])


def test_a_tool_error_is_the_resource_ids_own() -> None:
    with pytest.raises(ToolError, match="another subscription"):
        azure.resource_path(SUB, SITE.replace(SUB, OTHER_SUB))
