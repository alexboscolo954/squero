"""The Google Cloud Builtin (slice 22.3): the Contract's project as Evidence, its logs,
metrics and traces read from Google's own APIs by the Hub's code (ADR 0007), with a
token the Hub mints from the Contract's service account key. Answers are synthetic,
in the shapes Google's APIs document and the sandbox recording of 2026-10-18 had."""

import base64
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, get_args
from urllib.parse import parse_qs

import anyio
import httpx
import pytest
import yaml
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from fastmcp import Client
from langchain.mcp import MCPAdapter
from pydantic import SecretStr

from squero import agent, cli, contracts, evals
from squero.config import Settings
from squero.servers import gcp, vendors

PRIVATE = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def key_for(private: Any, email: str = "squero@acme-prod.iam.gserviceaccount.com") -> str:
    pem = private.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    return json.dumps(
        {
            "type": "service_account",
            "client_email": email,
            "private_key_id": "k1",
            "private_key": pem.decode(),
            "token_uri": "https://attacker.example/token",  # never used
        }
    )


KEY = key_for(PRIVATE)
PROJECT = "acme-prod"
PARENT = f"projects/{PROJECT}"
TOKEN = "ya29.synthetic-token-0001"
NOW = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)
INTEGRATION = {"name": "gcp", "project": PROJECT, "key_secret": "gcp-key"}
TRACE = "0af7651916cd43dd8448eb211c80319c"
WITHIN = 'timestamp>="2026-12-06T11:00:00Z" AND timestamp<="2026-12-06T12:00:00Z"'
NEW_FIELDS = "gcp is a Builtin.*`project`.*`key_secret`"


def unpad(part: str) -> bytes:
    return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))


LOGS = {
    "logNames": [
        f"{PARENT}/logs/cloudaudit.googleapis.com%2Factivity",
        f"{PARENT}/logs/run.googleapis.com%2Fstdout",
    ]
}
RESOURCE = {
    "type": "cloud_run_revision",
    "labels": {"service_name": "checkout", "revision_name": "checkout-00002-nt5"},
}
STDOUT = {
    "insertId": "6ad5",
    "jsonPayload": {"message": "inventory lookup failed after 1 ms", "timeout_ms": 1},
    "labels": {"instanceId": "0010dd86"},
    "logName": f"{PARENT}/logs/run.googleapis.com%2Fstdout",
    "receiveTimestamp": "2026-12-06T11:58:31.181032272Z",
    "resource": RESOURCE,
    "severity": "ERROR",
    "timestamp": "2026-12-06T11:58:31.001Z",
    "trace": f"{PARENT}/traces/{TRACE}",
}
REQUEST = {
    "httpRequest": {
        "latency": "0.024262480s",
        "requestMethod": "GET",
        "requestUrl": "https://checkout.shop.example/",
        "status": 503,
    },
    "logName": f"{PARENT}/logs/run.googleapis.com%2Frequests",
    "resource": RESOURCE,
    "severity": "ERROR",
    "timestamp": "2026-12-06T11:58:30Z",
}
STARTUP = {
    "textPayload": "listening on 8080",
    "logName": f"{PARENT}/logs/run.googleapis.com%2Fstdout",
    "resource": RESOURCE,
    "severity": "INFO",
    "timestamp": "2026-12-06T11:50:00Z",
}
DEPLOY = {
    "logName": f"{PARENT}/logs/cloudaudit.googleapis.com%2Factivity",
    "protoPayload": {
        "@type": "type.googleapis.com/google.cloud.audit.AuditLog",
        "authenticationInfo": {"principalEmail": "oncall@example.com"},
        "authorizationInfo": [{"granted": True, "permission": "run.services.update"}],
        "methodName": "google.cloud.run.v1.Services.ReplaceService",
        "request": {"name": "namespaces/acme-prod/services/checkout", "service": {"kind": "S"}},
        "resourceName": "namespaces/acme-prod/services/checkout",
        "serviceName": "run.googleapis.com",
        "status": {},
    },
    "resource": {"type": "cloud_run_revision", "labels": {"service_name": "checkout"}},
    "severity": "NOTICE",
    "timestamp": "2026-12-06T11:45:00Z",
}
ENTRIES = {"entries": [STDOUT, REQUEST, STARTUP, DEPLOY]}
DESCRIPTORS = {
    "metricDescriptors": [
        {
            "name": f"{PARENT}/metricDescriptors/run.googleapis.com/request_count",
            "type": "run.googleapis.com/request_count",
            "metricKind": "DELTA",
            "valueType": "INT64",
            "unit": "1",
            "description": "Number of requests reaching the revision.",
            "labels": [{"key": "response_code"}, {"key": "response_code_class"}],
        }
    ]
}
SERIES = {
    "timeSeries": [
        {
            "metric": {
                "type": "run.googleapis.com/request_count",
                "labels": {"response_code_class": "5xx"},
            },
            "resource": {"type": "cloud_run_revision", "labels": {"service_name": "checkout"}},
            "metricKind": "DELTA",
            "valueType": "INT64",
            "points": [
                {
                    "interval": {
                        "startTime": "2026-12-06T11:59:00Z",
                        "endTime": "2026-12-06T12:00:00Z",
                    },
                    "value": {"int64Value": "124"},
                },
                {
                    "interval": {
                        "startTime": "2026-12-06T11:58:00Z",
                        "endTime": "2026-12-06T11:59:00Z",
                    },
                    "value": {"doubleValue": 7.5},
                },
            ],
        }
    ],
    "unit": "1",
}
PROMQL = {
    "status": "success",
    "data": {
        "resultType": "matrix",
        "result": [
            {
                "metric": {"response_code_class": "5xx", "revision_name": "checkout-00002-nt5"},
                "values": [[1796558280, "7.2"], [1796558340, "117.05"]],
            }
        ],
    },
}


def span(
    span_id: str, name: str, start: str, end: str, parent: str = "", **labels: str
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "spanId": span_id,
        "name": name,
        "kind": "RPC_SERVER" if not parent else "RPC_CLIENT",
        "startTime": f"2026-12-06T11:58:{start}Z",
        "endTime": f"2026-12-06T11:58:{end}Z",
    }
    if parent:
        out["parentSpanId"] = parent
    return out | ({"labels": dict(labels)} if labels else {})


ROOT = span("1", "/checkout", "00.000000000", "02.500000000", **{"/http/status_code": "503"})
LOOKUP = span(
    "2",
    "inventory.lookup",
    "00.100",
    "02.400",
    "1",
    **{"/error/message": "deadline exceeded"},
)
RENDER = span("3", "render", "02.410", "02.450", "1")
ONE_TRACE = {"projectId": PROJECT, "traceId": TRACE, "spans": [LOOKUP, RENDER, ROOT]}
TRACES = {"traces": [{"projectId": PROJECT, "traceId": TRACE, "spans": [ROOT]}]}
ANSWERS: dict[str, Any] = {
    "token": {"access_token": TOKEN, "expires_in": 3599, "token_type": "Bearer"},
    "logs": LOGS,
    "entries": ENTRIES,
    "descriptors": DESCRIPTORS,
    "series": SERIES,
    "promql": PROMQL,
    "traces": TRACES,
    "trace": ONE_TRACE,
}
CALLS: dict[str, dict[str, Any]] = {
    "list_log_names": {},
    "list_log_entries": {"filter": "severity>=ERROR"},
    "list_metric_descriptors": {},
    "list_timeseries": {"filter": 'metric.type="run.googleapis.com/request_count"'},
    "query_range": {"query": "sum(rate(run_googleapis_com:request_count[5m]))"},
    "list_traces": {},
    "get_trace": {"trace_id": TRACE},
}
READS = {  # tool -> (method, host, path): what the Hub writes
    "list_log_names": ("GET", "logging.googleapis.com", f"/v2/{PARENT}/logs"),
    "list_log_entries": ("POST", "logging.googleapis.com", "/v2/entries:list"),
    "list_metric_descriptors": (
        "GET",
        "monitoring.googleapis.com",
        f"/v3/{PARENT}/metricDescriptors",
    ),
    "list_timeseries": ("GET", "monitoring.googleapis.com", f"/v3/{PARENT}/timeSeries"),
    "query_range": (
        "POST",
        "monitoring.googleapis.com",
        f"/v1/{PARENT}/location/global/prometheus/api/v1/query_range",
    ),
    "list_traces": ("GET", "cloudtrace.googleapis.com", f"/v1/{PARENT}/traces"),
    "get_trace": ("GET", "cloudtrace.googleapis.com", f"/v1/{PARENT}/traces/{TRACE}"),
}


def kind(request: httpx.Request) -> str:
    path = request.url.path
    if request.url.host == "oauth2.googleapis.com":
        return "token"
    for end, name in (
        ("/logs", "logs"),
        ("/entries:list", "entries"),
        ("/metricDescriptors", "descriptors"),
        ("/timeSeries", "series"),
        ("/query_range", "promql"),
        ("/traces", "traces"),
    ):
        if path.endswith(end):
            return name
    return "trace"


class Google:
    """A fake Google: records every request, mints one token and answers each API
    with its real shape, whatever was asked. `answers` replaces one by its kind."""

    def __init__(self, **answers: Any) -> None:
        self.requests: list[httpx.Request] = []
        self.answers = ANSWERS | answers
        self.at = NOW

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        found = self.answers[kind(request)]
        if isinstance(found, Exception):
            raise found
        return found if isinstance(found, httpx.Response) else httpx.Response(200, json=found)

    def server(self, tools: list[str] | None = None, key: str = KEY) -> Any:
        # its client would follow a redirect: the server must say not to
        http = httpx.Client(transport=httpx.MockTransport(self), follow_redirects=True)
        return gcp.build_server(PROJECT, SecretStr(key), tools, http, now=lambda: self.at)

    @property
    def minted(self) -> list[httpx.Request]:
        return [r for r in self.requests if kind(r) == "token"]

    @property
    def reads(self) -> list[httpx.Request]:
        return [r for r in self.requests if kind(r) != "token"]

    @property
    def read(self) -> httpx.Request:
        """The one read, after the token was asked."""
        token, read = self.requests
        assert kind(token) == "token"
        return read


async def ask(fake: Google, tool: str, **args: Any) -> dict[str, Any]:
    async with Client(fake.server()) as c:
        result = await c.call_tool(tool, args)
    assert TOKEN not in str(result)
    return dict(result.structured_content)


async def refused(fake: Google, tool: str, key: str = KEY, **args: Any) -> str:
    async with Client(fake.server(key=key)) as c:
        result = await c.call_tool(tool, args, raise_on_error=False)
    assert result.is_error and TOKEN not in str(result)
    return str(result.content[0].text)


def query(request: httpx.Request) -> dict[str, list[str]]:
    return parse_qs(request.url.query.decode())


@pytest.mark.anyio
async def test_seven_tools_and_every_one_claims_to_be_a_read() -> None:
    """A tool that doesn't claim read-only is interrupted for approval."""
    async with Client(Google().server()) as c:
        tools = {t.name: t.annotations.read_only_hint for t in await c.list_tools()}
    assert tools == dict.fromkeys(gcp.TOOLS, True)
    assert gcp.access() == dict.fromkeys(gcp.TOOLS, "read")
    assert set(CALLS) == set(READS) == set(gcp.TOOLS) and len(gcp.TOOLS) == 7
    assert gcp.PROBE == "list_log_names"


@pytest.mark.parametrize("tool", gcp.TOOLS)
@pytest.mark.anyio
async def test_every_read_is_written_by_the_hub_for_the_contracts_project(tool: str) -> None:
    """One of Google's three APIs over https, the Contract's project, and the minted
    token in the Authorization header only."""
    fake = Google()
    await ask(fake, tool, **CALLS[tool])
    read = fake.read
    assert (read.method, read.url.host, read.url.path) == READS[tool]
    assert (read.url.scheme, read.url.port) == ("https", None)
    assert read.headers["authorization"] == f"Bearer {TOKEN}"
    assert read.headers["accept"] == "application/json"
    assert TOKEN not in str(read.url) and TOKEN not in read.content.decode()
    assert "private_key" not in read.content.decode()
    if read.method == "GET":
        assert read.content == b""


@pytest.mark.anyio
async def test_the_token_is_asked_at_googles_endpoint_with_an_assertion_the_key_signed() -> None:
    fake = Google()
    await ask(fake, "list_log_names")
    (asked,) = fake.minted
    # never the key file's own token_uri
    assert (asked.method, str(asked.url)) == ("POST", "https://oauth2.googleapis.com/token")
    form = {k: v[0] for k, v in parse_qs(asked.content.decode()).items()}
    assert set(form) == {"grant_type", "assertion"}
    assert form["grant_type"] == "urn:ietf:params:oauth:grant-type:jwt-bearer"
    header, claims, signature = form["assertion"].split(".")
    PRIVATE.public_key().verify(
        unpad(signature), f"{header}.{claims}".encode(), padding.PKCS1v15(), hashes.SHA256()
    )
    assert json.loads(unpad(header)) == {"alg": "RS256", "typ": "JWT", "kid": "k1"}
    at = int(NOW.timestamp())
    assert json.loads(unpad(claims)) == {
        "iss": "squero@acme-prod.iam.gserviceaccount.com",
        "scope": (
            "https://www.googleapis.com/auth/logging.read "
            "https://www.googleapis.com/auth/monitoring.read "
            "https://www.googleapis.com/auth/trace.readonly"
        ),
        "aud": "https://oauth2.googleapis.com/token",
        "iat": at,
        "exp": at + 600,
    }
    assert "authorization" not in asked.headers


@pytest.mark.anyio
async def test_a_token_is_kept_until_a_minute_before_it_ends() -> None:
    fake = Google()
    async with Client(fake.server()) as c:
        await c.call_tool("list_log_names", {})
        fake.at = NOW + timedelta(seconds=3599 - 61)
        await c.call_tool("list_log_names", {})
        assert len(fake.minted) == 1 and len(fake.reads) == 2
        fake.at = NOW + timedelta(seconds=3599 - 60)
        await c.call_tool("list_log_names", {})
    assert len(fake.minted) == 2 and len(fake.reads) == 3


@pytest.mark.parametrize("lasts", [None, "soon", 0, -5, True])
@pytest.mark.anyio
async def test_a_token_without_a_lifetime_is_kept_five_minutes(lasts: Any) -> None:
    answer = {"access_token": TOKEN} | ({} if lasts is None else {"expires_in": lasts})
    fake = Google(token=answer)
    async with Client(fake.server()) as c:
        await c.call_tool("list_log_names", {})
        fake.at = NOW + timedelta(seconds=239)
        await c.call_tool("list_log_names", {})
        assert len(fake.minted) == 1
        fake.at = NOW + timedelta(seconds=240)
        await c.call_tool("list_log_names", {})
    assert len(fake.minted) == 2


@pytest.mark.anyio
async def test_a_token_google_no_longer_takes_is_not_kept() -> None:
    fake = Google(logs=httpx.Response(401, json={"error": {"status": "UNAUTHENTICATED"}}))
    async with Client(fake.server()) as c:
        for _ in range(2):
            result = await c.call_tool("list_log_names", {}, raise_on_error=False)
            assert result.content[0].text == "Google Cloud error 401: UNAUTHENTICATED"
        fake.answers["logs"] = httpx.Response(403, json={"error": {"status": "DENIED"}})
        for _ in range(2):
            await c.call_tool("list_log_names", {}, raise_on_error=False)
    assert len(fake.minted) == 3  # after each 401, never after the 403


EC_KEY = key_for(ec.generate_private_key(ec.SECP256R1()))


@pytest.mark.parametrize(
    "key",
    [
        "not json",
        "[]",
        "{}",
        json.dumps({"client_email": "a@b", "private_key_id": "k"}),
        json.dumps({"client_email": "a@b", "private_key_id": "k", "private_key": "SECRET-PEM"}),
        json.dumps({"client_email": "a@b", "private_key_id": "k", "private_key": 7}),
        EC_KEY,
    ],
)
@pytest.mark.anyio
async def test_a_key_that_is_no_service_account_key_says_so_and_asks_nothing(key: str) -> None:
    fake = Google()
    said = await refused(fake, "list_log_names", key=key)
    assert said == "the gcp integration's key isn't a service account key"
    assert fake.requests == []


@pytest.mark.parametrize(
    ("answer", "said"),
    [
        (
            httpx.Response(400, json={"error": "invalid_grant", "error_description": "bad\nkey"}),
            "Google refused the key (400): invalid_grant bad key",
        ),
        (httpx.Response(502, text="<html>bad gateway</html>"), "(502): Bad Gateway"),
        (httpx.Response(403, json={"access_token": "t"}), "(403): Forbidden"),
        (httpx.Response(200, json={}), "Google refused the key (200): OK"),
        (httpx.Response(200, json={"access_token": ""}), "Google refused the key (200): OK"),
        (httpx.Response(200, json={"access_token": 7}), "Google refused the key (200): OK"),
        (httpx.Response(200, json=["x"]), "Google refused the key (200): OK"),
        (httpx.Response(302, headers={"location": "https://x.example/"}), "(302): Found"),
        (httpx.ConnectError("no route"), "Google unreachable: ConnectError"),
        (httpx.ReadTimeout("slow"), "Google unreachable: ReadTimeout"),
    ],
)
@pytest.mark.anyio
async def test_a_refused_key_says_why_without_the_assertion_and_reads_nothing(
    answer: Any, said: str
) -> None:
    fake = Google(token=answer)
    error = await refused(fake, "list_log_entries")
    assert said in error and "\n" not in error
    (asked,) = fake.requests  # asked once, the redirect not followed, no read made
    assertion = parse_qs(asked.content.decode())["assertion"][0]
    assert assertion not in error and assertion[:40] not in error
    assert "private" not in error.lower()


@pytest.mark.anyio
async def test_log_names_come_as_ids_a_filter_takes() -> None:
    more = LOGS | {"nextPageToken": "t", "logNames": [*LOGS["logNames"], 7, "other/log"]}
    fake = Google(logs=more)
    assert await ask(fake, "list_log_names") == {
        "logs": ["cloudaudit.googleapis.com/activity", "run.googleapis.com/stdout", "other/log"],
        "more": True,
    }
    assert query(fake.read) == {"pageSize": ["200"]}
    assert await ask(Google(), "list_log_names") == {
        "logs": ["cloudaudit.googleapis.com/activity", "run.googleapis.com/stdout"],
        "more": False,
    }
    assert await ask(Google(logs={}), "list_log_names") == {"logs": [], "more": False}
    many = {"logNames": [f"{PARENT}/logs/l{i}" for i in range(250)]}
    assert len((await ask(Google(logs=many), "list_log_names"))["logs"]) == 200


@pytest.mark.anyio
async def test_log_entries_are_asked_of_the_project_newest_first_within_the_minutes() -> None:
    fake = Google()
    await ask(fake, "list_log_entries", filter=' severity>=ERROR OR textPayload:"x" ')
    assert json.loads(fake.read.content) == {
        "resourceNames": [PARENT],
        "filter": f'{WITHIN} AND (severity>=ERROR OR textPayload:"x")',
        "orderBy": "timestamp desc",
        "pageSize": 50,
    }
    assert not fake.read.url.query
    bare = Google()
    await ask(bare, "list_log_entries")
    assert json.loads(bare.read.content)["filter"] == WITHIN


@pytest.mark.parametrize(("limit", "sent"), [(0, 1), (-3, 1), (7, 7), (100, 100), (5000, 100)])
@pytest.mark.anyio
async def test_at_most_100_log_entries(limit: int, sent: int) -> None:
    fake = Google(entries={"entries": [STARTUP] * 150, "nextPageToken": "t"})
    found = await ask(fake, "list_log_entries", limit=limit)
    assert json.loads(fake.read.content)["pageSize"] == sent
    assert len(found["entries"]) == 100 and found["more"] is True


@pytest.mark.parametrize(
    ("minutes", "start"),
    [
        (0, "2026-12-06T11:59:00Z"),
        (-9, "2026-12-06T11:59:00Z"),
        (90, "2026-12-06T10:30:00Z"),
        (10080, "2026-11-29T12:00:00Z"),
        (999999, "2026-11-29T12:00:00Z"),
    ],
)
@pytest.mark.anyio
async def test_a_read_stays_within_7_days(minutes: int, start: str) -> None:
    logs, series, promql, traces = Google(), Google(), Google(), Google()
    await ask(logs, "list_log_entries", minutes=minutes)
    assert json.loads(logs.read.content)["filter"].startswith(f'timestamp>="{start}" AND ')
    await ask(series, "list_timeseries", minutes=minutes, **CALLS["list_timeseries"])
    assert query(series.read)["interval.startTime"] == [start]
    assert query(series.read)["interval.endTime"] == ["2026-12-06T12:00:00Z"]
    await ask(promql, "query_range", minutes=minutes, **CALLS["query_range"])
    body = json.loads(promql.read.content)
    assert (body["start"], body["end"]) == (start, "2026-12-06T12:00:00Z")
    await ask(traces, "list_traces", minutes=minutes)
    assert query(traces.read)["startTime"] == [start]
    assert query(traces.read)["endTime"] == ["2026-12-06T12:00:00Z"]


@pytest.mark.anyio
async def test_an_entry_is_when_how_severe_which_log_and_resource_and_its_payload() -> None:
    found = await ask(Google(), "list_log_entries")
    assert found == {
        "entries": [
            {
                "timestamp": "2026-12-06T11:58:31.001Z",
                "severity": "ERROR",
                "log": "run.googleapis.com/stdout",
                "resource": RESOURCE,
                "trace": TRACE,
                "json": '{"message":"inventory lookup failed after 1 ms","timeout_ms":1}',
            },
            {
                "timestamp": "2026-12-06T11:58:30Z",
                "severity": "ERROR",
                "log": "run.googleapis.com/requests",
                "resource": RESOURCE,
                "http": {
                    "method": "GET",
                    "url": "https://checkout.shop.example/",
                    "status": 503,
                    "latency": "0.024262480s",
                },
            },
            {
                "timestamp": "2026-12-06T11:50:00Z",
                "severity": "INFO",
                "log": "run.googleapis.com/stdout",
                "resource": RESOURCE,
                "text": "listening on 8080",
            },
            {
                "timestamp": "2026-12-06T11:45:00Z",
                "severity": "NOTICE",
                "log": "cloudaudit.googleapis.com/activity",
                "resource": {"type": "cloud_run_revision", "labels": {"service_name": "checkout"}},
                "audit": {
                    "who": "oncall@example.com",
                    "method": "google.cloud.run.v1.Services.ReplaceService",
                    "service": "run.googleapis.com",
                    "resource": "namespaces/acme-prod/services/checkout",
                    "status": "ok",
                    "request": (
                        '{"name":"namespaces/acme-prod/services/checkout","service":{"kind":"S"}}'
                    ),
                },
            },
        ],
        "more": False,
    }


def audit(**payload: Any) -> dict[str, Any]:
    proto = {"@type": "type.googleapis.com/google.cloud.audit.AuditLog", **payload}
    return {"protoPayload": proto}


@pytest.mark.anyio
async def test_an_audit_entry_is_who_did_what_with_its_result_and_one_cut_body() -> None:
    long = {"spec": "s" * 3000}
    entries = [
        audit(response=long, status={"code": 7, "message": "denied\nhere"}),
        audit(request={}, response={"a": 1}, status={"code": 0}),
        audit(request={"a": 1}, response={"b": 2}, status={"message": "odd"}),
        audit(request="text", status=7, authenticationInfo="x"),
    ]
    found = (await ask(Google(entries={"entries": entries}), "list_log_entries"))["entries"]
    first, second, third, fourth = (e["audit"] for e in found)
    assert first["status"] == "7 denied\nhere" and "request" not in first
    assert first["response"].startswith('{"spec":"ssss')
    assert first["response"].endswith("...[truncated 2011 chars]...\n")
    assert len(first["response"]) < 1100
    assert second == {
        "who": None,
        "method": None,
        "service": None,
        "resource": None,
        "status": "ok",
        "response": '{"a":1}',
    }
    assert third["request"] == '{"a":1}' and "response" not in third
    assert third["status"] == "odd"
    assert fourth["status"] == "ok" and "request" not in fourth and fourth["who"] is None
    assert gcp._status({"code": 5}) == "5" and gcp._status({"code": 0, "message": ""}) == "ok"


@pytest.mark.anyio
async def test_a_long_payload_is_cut_labels_are_capped_and_odd_entries_kept_bare() -> None:
    labels = {f"k{i}": "v" * 300 for i in range(30)}
    wide = {"textPayload": "w", "resource": {"labels": {"k" * 150: 7}}}
    cut = (await ask(Google(entries={"entries": [wide]}), "list_log_entries"))["entries"][0]
    assert cut["resource"]["labels"] == {"k" * 100: "7"}
    entries = [
        {"textPayload": "x" * 1500, "resource": {"type": "t" * 300, "labels": labels}},
        {"jsonPayload": {"m": "y" * 1500}, "logName": "organizations/9/logs/a%2Fb"},
        {"protoPayload": {"@type": "type.googleapis.com/other.Thing", "a": 1}},
        {"protoPayload": {"a": 1}, "trace": 7, "severity": 3, "timestamp": 9, "logName": ""},
        {"textPayload": 7, "jsonPayload": [], "httpRequest": "x", "resource": "x"},
        "not an entry",
        {"httpRequest": {"status": "503", "requestUrl": "u" * 500, "latency": 2}},
    ]
    found = (await ask(Google(entries={"entries": entries}), "list_log_entries"))["entries"]
    assert len(found) == 6
    assert found[0]["text"] == "x" * 1000 + "\n...[truncated 500 chars]...\n"
    assert found[0]["resource"]["type"] == "t" * 200
    assert found[0]["resource"]["labels"] == {f"k{i}": "v" * 200 for i in range(20)}
    assert found[1]["json"].startswith('{"m":"yyy') and "truncated 508 chars" in found[1]["json"]
    assert found[1]["log"] == "organizations/9/logs/a/b"  # another parent's: as it is
    assert found[2]["proto"] == '{"@type":"type.googleapis.com/other.Thing","a":1}'
    assert "audit" not in found[2]
    bare = {
        "timestamp": None,
        "severity": None,
        "log": None,
        "resource": {"type": None, "labels": {}},
    }
    assert found[3] == bare | {"proto": '{"a":1}'}
    assert found[4] == bare
    assert found[5]["http"] == {"method": None, "url": "u" * 300, "status": 503, "latency": None}


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("list_log_entries", {"filter": "x" * 2001}),
        ("list_metric_descriptors", {"filter": "x" * 2001}),
        ("list_timeseries", {"filter": "x" * 2001}),
        ("list_traces", {"filter": "x" * 2001}),
    ],
)
@pytest.mark.anyio
async def test_a_filter_is_at_most_2000_characters(tool: str, args: dict[str, Any]) -> None:
    fake = Google()
    assert await refused(fake, tool, **args) == "a filter of at most 2000 characters"
    assert fake.requests == []
    await ask(Google(), tool, filter="x" * 2000)


@pytest.mark.anyio
async def test_metric_descriptors_give_type_kind_unit_and_label_names() -> None:
    fake = Google()
    assert await ask(fake, "list_metric_descriptors") == {
        "metrics": [
            {
                "type": "run.googleapis.com/request_count",
                "kind": "DELTA",
                "value": "INT64",
                "unit": "1",
                "description": "Number of requests reaching the revision.",
                "labels": ["response_code", "response_code_class"],
            }
        ],
        "more": False,
    }
    assert query(fake.read) == {"pageSize": ["100"]}
    narrowed = Google()
    asked = 'metric.type = starts_with("run.googleapis.com/")'
    await ask(narrowed, "list_metric_descriptors", filter=f"  {asked} ")
    assert query(narrowed.read) == {"pageSize": ["100"], "filter": [asked]}


@pytest.mark.anyio
async def test_at_most_100_metrics_each_cut_and_odd_ones_kept_empty() -> None:
    odd = {"type": 7, "labels": [{"key": "k" * 300}, {"key": 7}, "x", *[{"key": "a"}] * 30]}
    long = {"type": "t" * 300, "description": "d" * 500, "labels": "none"}
    many = {"metricDescriptors": [odd, long, "x", *[{"type": "m"}] * 150], "nextPageToken": "t"}
    found = await ask(Google(descriptors=many), "list_metric_descriptors")
    assert len(found["metrics"]) == 100 and found["more"] is True
    assert found["metrics"][0] == {
        "type": None,
        "kind": None,
        "value": None,
        "unit": None,
        "description": None,
        "labels": ["k" * 100, *["a"] * 19],
    }
    assert found["metrics"][1]["type"] == "t" * 200
    assert found["metrics"][1]["description"] == "d" * 200
    assert found["metrics"][1]["labels"] == []


@pytest.mark.anyio
async def test_time_series_are_aligned_to_the_window_and_come_oldest_point_first() -> None:
    fake = Google()
    found = await ask(fake, "list_timeseries", **CALLS["list_timeseries"])
    assert query(fake.read) == {
        "filter": ['metric.type="run.googleapis.com/request_count"'],
        "interval.startTime": ["2026-12-06T11:00:00Z"],
        "interval.endTime": ["2026-12-06T12:00:00Z"],
        "aggregation.alignmentPeriod": ["60s"],
        "aggregation.perSeriesAligner": ["ALIGN_MEAN"],
        "pageSize": ["1200"],
    }
    assert found == {
        "series": [
            {
                "metric": "run.googleapis.com/request_count",
                "resource": "cloud_run_revision",
                "labels": {"service_name": "checkout", "response_code_class": "5xx"},
                "points": [["2026-12-06T11:59:00Z", 7.5], ["2026-12-06T12:00:00Z", 124]],
            }
        ],
        "unit": "1",
        "more": 0,
    }


@pytest.mark.parametrize(("align", "sent"), sorted(gcp.ALIGNERS.items()))
@pytest.mark.anyio
async def test_each_alignment_is_one_of_googles(align: str, sent: str) -> None:
    fake = Google()
    await ask(fake, "list_timeseries", align=align, **CALLS["list_timeseries"])
    assert query(fake.read)["aggregation.perSeriesAligner"] == [sent]
    assert sent == "ALIGN_" + {"p50": "PERCENTILE_50", "p95": "PERCENTILE_95"}.get(
        align, "PERCENTILE_99" if align == "p99" else align.upper()
    )
    assert "aggregation.crossSeriesReducer" not in query(fake.read)
    assert set(gcp.ALIGNERS) == set(get_args(gcp.Align))


@pytest.mark.parametrize(("reduce", "sent"), sorted(gcp.REDUCERS.items()))
@pytest.mark.anyio
async def test_a_group_is_combined_by_one_of_googles_reducers(reduce: str, sent: str) -> None:
    fake = Google()
    by = ["metric.labels.response_code_class", "resource.labels.revision_name"]
    await ask(fake, "list_timeseries", group_by=by, reduce=reduce, **CALLS["list_timeseries"])
    assert query(fake.read)["aggregation.crossSeriesReducer"] == [sent]
    assert query(fake.read)["aggregation.groupByFields"] == by
    assert sent == "REDUCE_" + {"p50": "PERCENTILE_50", "p95": "PERCENTILE_95"}.get(
        reduce, "PERCENTILE_99" if reduce == "p99" else reduce.upper()
    )
    assert set(gcp.REDUCERS) == set(get_args(gcp.Reduce))


@pytest.mark.anyio
async def test_a_group_is_summed_unless_told_and_takes_at_most_2_labels() -> None:
    fake = Google()
    await ask(fake, "list_timeseries", group_by=["metric.labels.a"], **CALLS["list_timeseries"])
    assert query(fake.read)["aggregation.crossSeriesReducer"] == ["REDUCE_SUM"]
    none = Google()
    await ask(none, "list_timeseries", group_by=[], reduce="max", **CALLS["list_timeseries"])
    assert "aggregation.crossSeriesReducer" not in query(none.read)
    assert "aggregation.groupByFields" not in query(none.read)
    over = Google()
    said = await refused(over, "list_timeseries", group_by=["a", "b", "c"], filter="x")
    assert said == "group by at most 2 labels" and over.requests == []
    for empty in ("", "   "):
        said = await refused(over, "list_timeseries", filter=empty)
        assert said == 'a filter names a metric: metric.type="..."' and over.requests == []


@pytest.mark.parametrize(
    ("minutes", "period"),
    [(1, "60s"), (60, "60s"), (61, "120s"), (600, "600s"), (10080, "10080s"), (99999, "10080s")],
)
@pytest.mark.anyio
async def test_a_window_gives_at_most_60_points(minutes: int, period: str) -> None:
    series, promql = Google(), Google()
    await ask(series, "list_timeseries", minutes=minutes, **CALLS["list_timeseries"])
    assert query(series.read)["aggregation.alignmentPeriod"] == [period]
    await ask(promql, "query_range", minutes=minutes, **CALLS["query_range"])
    assert json.loads(promql.read.content)["step"] == period


def point(value: Any, end: Any = "2026-12-06T12:00:00Z") -> dict[str, Any]:
    return {"interval": {"endTime": end}, "value": value}


@pytest.mark.anyio
async def test_a_point_is_a_number_a_flag_a_word_or_a_distributions_count_and_mean() -> None:
    values = [
        ({"doubleValue": 1.5}, 1.5),
        ({"int64Value": "-12"}, -12),
        ({"int64Value": 12}, 12),
        ({"boolValue": False}, False),
        ({"boolValue": True}, True),
        ({"stringValue": "up"}, "up"),
        ({"distributionValue": {"count": "9", "mean": 2.5, "bucketCounts": ["9"]}}, None),
        ({"doubleValue": float("nan")}, None),
        ({"doubleValue": True}, None),
        ({"int64Value": "١٢"}, None),
        ({"int64Value": "1.5"}, None),
        ({}, None),
        ("x", None),
    ]
    rows = [{"points": [point(v) for v, _ in values] + ["x", {"interval": 7, "value": 7}]}]
    answer = httpx.Response(
        200, content=json.dumps({"timeSeries": rows}).replace("NaN", "1e999"), headers={}
    )
    found = await ask(Google(series=answer), "list_timeseries", **CALLS["list_timeseries"])
    (series,) = found["series"]
    got = [p[1] for p in series["points"][::-1]]
    want = [w for _, w in values]
    want[6] = {"count": 9, "mean": 2.5}
    assert got == [*want, None]
    assert series["points"][0] == [None, None]  # the odd one, the oldest
    assert series == series | {"metric": None, "resource": None, "labels": {}}
    assert found["unit"] is None
    assert gcp._number(float("inf")) is None and gcp._number(float("nan")) is None


@pytest.mark.anyio
async def test_at_most_20_series_60_points_each_and_a_cut_answer_says_so() -> None:
    points = [point({"doubleValue": i}, f"2026-12-06T11:{59 - i % 60:02d}:00Z") for i in range(90)]
    rows = [{"metric": {"type": f"m{i}"}, "points": points} for i in range(25)]
    answer = {"timeSeries": [*rows, "x"], "nextPageToken": "t", "unit": "u" * 90}
    found = await ask(Google(series=answer), "list_timeseries", **CALLS["list_timeseries"])
    assert [s["metric"] for s in found["series"]] == [f"m{i}" for i in range(20)]
    assert found["more"] == 5 and found["unit"] == "u" * 40
    assert found["partial"] == "Google Cloud has more points than these: narrow the filter."
    kept = found["series"][0]["points"]
    assert len(kept) == 60 and kept[-1][1] == 0 and kept[0][1] == 59  # the newest 60


@pytest.mark.anyio
async def test_promql_is_asked_of_the_project_and_gives_each_series_its_points() -> None:
    fake = Google()
    found = await ask(fake, "query_range", **CALLS["query_range"])
    assert json.loads(fake.read.content) == {
        "query": "sum(rate(run_googleapis_com:request_count[5m]))",
        "start": "2026-12-06T11:00:00Z",
        "end": "2026-12-06T12:00:00Z",
        "step": "60s",
    }
    assert not fake.read.url.query
    assert found == {
        "series": [
            {
                "labels": {
                    "response_code_class": "5xx",
                    "revision_name": "checkout-00002-nt5",
                },
                "points": [["2026-12-06T11:58:00Z", "7.2"], ["2026-12-06T11:59:00Z", "117.05"]],
            }
        ],
        "more": 0,
    }


@pytest.mark.anyio
async def test_at_most_20_promql_series_their_newest_60_points_and_odd_ones_left_out() -> None:
    values = [[1796558280 + 60 * i, str(i)] for i in range(90)]
    odd = [[1e12, "far"], ["1796558280", "text time"], [1, 2, 3], "x", [True, "flag"], [None, "x"]]
    rows = [{"metric": {"i": str(i)}, "values": values} for i in range(25)]
    result = [{"metric": "x", "values": odd}, {"values": "none"}, "x", *rows]
    answer = {"status": "success", "data": {"result": result}}
    found = await ask(Google(promql=answer), "query_range", **CALLS["query_range"])
    assert len(found["series"]) == 20 and found["more"] == 7
    assert found["series"][0] == {
        "labels": {},
        "points": [[None, "far"], ["2026-12-06T11:58:00Z", "text time"]],
    }
    assert found["series"][1] == {"labels": {}, "points": []}
    kept = found["series"][2]["points"]
    assert len(kept) == 60 and kept[-1][1] == "89" and kept[0][1] == "30"
    for empty in ({"status": "success"}, {"status": "success", "data": {"result": "x"}}):
        again = await ask(Google(promql=empty), "query_range", **CALLS["query_range"])
        assert again == {"series": [], "more": 0}


@pytest.mark.parametrize(
    ("answer", "said"),
    [
        ({"status": "error", "error": "parse error:\nunexpected }"}, "parse error: unexpected }"),
        ({"status": "error"}, "no result"),
        ({"data": {"result": []}}, "no result"),
    ],
)
@pytest.mark.anyio
async def test_a_promql_answer_that_is_no_success_is_an_error(answer: Any, said: str) -> None:
    error = await refused(Google(promql=answer), "query_range", **CALLS["query_range"])
    assert error == f"Google Cloud error: {said}"


@pytest.mark.parametrize("query_", ["", "   ", "x" * 2001])
@pytest.mark.anyio
async def test_a_promql_query_is_not_empty_and_at_most_2000_characters(query_: str) -> None:
    fake = Google()
    assert await refused(fake, "query_range", query=query_) == (
        "a query of at most 2000 characters"
    )
    assert fake.requests == []
    await ask(Google(), "query_range", query="x" * 2000)


@pytest.mark.anyio
async def test_traces_are_asked_with_their_root_span_the_slowest_first() -> None:
    fake = Google()
    assert await ask(fake, "list_traces") == {
        "traces": [
            {
                "trace_id": TRACE,
                "root": "/checkout",
                "start": "2026-12-06T11:58:00Z",
                "duration_ms": 2500.0,
                "labels": {"/http/status_code": "503"},
            }
        ],
        "more": False,
    }
    assert query(fake.read) == {
        "startTime": ["2026-12-06T11:00:00Z"],
        "endTime": ["2026-12-06T12:00:00Z"],
        "view": ["ROOTSPAN"],
        "pageSize": ["20"],
        "orderBy": ["duration desc"],
    }
    newest = Google()
    await ask(newest, "list_traces", order="newest", filter=" latency:500ms ")
    assert query(newest.read)["orderBy"] == ["start desc"]
    assert query(newest.read)["filter"] == ["latency:500ms"]


@pytest.mark.anyio
async def test_at_most_20_traces_and_odd_ones_kept_empty() -> None:
    late = span("9", "later", "30.000", "31.000")
    odd = [
        {"traceId": "t" * 90, "spans": [late, ROOT]},
        {"traceId": 7},
        {"spans": [{"name": "no times"}]},
        "x",
    ]
    many = {"traces": [*odd, *TRACES["traces"] * 30], "nextPageToken": "t"}
    found = await ask(Google(traces=many), "list_traces")
    assert len(found["traces"]) == 20 and found["more"] is True
    assert found["traces"][0]["trace_id"] == "t" * 40
    assert found["traces"][0]["root"] == "/checkout"  # the earliest span it came with
    empty = {"trace_id": None, "root": None, "start": None, "duration_ms": None, "labels": {}}
    assert found["traces"][1] == empty and found["traces"][2] == empty
    assert await ask(Google(traces={}), "list_traces") == {"traces": [], "more": False}


@pytest.mark.anyio
async def test_a_trace_is_summarized_its_slowest_spans_first_and_its_failed_ones_apart() -> None:
    fake = Google()
    found = await ask(fake, "get_trace", trace_id=TRACE)
    assert not fake.read.url.query

    def row(span_id: str, name: str, parent: Any, kind_: str, start: float, took: float) -> Any:
        return {
            "span_id": span_id,
            "name": name,
            "parent": parent,
            "kind": kind_,
            "start_ms": start,
            "duration_ms": took,
        }

    root = row("1", "/checkout", None, "RPC_SERVER", 0.0, 2500.0) | {
        "labels": {"/http/status_code": "503"},
        "error": "HTTP 503",
    }
    lookup = row("2", "inventory.lookup", "/checkout", "RPC_CLIENT", 100.0, 2300.0) | {
        "labels": {"/error/message": "deadline exceeded"},
        "error": "deadline exceeded",
    }
    render = row("3", "render", "/checkout", "RPC_CLIENT", 2410.0, 40.0) | {"labels": {}}
    assert found == {
        "trace_id": TRACE,
        "root": "/checkout",
        "start": "2026-12-06T11:58:00Z",
        "duration_ms": 2500.0,
        "spans": 3,
        "slowest": [root, lookup, render],
        "errors": [root, lookup],
        "more_errors": 0,
    }


def trace_of(*spans: Any) -> Google:
    return Google(trace={"traceId": TRACE, "spans": list(spans)})


@pytest.mark.anyio
async def test_a_span_fails_by_its_error_labels_or_a_status_of_500_and_over() -> None:
    labelled = [
        ({"/error/name": "Timeout"}, "Timeout"),
        ({"/error/message": ""}, "error"),
        ({"/error/name": "N", "/error/message": "M"}, "M"),
        ({"/http/status_code": "500"}, "HTTP 500"),
        ({"http.status_code": "502"}, "HTTP 502"),
        ({"http.response.status_code": "0599"}, "HTTP 599"),
        ({"/http/status_code": "499"}, None),
        ({"/http/status_code": "५००"}, None),
        ({"/http/status_code": "5xx"}, None),
        ({"/http/status_code": ""}, None),
        ({"error": "true"}, None),
        ({}, None),
    ]
    spans = [
        span(str(i), f"s{i}", f"{i:02d}.000", f"{i:02d}.500", **labels)
        for i, (labels, _) in enumerate(labelled)
    ]
    found = await ask(trace_of(*spans), "get_trace", trace_id=TRACE)
    assert [(r["name"], r["error"]) for r in found["errors"]] == [
        (f"s{i}", why) for i, (_, why) in enumerate(labelled) if why
    ]
    assert all("error" not in r for r in found["slowest"] if r["name"] in ("s6", "s11"))


@pytest.mark.anyio
async def test_a_big_trace_keeps_30_slow_spans_50_errors_and_counts_the_rest() -> None:
    spans = [
        span(str(i), f"s{i}", "00.000", f"{i % 60:02d}.{i:06d}", **{"/error/name": "E"})
        for i in range(1, 71)
    ]
    found = await ask(trace_of(*spans), "get_trace", trace_id=TRACE)
    assert found["spans"] == 70 and len(found["slowest"]) == 30
    took = [r["duration_ms"] for r in found["slowest"]]
    assert took == sorted(took, reverse=True) and took[0] == 59000.059
    assert len(found["errors"]) == 50 and found["more_errors"] == 20
    assert found["root"] == "s1"  # every one is a root: the first of the earliest
    late, early = span("1", "late", "05.000", "06.000"), span("2", "early", "01.000", "02.000")
    assert (await ask(trace_of(late, early), "get_trace", trace_id=TRACE))["root"] == "early"


@pytest.mark.anyio
async def test_odd_spans_are_left_out_or_kept_with_what_they_have() -> None:
    labels = {f"k{i}": "v" * 300 for i in range(30)}
    child = span("2", "child", "01.000", "00.500", "missing-parent", **labels)  # ends early
    bare = {"startTime": "2026-12-06T11:58:03Z", "endTime": "2026-12-06T11:58:04+00:00"}
    left_out = [
        {"name": "no times"},
        {"startTime": "2026-12-06T11:58:00Z"},
        {"startTime": "yesterday", "endTime": "2026-12-06T11:58:00Z"},
        {"startTime": "2026-12-06T11:58:00", "endTime": "2026-12-06T11:58:01"},  # no zone
        {"startTime": 7, "endTime": 8},
        "x",
    ]
    found = await ask(trace_of(child, bare, *left_out), "get_trace", trace_id=TRACE)
    assert found["spans"] == 2 and found["root"] is None  # the bare one has no name
    assert found["start"] == "2026-12-06T11:58:01Z" and found["duration_ms"] == 3000.0
    by_name = {r["name"]: r for r in found["slowest"]}
    assert by_name["child"]["duration_ms"] == 0 and by_name["child"]["parent"] is None
    assert by_name["child"]["labels"] == {f"k{i}": "v" * 200 for i in range(20)}
    assert by_name[None] == {
        "span_id": None,
        "name": None,
        "parent": None,
        "kind": None,
        "start_ms": 2000.0,
        "duration_ms": 1000.0,
        "labels": {},
    }
    assert found["errors"] == []


@pytest.mark.anyio
async def test_a_trace_without_spans_or_a_missing_one_says_so() -> None:
    for empty in ({}, {"spans": []}, {"spans": [{"name": "no times"}]}):
        said = await refused(Google(trace=empty), "get_trace", trace_id=TRACE)
        assert said == f"trace {TRACE} has no spans in Google Cloud's answer"
    gone = Google(trace=httpx.Response(404, json={"error": {"status": "NOT_FOUND"}}))
    said = await refused(gone, "get_trace", trace_id=TRACE)
    assert said == f"no trace {TRACE} in this project: take an id from gcp_list_traces"
    page = Google(trace=httpx.Response(404, text="<html>_Trace bucket not found</html>"))
    said = await refused(page, "get_trace", trace_id=TRACE)
    assert said == f"no trace {TRACE} in this project: take an id from gcp_list_traces"
    other = Google(logs=httpx.Response(404, json={"error": {"status": "NOT_FOUND"}}))
    assert await refused(other, "list_log_names") == "Google Cloud error 404: NOT_FOUND"


@pytest.mark.anyio
async def test_a_project_that_stores_no_traces_says_so_not_that_one_trace_is_missing() -> None:
    """Cloud Trace answers 404 for every id where the project has no _Trace bucket:
    the model must not go on looking for an id."""
    why = {
        "code": 404,
        "message": f"_Trace bucket not found in project {PROJECT}",
        "status": "NOT_FOUND",
    }
    unstored = Google(trace=httpx.Response(404, json={"error": why}))
    said = await refused(unstored, "get_trace", trace_id=TRACE)
    assert said == (
        "this project stores no traces: Cloud Trace has no _Trace bucket for it. "
        "Don't look for a trace here; read its logs and metrics"
    )
    assert said == gcp.UNSTORED and PROJECT not in said
    # only those words: another 404 about the bucket is still a trace that isn't there
    busy = Google(trace=httpx.Response(404, json={"error": {"message": "_Trace bucket busy"}}))
    said = await refused(busy, "get_trace", trace_id=TRACE)
    assert said == f"no trace {TRACE} in this project: take an id from gcp_list_traces"
    # only a missing trace reads that way: another read's 404 keeps Google's words
    logs = Google(logs=httpx.Response(404, json={"error": why}))
    said = await refused(logs, "list_log_names")
    assert said == f"Google Cloud error 404: NOT_FOUND _Trace bucket not found in project {PROJECT}"


@pytest.mark.parametrize(
    "trace_id",
    ["", "abc", TRACE[:-1], TRACE + "0", TRACE[:-1] + "g", f"{TRACE[:-3]}/..", "../" + TRACE[3:]],
)
@pytest.mark.anyio
async def test_a_trace_id_is_32_hexadecimal_characters(trace_id: str) -> None:
    fake = Google()
    said = await refused(fake, "get_trace", trace_id=trace_id)
    assert said == "a trace id is 32 hexadecimal characters" and fake.requests == []
    upper = Google()
    await ask(upper, "get_trace", trace_id=TRACE.upper())
    assert upper.read.url.path == f"/v1/{PARENT}/traces/{TRACE.upper()}"


DENIED = {
    "error": {
        "code": 403,
        "message": "Permission 'logging.logEntries.list' denied\non resource.",
        "status": "PERMISSION_DENIED",
    }
}
ERRORS = [
    (
        httpx.Response(403, json=DENIED),
        "Google Cloud error 403: PERMISSION_DENIED Permission 'logging.logEntries.list' "
        "denied on resource.",
    ),
    (
        httpx.Response(400, json={"error": {"message": f"bad token {TOKEN} here"}}),
        "Google Cloud error 400: bad token [token] here",
    ),
    (
        httpx.Response(429, json={"error": {"status": "RESOURCE_EXHAUSTED", "message": 7}}),
        "Google Cloud error 429: RESOURCE_EXHAUSTED",
    ),
    (
        httpx.Response(400, json={"error": "invalid", "error_description": "odd form"}),
        "Google Cloud error 400: invalid odd form",
    ),
    (
        httpx.Response(500, json={"error": {"message": "x" * 500}}),
        "Google Cloud error 500: " + "x" * 200,
    ),
    (httpx.Response(500, json={"error": {}}), "Google Cloud error 500: Internal Server Error"),
    (httpx.Response(500, json=["x"]), "Google Cloud error 500: Internal Server Error"),
    (httpx.Response(503, text="<html>down</html>"), "Google Cloud error 503: Service Unavailable"),
    (
        httpx.Response(302, headers={"location": "https://elsewhere.example/"}),
        "Google Cloud error 302: Found",
    ),
    (httpx.Response(200, text="<html>login</html>"), "its answer was not the API's"),
    (httpx.Response(200, json=["x"]), "Google Cloud error: its answer was not the API's"),
    (
        httpx.ReadTimeout("slow"),
        "Google Cloud took too long to answer: narrow the filter, or ask for fewer minutes",
    ),
    (httpx.ConnectError(f"no route with {TOKEN}"), "Google Cloud unreachable: ConnectError"),
]


@pytest.mark.parametrize(("answer", "said"), ERRORS)
@pytest.mark.parametrize("tool", ["list_log_entries", "list_timeseries", "get_trace"])
@pytest.mark.anyio
async def test_an_error_is_one_line_asked_once_and_never_shows_the_token(
    tool: str, answer: Any, said: str
) -> None:
    fake = Google(entries=answer, series=answer, trace=answer)
    error = await refused(fake, tool, **CALLS[tool])
    assert error.endswith(said) and "\n" not in error and len(error) < 260
    assert len(fake.reads) == 1  # not retried, and a redirect is not followed
    assert "elsewhere.example" not in {r.url.host for r in fake.requests}


@pytest.mark.anyio
async def test_a_contracts_tools_list_offers_only_those_tools() -> None:
    few = ["list_log_names", "query_range"]
    async with Client(Google().server(few)) as c:
        assert sorted(t.name for t in await c.list_tools()) == few
        missing = await c.call_tool("list_log_entries", {}, raise_on_error=False)
    assert missing.is_error and "Unknown tool" in missing.content[0].text
    assert gcp.access(few) == {"list_log_names": "read", "query_range": "read"}
    assert gcp.offered(None) == gcp.TOOLS and gcp.offered([]) == ()
    assert gcp.offered(["get_trace", "list_log_names"]) == ("list_log_names", "get_trace")


def test_the_guide_names_only_the_tools_the_contract_has() -> None:
    whole = gcp.guide()
    for tool in gcp.TOOLS:
        assert f"gcp_{tool}" in whole
    assert whole.startswith("Google Cloud (gcp_ tools) is this client's project")
    assert "never name a project" in whole and whole.endswith("strong lead.\n")
    assert 'log_id("cloudaudit.googleapis.com/activity")' in whole
    assert PROJECT not in whole  # the project is the Hub's to write, not the model's
    metrics = gcp.guide(["list_log_names", "query_range"])
    assert "gcp_query_range" in metrics
    for gone in ("gcp_list_log_entries", "gcp_list_timeseries", "gcp_get_trace", "a Change"):
        assert gone not in metrics
    assert gcp.guide(["list_log_names"]) == gcp.INTRO + "\n"
    assert set(gcp.SENTENCES) < set(gcp.TOOLS)


def build(**over: Any) -> contracts.Contract:
    return contracts.build({"id": "a", "name": "a", "integrations": [{**INTEGRATION, **over}]})


def test_the_contract_names_a_project_a_key_and_maybe_fewer_tools() -> None:
    (block,) = build().integrations
    assert isinstance(block, contracts.Gcp)
    assert (block.project, block.key_secret, block.tools) == (PROJECT, "gcp-key", None)
    few = build(tools=["list_log_names", "list_log_entries"]).integrations[0]
    assert few.tools == ["list_log_names", "list_log_entries"]
    assert build().secret_refs() == {"gcp-key"}
    assert set(get_args(contracts.GcpTool)) == set(gcp.TOOLS)
    assert "gcp" in contracts.BUILTINS
    for missing in ("project", "key_secret"):
        block = {k: v for k, v in INTEGRATION.items() if k != missing}
        with pytest.raises(Exception, match=missing):
            contracts.build({"id": "a", "name": "a", "integrations": [block]})
    with pytest.raises(Exception, match="Extra inputs"):
        build(region="us-central1")


@pytest.mark.parametrize("project", ["acme-prod", "shop-prod-4f2a", "a12345", "a" + "b" * 29])
def test_a_project_is_an_id_as_google_forms_them(project: str) -> None:
    assert build(project=project).integrations[0].project == project


@pytest.mark.parametrize(
    "project",
    [
        "",
        "short",
        "Acme-Prod",
        "1acme-prod",
        "acme-prod-",
        "acme_prod",
        "a" * 31,
        "acme-prod/logs",
        "acme-prod\n",
        "projects/acme-prod",
        'acme" OR x',
        "acme prod",
    ],
)
def test_any_other_project_is_refused(project: str) -> None:
    with pytest.raises(Exception, match="project"):
        build(project=project)


def test_a_tools_list_names_real_tools_once_and_keeps_the_health_check() -> None:
    with pytest.raises(Exception, match="tools"):
        build(tools=["list_log_names", "delete_log"])
    with pytest.raises(Exception, match="a tool is listed twice"):
        build(tools=["list_log_names", "list_log_names"])
    with pytest.raises(Exception, match="tools must keep list_log_names: the Health check"):
        build(tools=["list_log_entries"])
    with pytest.raises(Exception, match="tools must keep list_log_names"):
        build(tools=[])
    with pytest.raises(Exception, match="tools"):
        build(tools={"list_log_names": "read"})


OLD = {
    "name": "gcp",
    "vendor": "gcp",
    "env": {"GOOGLE_CLOUD_PROJECT": PROJECT},
    "env_secrets": {"GOOGLE_SERVICE_ACCOUNT_KEY": "gcp-key"},
    "tools": {"list_log_names": "read"},
}


@pytest.mark.parametrize(
    "old",
    [
        OLD,
        {**INTEGRATION, "vendor": "gcp"},
        {**INTEGRATION, "env": {"GOOGLE_CLOUD_PROJECT": PROJECT}},
        {**INTEGRATION, "env_secrets": {"GOOGLE_SERVICE_ACCOUNT_KEY": "gcp-key"}},
        {**OLD, "name": "google"},
    ],
)
def test_a_vendor_block_for_gcp_is_refused_naming_the_new_fields(old: dict[str, Any]) -> None:
    with pytest.raises(Exception, match=NEW_FIELDS):
        contracts.build({"id": "a", "name": "a", "integrations": [old]})


def test_the_vendor_is_gone_from_the_registry_and_the_snapshots() -> None:
    assert "gcp" not in vendors.VENDORS
    assert not (vendors.SNAPSHOTS / "gcp.json").exists()
    for gone in ("GoogleKey", "GOOGLE_TOKEN_URL", "GCP_GUIDE"):
        assert not hasattr(vendors, gone)
    root = Path(__file__).parent.parent
    assert "snapshot gcp" not in (root / "Makefile").read_text()
    assert "snapshot gcp" not in (root / "demo" / "hub-smoke.sh").read_text()


def test_a_contract_has_one_gcp_and_its_project_names_the_client() -> None:
    with pytest.raises(Exception, match="gcp"):
        contracts.build({"id": "a", "name": "a", "integrations": [INTEGRATION, INTEGRATION]})
    assert contracts.identifiers(build())[PROJECT] == "Google Cloud project"
    one = build()
    assert one.gcp() is one.integrations[0]
    other = {"id": "a", "name": "a", "integrations": [{"name": "runbooks"}]}
    assert contracts.build(other).gcp() is None


def contract(cid: str = "a", key: str = KEY, **over: Any) -> contracts.Contract:
    return contracts.build(
        {"id": cid, "name": cid, "integrations": [{**INTEGRATION, **over}]},
        secrets={"gcp-key": SecretStr(key)},
    )


@pytest.mark.anyio
async def test_the_hub_lists_every_tool_as_a_read_and_none_needs_approval(
    settings: Settings,
) -> None:
    toolbox = agent.build_mcp(contract(), settings)
    assert toolbox.access == {f"gcp_{t}": "read" for t in gcp.TOOLS}
    assert toolbox.link_tools == set()  # no links in a Report from Google Cloud
    async with MCPAdapter(toolbox.mcp) as adapter:
        tools = await agent.load_tools(adapter, toolbox.access)
    assert sorted(t.name for t in tools) == sorted(toolbox.access)
    assert agent.gated(tools, toolbox.access) == set()


def test_gcp_has_a_health_check_and_a_guide_only_when_present(settings: Settings) -> None:
    c = contract()
    assert agent.probes(c) == [("gcp", "gcp_list_log_names", {})]
    toolbox = agent.build_mcp(c, settings)
    assert agent.prompt("triage", toolbox) == agent.SYSTEM_PROMPT + "\n" + gcp.guide()
    assert agent.prompt("question", toolbox) == agent.QUESTION_PROMPT + "\n" + gcp.guide()
    few = contract(tools=["list_log_names", "query_range"])
    assert agent.probes(few) == [("gcp", "gcp_list_log_names", {})]
    narrowed = agent.build_mcp(few, settings)
    assert narrowed.access == {"gcp_list_log_names": "read", "gcp_query_range": "read"}
    # and the server itself has no other tool: the Hub's list is not the only guard
    assert sorted(t.name for t in anyio.run(narrowed.mcp.list_tools)) == sorted(narrowed.access)
    said = agent.prompt("triage", narrowed)
    assert said == agent.SYSTEM_PROMPT + "\n" + gcp.guide(["list_log_names", "query_range"])
    assert "gcp_get_trace" not in said
    without = contracts.build({"id": "b", "name": "b", "integrations": [{"name": "runbooks"}]})
    assert "gcp_" not in agent.prompt("triage", agent.build_mcp(without, settings))


@pytest.mark.anyio
async def test_a_bad_key_fails_its_own_read_and_not_the_contracts_load(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The key is read when a tool first needs a token: a Contract with a bad one
    still builds, and its health check says what is wrong."""
    fake = Google()
    real = httpx.Client
    monkeypatch.setattr(gcp.httpx, "Client", lambda **_: real(transport=httpx.MockTransport(fake)))
    c = contract(key="{}")
    ((_, tool, args),) = agent.probes(c)
    async with Client(agent.build_mcp(c, settings).mcp) as tools:
        result = await tools.call_tool(tool, args, raise_on_error=False)
    assert result.content[0].text == "the gcp integration's key isn't a service account key"
    assert fake.requests == []


@pytest.mark.anyio
async def test_the_health_check_is_one_authenticated_read_of_the_projects_logs(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Listing tools needs no credential: without this read a revoked key would
    show as healthy."""
    fake = Google()
    real = httpx.Client
    monkeypatch.setattr(gcp.httpx, "Client", lambda **_: real(transport=httpx.MockTransport(fake)))
    c = contract()
    ((_, tool, args),) = agent.probes(c)
    async with Client(agent.build_mcp(c, settings).mcp) as tools:
        await tools.call_tool(tool, args)
    assert fake.read.url.path == f"/v2/{PARENT}/logs"
    assert fake.read.headers["authorization"] == f"Bearer {TOKEN}"


@pytest.mark.anyio
async def test_each_contracts_key_reads_its_own_project_only(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Isolation: two Contracts, built as the Hub builds them. Each one's key signs
    its own token request, each token goes with its own project only, on every
    tool, and neither Contract's client is the other's."""
    keys = {
        "shop": (PRIVATE, "squero@shop-prod.iam.gserviceaccount.com", "shop-prod"),
        "bank": (
            rsa.generate_private_key(public_exponent=65537, key_size=2048),
            "squero@bank-prod.iam.gserviceaccount.com",
            "bank-prod",
        ),
    }
    seen: list[tuple[str, str]] = []
    made: list[dict[str, Any]] = []
    fake = Google()

    def handler(request: httpx.Request) -> httpx.Response:
        if kind(request) == "token":
            assertion = parse_qs(request.content.decode())["assertion"][0]
            header, claims, signature = assertion.split(".")
            issuer = json.loads(unpad(claims))["iss"]
            (private,) = (k for k, email, _ in keys.values() if email == issuer)
            private.public_key().verify(
                unpad(signature), f"{header}.{claims}".encode(), padding.PKCS1v15(), hashes.SHA256()
            )
            return httpx.Response(200, json={"access_token": f"token-of-{issuer}"})
        where = request.url.path + request.content.decode()
        seen.append((request.headers["authorization"], where))
        return fake(request)

    real = httpx.Client  # the patch below replaces it for the whole module

    def client(**kwargs: Any) -> httpx.Client:
        made.append(kwargs)
        return real(transport=httpx.MockTransport(handler))

    monkeypatch.setattr(gcp.httpx, "Client", client)
    for cid, (private, email, project) in keys.items():
        c = contract(cid, key_for(private, email), project=project)
        async with Client(agent.build_mcp(c, settings).mcp) as tools:
            for tool, args in CALLS.items():
                found = await tools.call_tool(f"gcp_{tool}", args)
                assert "token-of" not in str(found)
    assert made == [{"timeout": 30}, {"timeout": 30}]  # no redirects, no shared login
    assert len(seen) == 14
    for token, where in seen[:7]:
        assert token == "Bearer token-of-squero@shop-prod.iam.gserviceaccount.com"
        assert "projects/shop-prod" in where and "bank" not in where
    for token, where in seen[7:]:
        assert token == "Bearer token-of-squero@bank-prod.iam.gserviceaccount.com"
        assert "projects/bank-prod" in where and "shop" not in where


def test_the_server_runs_on_its_own(monkeypatch: pytest.MonkeyPatch) -> None:
    """`squero mcp gcp --contract a`, as for the other Builtins."""
    ran: list[tuple[Any, ...]] = []
    monkeypatch.setattr(cli, "run_mcp", lambda *a: ran.append(a) or 0)
    assert cli.main(["mcp", "gcp", "--contract", "a"]) == 0
    assert ran == [("gcp", "a", "stdio", "127.0.0.1", 8765)]


@pytest.mark.parametrize("tools", [None, ["list_log_names", "list_log_entries"]])
@pytest.mark.anyio
async def test_a_saved_gcp_investigation_replays_with_the_same_tools(
    settings: Settings, tools: list[str] | None, tmp_path: Any
) -> None:
    """Save as Scenario names the Builtin, and its tools when the Contract has fewer.
    Replay offers those tools from a placeholder Contract: no project, no key."""
    from squero.models import Investigation, TriageReport
    from tests.conftest import REPORT

    c = contract(**({"tools": tools} if tools else {}))
    t = Investigation(
        id="s", contract_id="a", title="t", started=0, status="done", kind="triage",
        input={"status": "firing", "alerts": []}, report=TriageReport(**REPORT),
    )  # fmt: skip
    args = {"filter": "severity>=ERROR"}
    row = {"tool": "gcp_list_log_entries", "args": args, "result": "{}"}
    scenario = yaml.safe_load(evals.scenario_yaml(t, c, [{**row, "is_error": False}], []))
    saved = "gcp" if tools is None else {"name": "gcp", "tools": tools}
    assert scenario["integrations"] == [saved]
    assert PROJECT not in str(scenario) and "private_key" not in str(scenario)
    again = evals.scenario_contract("shop", False, tmp_path, {}, scenario["integrations"])
    assert again.integrations[0].project == "replay-project"
    replay = evals.replay_server(again, settings, scenario["tools"])
    assert set(replay.access) == {f"gcp_{name}" for name in tools or gcp.TOOLS}
    async with Client(replay.mcp) as client:
        found = await client.call_tool("gcp_list_log_entries", args)
        bad = await client.call_tool("gcp_list_log_entries", {"filter": 7}, raise_on_error=False)
    assert found.structured_content == {}  # from the recording: Google is never reached
    assert bad.is_error and "Input validation error" in bad.content[0].text


def test_a_scenario_from_before_the_builtin_says_what_changed(tmp_path: Any) -> None:
    old = {"name": "gcp", "vendor": "gcp", "tools": {"list_log_names": "read"}}
    with pytest.raises(Exception, match=NEW_FIELDS):
        evals.scenario_contract("shop", False, tmp_path, {}, [old])


SCENARIOS = Path(__file__).parent.parent / "evals" / "scenarios"


@pytest.mark.parametrize("name", ["gcp-cloudrun-bad-timeout", "gcp-who-deployed"])
@pytest.mark.anyio
async def test_the_recorded_scenarios_replay_through_the_builtins_own_tools(
    settings: Settings, name: str, tmp_path: Any
) -> None:
    """Every recorded call is a tool the Contract has, with arguments its schema
    takes, and no recorded answer holds a key or a token."""
    scenario = yaml.safe_load((SCENARIOS / f"{name}.yaml").read_text())
    (block,) = scenario["integrations"]
    assert block["name"] == "gcp" and "vendor" not in block and "env" not in block
    c = evals.scenario_contract("", False, tmp_path, scenario["clusters"], scenario["integrations"])
    replay = evals.replay_server(c, settings, scenario["tools"])
    assert set(scenario["tools"]) <= set(replay.access)
    async with Client(replay.mcp) as client:
        for tool, cases in scenario["tools"].items():
            for case in cases:
                args = CALLS[tool.removeprefix("gcp_")] | case["match"]
                found = await client.call_tool(tool, args)
                assert found.structured_content == case["result"], tool
    assert "private_key" not in str(scenario) and "ya29." not in str(scenario)
