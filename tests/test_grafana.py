"""The Grafana Builtin (slice 22.2): the Contract's Grafana as Evidence, Loki's logs
and Tempo's traces read through Grafana's datasource proxy by the Hub's own code
(ADR 0007). Answers are synthetic, in the shapes a real Grafana 13 with Loki and
Tempo gave when the slice was built."""

import base64
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, get_args
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
import yaml
from fastmcp import Client
from langchain.mcp import MCPAdapter
from pydantic import Field, SecretStr

from squero import agent, cli, contracts, evals
from squero.config import Settings
from squero.servers import grafana, kubernetes
from tests.conftest import REPORT, ScriptedModel, call, scripted
from tests.test_agent import ALERT

URL = "https://grafana.shop.example"
TOKEN = "glsa_synthetic0000000000000000000001"
NOW = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)
END = int(NOW.timestamp())
HOUR = 3600
INTEGRATION = {"name": "grafana", "url": URL, "token_secret": "grafana-token"}
PROXY = "/api/datasources/proxy/uid"
SELECTOR = '{service_name="payments"}'
TRACEQL = '{resource.service.name="storefront" && duration > 2s}'
TRACE = "45d31a48f074c35561c0353b3bdfe298"
T0 = (END - 120) * 10**9 + 836_000_000  # when the trace began, in nanoseconds

DATASOURCES = [
    {
        "id": 3,
        "uid": "loki",
        "orgId": 1,
        "name": "Loki",
        "type": "loki",
        "typeName": "Loki",
        "access": "proxy",
        "url": "http://loki.internal.shop.example:3100",
        "user": "reader",
        "basicAuth": False,
        "isDefault": False,
        "jsonData": {"derivedFields": [{"datasourceUid": "tempo", "name": "trace_id"}]},
        "readOnly": False,
    },
    {"id": 1, "uid": "prom", "name": "Prometheus", "type": "prometheus", "isDefault": True},
    {"id": 2, "uid": "tempo", "name": "Tempo EU", "type": "tempo", "isDefault": False},
]
LABELS = {"status": "success", "data": ["service_name", "service_namespace"]}
VALUES = {"status": "success", "data": ["payments", "storefront"]}
STATS = {"streams": 1, "chunks": 2, "bytes": 304128, "entries": 3000}
PATTERNS = {
    "status": "success",
    "data": [
        {
            "pattern": "pool stats active=<_> idle=<_>",
            "level": "debug",
            "samples": [[END - 20, 7], [END - 10, 13]],
        },
        {
            "pattern": "charge order=<_> failed status=502: risk check unavailable",
            "level": "error",
            "samples": [[END - 20, 30], [END - 10, 12]],
        },
        {"pattern": "settlement batch <_> queued", "samples": [[END - 10, 4]]},
    ],
}
STREAM = {"service_name": "payments", "service_namespace": "shop"}
LOGS = {
    "status": "success",
    "data": {
        "resultType": "streams",
        "result": [
            {
                "stream": {**STREAM, "detected_level": "debug"},
                "values": [[f"{END - 5}250000000", "pool stats active=5 idle=5"]],
            },
            {
                "stream": {**STREAM, "detected_level": "error", "trace_id": "6c0029c9f4137468"},
                "values": [
                    [f"{END - 9}000000000", "charge order=o-1 failed status=502"],
                    [f"{END - 2}999000000", "charge order=o-2 failed status=502"],
                ],
            },
        ],
        "stats": {"summary": {"totalLinesProcessed": 429}},
    },
}
MATRIX = {
    "status": "success",
    "data": {
        "resultType": "matrix",
        "result": [
            {
                "metric": {"detected_level": "error"},
                "values": [[END - 120, "3"], [END - 60, "41"]],
            }
        ],
    },
}


def b64(hex_id: str) -> str:
    """An id as Tempo's trace JSON carries it."""
    return base64.b64encode(bytes.fromhex(hex_id)).decode()


def attrs(**values: Any) -> list[dict[str, Any]]:
    """OpenTelemetry attributes: a whole number travels as a string."""
    return [
        {"key": k.replace("__", "."), "value": {"intValue": str(v)} if isinstance(v, int) else v}
        if not isinstance(v, str)
        else {"key": k.replace("__", "."), "value": {"stringValue": v}}
        for k, v in values.items()
    ]


def span(
    span_id: str, name: str, after_ms: int, took_ms: int, parent: str = "", **more: Any
) -> dict[str, Any]:
    start = T0 + after_ms * 10**6
    found = {
        "traceId": b64(TRACE),
        "spanId": b64(span_id),
        "name": name,
        "kind": "SPAN_KIND_SERVER",
        "startTimeUnixNano": str(start),
        "endTimeUnixNano": str(start + took_ms * 10**6),
        "status": {"code": "STATUS_CODE_OK"},
        **more,
    }
    return found | ({"parentSpanId": b64(parent)} if parent else {})


def batch(service: str, *spans: dict[str, Any]) -> dict[str, Any]:
    resource = {"attributes": attrs(service__namespace="shop", service__name=service)}
    return {"resource": resource, "scopeSpans": [{"scope": {}, "spans": list(spans)}]}


ROOT, STOCK, SELECT, QUOTE, ITEMS = (f"{n:016x}" for n in (0xA1, 0xB2, 0xC3, 0xD4, 0xE5))
SPANS = {
    "batches": [
        batch(
            "storefront",
            span(
                ROOT,
                "GET /product/{sku}",
                0,
                3103,
                attributes=attrs(http__response__status_code=200, http__route="/product/{sku}"),
            ),
        ),
        batch("catalog", span(ITEMS, "GET /items/{sku}", 2, 14, ROOT)),
        batch(
            "pricing",
            span(
                QUOTE,
                "GET /quote",
                18,
                21,
                ROOT,
                status={"code": "STATUS_CODE_ERROR", "message": "upstream timed out"},
                events=[{"name": "exception", "attributes": attrs(exception__message="deadline")}],
            ),
        ),
        batch(
            "inventory",
            span(STOCK, "GET /stock/{sku}", 41, 3056, ROOT),
            span(
                SELECT,
                "SELECT stock",
                44,
                3050,
                STOCK,
                attributes=attrs(db__system="postgresql", db__wait_event="Lock:tuple"),
            ),
        ),
    ]
}
MATCHED_SPAN = {
    "spanID": ROOT,
    "startTimeUnixNano": str(T0),
    "durationNanos": "3103000000",
    "attributes": attrs(service__name="storefront"),
}
SEARCH = {
    "traces": [
        {
            "traceID": TRACE,
            "rootServiceName": "storefront",
            "rootTraceName": "GET /product/{sku}",
            "startTimeUnixNano": str(T0),
            "durationMs": 3103,
            "spanSet": {"spans": [MATCHED_SPAN], "matched": 1},
            "spanSets": [{"spans": [MATCHED_SPAN], "matched": 1}],
            "serviceStats": {"inventory": {"spanCount": 2}, "storefront": {"spanCount": 1}},
        }
    ],
    "metrics": {"inspectedBytes": "68030"},
}
TAG_VALUES = {
    "tagValues": [{"type": "string", "value": "pricing"}, {"type": "string", "value": "catalog"}],
    "metrics": {"inspectedBytes": "19725"},
}
ANSWERS: dict[str, Any] = {
    "/loki/api/v1/labels": LABELS,
    "/loki/api/v1/label/service_name/values": VALUES,
    "/loki/api/v1/index/stats": STATS,
    "/loki/api/v1/patterns": PATTERNS,
    "/loki/api/v1/query_range": LOGS,
    "/api/search": SEARCH,
    f"/api/traces/{TRACE}": SPANS,
    "/api/v2/search/tag/resource.service.name/values": TAG_VALUES,
}
# One call of every tool, with the arguments it can't do without.
CALLS: dict[str, dict[str, Any]] = {
    "list_datasources": {},
    "list_loki_label_names": {"datasource_uid": "loki"},
    "list_loki_label_values": {"datasource_uid": "loki", "label": "service_name"},
    "query_loki_stats": {"datasource_uid": "loki", "logql": SELECTOR},
    "query_loki_patterns": {"datasource_uid": "loki", "logql": SELECTOR},
    "query_loki_logs": {"datasource_uid": "loki", "logql": SELECTOR},
    "search_tempo_traces": {"datasource_uid": "tempo", "query": TRACEQL},
    "get_tempo_trace": {"datasource_uid": "tempo", "trace_id": TRACE},
    "list_tempo_attribute_values": {"datasource_uid": "tempo", "name": "resource.service.name"},
    "generate_deeplink": {"datasource_uid": "loki", "query": SELECTOR},
}
TOOL_PATHS = {
    "list_loki_label_names": "/loki/api/v1/labels",
    "list_loki_label_values": "/loki/api/v1/label/service_name/values",
    "query_loki_stats": "/loki/api/v1/index/stats",
    "query_loki_patterns": "/loki/api/v1/patterns",
    "query_loki_logs": "/loki/api/v1/query_range",
    "search_tempo_traces": "/api/search",
    "get_tempo_trace": f"/api/traces/{TRACE}",
    "list_tempo_attribute_values": "/api/v2/search/tag/resource.service.name/values",
}
PROXIED = [t for t in grafana.TOOLS if t not in ("list_datasources", "generate_deeplink")]


class Grafana:
    """A fake Grafana: records every request, lists its datasources, and answers each
    proxied path with its real shape, whatever was asked. `answers` replaces one by
    its path behind the proxy; `sources` replaces the list."""

    def __init__(self, sources: Any = None, **answers: Any) -> None:
        self.requests: list[httpx.Request] = []
        self.sources = DATASOURCES if sources is None else sources
        named = {"/" + k.replace("__", "/").lstrip("/"): v for k, v in answers.items()}
        self.answers = ANSWERS | named

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path.removeprefix("/grafana")
        if path == "/api/datasources":
            found = self.sources
        else:
            _, _, behind = path.removeprefix(f"{PROXY}/").partition("/")
            found = self.answers["/" + behind]
        return found if isinstance(found, httpx.Response) else httpx.Response(200, json=found)

    def server(
        self, tools: list[str] | None = None, url: str = URL, org_id: int | None = None
    ) -> Any:
        http = httpx.Client(transport=httpx.MockTransport(self))
        return grafana.build_server(url, SecretStr(TOKEN), org_id, tools, http, now=lambda: NOW)

    @property
    def read(self) -> httpx.Request:
        """The one request behind the proxy, after the datasource list was asked."""
        first, second = self.requests
        assert first.url.path == "/api/datasources" and not first.url.query
        return second


def answering(response: httpx.Response | Exception, token: str = TOKEN) -> tuple[Any, list[Any]]:
    """A server whose Grafana always answers `response`, and the requests it got. Its
    client would follow a redirect: the server must say not to."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if isinstance(response, Exception):
            raise response
        return response

    http = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)
    return grafana.build_server(URL, SecretStr(token), None, None, http, now=lambda: NOW), seen


async def ask(fake: Grafana, tool: str, **args: Any) -> dict[str, Any]:
    async with Client(fake.server()) as c:
        result = await c.call_tool(tool, args)
    assert TOKEN not in str(result)
    return dict(result.structured_content)


async def refused(fake: Grafana, tool: str, **args: Any) -> str:
    async with Client(fake.server()) as c:
        result = await c.call_tool(tool, args, raise_on_error=False)
    assert result.is_error and TOKEN not in str(result)
    return str(result.content[0].text)


def nanos(minutes: int = 60) -> dict[str, str]:
    return {"start": f"{END - minutes * 60}000000000", "end": f"{END}000000000"}


def seconds(minutes: int = 60) -> dict[str, str]:
    return {"start": str(END - minutes * 60), "end": str(END)}


@pytest.mark.anyio
async def test_ten_tools_and_every_one_claims_to_be_a_read() -> None:
    """A tool that doesn't claim read-only is interrupted for approval."""
    async with Client(Grafana().server()) as c:
        tools = {t.name: t.annotations.read_only_hint for t in await c.list_tools()}
    assert tools == dict.fromkeys(grafana.TOOLS, True)
    assert grafana.access() == dict.fromkeys(grafana.TOOLS, "read")
    assert set(CALLS) == set(grafana.TOOLS) and len(grafana.TOOLS) == 10


@pytest.mark.parametrize("tool", grafana.TOOLS)
@pytest.mark.anyio
async def test_every_request_is_a_get_to_the_contracts_grafana_with_the_token_as_a_bearer(
    tool: str,
) -> None:
    """The Hub writes the request: the Contract's own host, a GET with no body, and
    the token in the Authorization header only."""
    fake = Grafana()
    await ask(fake, tool, **CALLS[tool])
    assert len(fake.requests) == (2 if tool in PROXIED else 1)
    for request in fake.requests:
        assert request.method == "GET" and request.content == b""
        assert (request.url.scheme, request.url.host, request.url.port) == (
            "https",
            "grafana.shop.example",
            None,
        )
        assert request.headers["authorization"] == f"Bearer {TOKEN}"
        assert request.headers["accept"] == "application/json"
        assert TOKEN not in str(request.url)
        assert "x-grafana-org-id" not in request.headers


@pytest.mark.parametrize("tool", grafana.TOOLS)
@pytest.mark.anyio
async def test_an_org_id_and_a_path_before_grafana_go_on_every_request(tool: str) -> None:
    """Grafana served under a path, and an organization that isn't the token's own."""
    fake = Grafana()
    async with Client(fake.server(url="https://tools.shop.example/grafana/", org_id=7)) as c:
        await c.call_tool(tool, CALLS[tool])
    for request in fake.requests:
        assert request.url.host == "tools.shop.example"
        assert request.url.path.startswith("/grafana/api/datasources")
        assert request.headers["x-grafana-org-id"] == "7"


@pytest.mark.anyio
async def test_list_datasources_gives_uid_name_and_type_and_nothing_of_their_setup() -> None:
    fake = Grafana()
    found = await ask(fake, "list_datasources")
    (request,) = fake.requests
    assert request.url.path == "/api/datasources" and not request.url.query
    assert found == {
        "datasources": [
            {"uid": "loki", "name": "Loki", "type": "loki", "default": False},
            {"uid": "prom", "name": "Prometheus", "type": "prometheus", "default": True},
            {"uid": "tempo", "name": "Tempo EU", "type": "tempo", "default": False},
        ],
        "more": 0,
    }
    # where a datasource lives and how Grafana logs in to it are no Evidence
    assert "internal" not in str(found) and "reader" not in str(found)


@pytest.mark.parametrize(
    ("asked", "uids"),
    [
        ({"datasource_type": "tempo"}, ["tempo"]),
        ({"datasource_type": " LOKI "}, ["loki"]),  # as typed
        ({"datasource_type": "lok"}, []),  # a type is whole
        ({"name": "po e"}, ["tempo"]),  # a name's part, any case
        ({"name": "  "}, ["loki", "prom", "tempo"]),
        ({"datasource_type": "tempo", "name": "loki"}, []),  # both must hold
    ],
)
@pytest.mark.anyio
async def test_datasources_are_narrowed_by_type_and_by_a_part_of_the_name(
    asked: dict[str, str], uids: list[str]
) -> None:
    found = await ask(Grafana(), "list_datasources", **asked)
    assert [d["uid"] for d in found["datasources"]] == uids


@pytest.mark.anyio
async def test_at_most_100_datasources_and_odd_ones_are_kept_empty() -> None:
    many = [{"uid": f"u{i}", "name": f"n{i}", "type": "loki"} for i in range(130)]
    found = await ask(Grafana(sources=many), "list_datasources")
    assert len(found["datasources"]) == 100 and found["more"] == 30
    assert found["datasources"][99]["uid"] == "u99"
    odd = [{"uid": 7, "name": None, "type": ["loki"], "isDefault": "yes"}, "junk"]
    found = await ask(Grafana(sources=odd), "list_datasources")
    assert found["datasources"] == [{"uid": None, "name": None, "type": None, "default": False}]
    assert await ask(Grafana(sources={"message": "odd"}), "list_datasources") == {
        "datasources": [],
        "more": 0,
    }


@pytest.mark.parametrize("tool", [*PROXIED, "generate_deeplink"])
@pytest.mark.anyio
async def test_a_datasource_is_one_grafana_lists_and_of_the_type_the_tool_reads(
    tool: str,
) -> None:
    """A uid is never trusted from the model: Grafana's own list is asked on every
    call, and nothing is sent to a datasource it doesn't list or of another type."""
    fake = Grafana()
    args = CALLS[tool] | {"datasource_uid": "../../admin/users"}
    assert await refused(fake, tool, **args) == (
        "no datasource '../../admin/users' in this Grafana: take a uid from "
        "grafana_list_datasources"
    )
    reads = "loki or tempo" if tool == "generate_deeplink" else CALLS[tool]["datasource_uid"]
    assert await refused(fake, tool, **(CALLS[tool] | {"datasource_uid": "prom"})) == (
        f"datasource 'prom' is prometheus, and this tool reads {reads}: take a uid from "
        "grafana_list_datasources"
    )
    assert [r.url.path for r in fake.requests] == ["/api/datasources"] * 2
    long = await refused(fake, tool, **(CALLS[tool] | {"datasource_uid": "u" * 500}))
    assert "u" * 60 in long and "u" * 61 not in long


@pytest.mark.parametrize("tool", PROXIED)
@pytest.mark.anyio
async def test_a_loki_tool_never_reads_tempo_nor_a_tempo_tool_loki(tool: str) -> None:
    fake = Grafana()
    other = "tempo" if CALLS[tool]["datasource_uid"] == "loki" else "loki"
    said = await refused(fake, tool, **(CALLS[tool] | {"datasource_uid": other}))
    assert said.startswith(f"datasource '{other}' is {other}, and this tool reads ")
    assert len(fake.requests) == 1


@pytest.mark.anyio
async def test_a_uid_is_one_path_segment_whatever_is_in_it() -> None:
    """Grafana's own uid, even an odd one, never adds a path segment or climbs one."""
    odd = [{"uid": "a/b?c#d e", "type": "loki"}, {"uid": "..", "type": "loki"}]
    fake = Grafana(sources=odd, **{"/b?c#d e/loki/api/v1/labels": LABELS})
    async with Client(fake.server()) as c:
        climbing = await c.call_tool(
            "list_loki_label_names", {"datasource_uid": ".."}, raise_on_error=False
        )
        assert climbing.is_error and climbing.content[0].text == (
            "'..' can't be read: it is not a name"
        )
        assert len(fake.requests) == 1
        found = await c.call_tool("list_loki_label_names", {"datasource_uid": "a/b?c#d e"})
    assert found.structured_content["labels"] == LABELS["data"]
    assert fake.requests[-1].url.raw_path.startswith(
        f"{PROXY}/a%2Fb%3Fc%23d%20e/loki/api/v1/labels?".encode()
    )


@pytest.mark.anyio
async def test_label_names_are_asked_of_loki_through_the_proxy() -> None:
    fake = Grafana()
    found = await ask(fake, "list_loki_label_names", datasource_uid="loki")
    assert fake.read.url.path == f"{PROXY}/loki/loki/api/v1/labels"
    assert dict(fake.read.url.params) == nanos()
    assert found == {"labels": ["service_name", "service_namespace"], "more": 0}


@pytest.mark.anyio
async def test_label_values_name_the_label_in_the_path_only_if_it_is_a_label() -> None:
    fake = Grafana()
    found = await ask(fake, "list_loki_label_values", datasource_uid="loki", label="service_name")
    assert fake.read.url.path == f"{PROXY}/loki/loki/api/v1/label/service_name/values"
    assert dict(fake.read.url.params) == nanos()
    assert found == {"values": ["payments", "storefront"], "more": 0}
    for bad in ("../../x", "a/b", "a b", "9lives", "", "service.name", "é", "sérvice"):
        fake = Grafana()
        said = await refused(fake, "list_loki_label_values", datasource_uid="loki", label=bad)
        assert said == f"{bad!r} is not a label name: letters, digits and _"
        assert fake.requests == []


@pytest.mark.parametrize(
    ("tool", "path", "key"),
    [
        ("list_loki_label_names", "/loki/api/v1/labels", "labels"),
        ("list_loki_label_values", "/loki/api/v1/label/service_name/values", "values"),
    ],
)
@pytest.mark.anyio
async def test_at_most_200_names_each_cut_and_the_rest_counted(
    tool: str, path: str, key: str
) -> None:
    names = [f"n{i}" for i in range(230)] + ["v" * 300, 7, None]
    fake = Grafana(**{path: {"status": "success", "data": names}})
    found = await ask(fake, tool, **CALLS[tool])
    assert found[key] == names[:200] and found["more"] == 31  # the numbers aren't names
    fake = Grafana(**{path: {"status": "success", "data": ["v" * 300]}})
    assert (await ask(fake, tool, **CALLS[tool]))[key] == ["v" * 200]
    fake = Grafana(**{path: {"status": "success", "data": {"odd": 1}}})
    assert await ask(fake, tool, **CALLS[tool]) == {key: [], "more": 0}


@pytest.mark.parametrize("tool", [*PROXIED[:-3], "search_tempo_traces"])
@pytest.mark.parametrize(("minutes", "back"), [(0, 60), (-5, 60), (90, 5400), (99999, 7 * 86400)])
@pytest.mark.anyio
async def test_a_read_stays_within_7_days(tool: str, minutes: int, back: int) -> None:
    fake = Grafana()
    await ask(fake, tool, **CALLS[tool], minutes=minutes)
    params = dict(fake.read.url.params)
    unit = "" if tool == "search_tempo_traces" else "000000000"
    assert (params["start"], params["end"]) == (f"{END - back}{unit}", f"{END}{unit}")


@pytest.mark.anyio
async def test_stats_are_lokis_four_numbers_for_a_selector() -> None:
    fake = Grafana()
    found = await ask(fake, "query_loki_stats", datasource_uid="loki", logql=SELECTOR)
    assert fake.read.url.path == f"{PROXY}/loki/loki/api/v1/index/stats"
    assert dict(fake.read.url.params) == {"query": SELECTOR, **nanos()}
    assert found == {"streams": 1, "chunks": 2, "entries": 3000, "bytes": 304128}
    odd = {"streams": "1", "chunks": True, "entries": 2.5}
    found = await ask(
        Grafana(loki__api__v1__index__stats=odd),
        "query_loki_stats",
        datasource_uid="loki",
        logql=SELECTOR,
    )
    assert found == {"streams": None, "chunks": None, "entries": None, "bytes": None}


@pytest.mark.anyio
async def test_patterns_are_summed_and_the_most_frequent_come_first() -> None:
    fake = Grafana()
    found = await ask(fake, "query_loki_patterns", datasource_uid="loki", logql=SELECTOR)
    assert fake.read.url.path == f"{PROXY}/loki/loki/api/v1/patterns"
    assert dict(fake.read.url.params) == {"query": SELECTOR, **nanos()}
    assert found == {
        "patterns": [
            {
                "pattern": "charge order=<_> failed status=502: risk check unavailable",
                "count": 42,
                "level": "error",
            },
            {"pattern": "pool stats active=<_> idle=<_>", "count": 20, "level": "debug"},
            {"pattern": "settlement batch <_> queued", "count": 4},  # Loki gave no level
        ],
        "more": 0,
    }


@pytest.mark.anyio
async def test_at_most_20_patterns_each_cut_and_odd_ones_left_out() -> None:
    many = [{"pattern": f"p{i}", "samples": [[END, i]]} for i in range(25)]
    odd = [
        {"pattern": 7, "samples": [[END, 999]]},  # not a pattern
        {"pattern": "x" * 1200, "level": "L" * 99, "samples": [[END, 500], [END], "junk"]},
        {"pattern": "no samples", "samples": None},
        {"pattern": "odd counts", "samples": [[END, "9"], [END, True], [END, 2]]},
    ]
    fake = Grafana(loki__api__v1__patterns={"status": "success", "data": many + odd})
    found = await ask(fake, "query_loki_patterns", datasource_uid="loki", logql=SELECTOR)
    first, second = found["patterns"][:2]
    assert first["pattern"].startswith("x" * 1000 + "\n...[truncated 200 chars]")
    assert (first["count"], first["level"]) == (500, "L" * 40)
    assert second == {"pattern": "p24", "count": 24}
    assert len(found["patterns"]) == 20 and found["more"] == 8
    assert "odd counts" not in str(found["patterns"])  # its 2 lines rank it below the 20


@pytest.mark.anyio
async def test_a_loki_without_its_pattern_ingester_says_so() -> None:
    fake = Grafana(loki__api__v1__patterns=httpx.Response(404, text="404 page not found"))
    said = await refused(fake, "query_loki_patterns", datasource_uid="loki", logql=SELECTOR)
    assert said == (
        "this Loki has no log patterns: its pattern ingester is off. Read lines with "
        "grafana_query_loki_logs instead."
    )
    # elsewhere a 404 is Grafana's own words
    fake = Grafana(loki__api__v1__labels=httpx.Response(404, json={"message": "Not found"}))
    assert await refused(fake, "list_loki_label_names", datasource_uid="loki") == (
        "Grafana error 404: Not found"
    )


@pytest.mark.anyio
async def test_log_lines_come_newest_first_across_streams_with_their_labels() -> None:
    fake = Grafana()
    found = await ask(fake, "query_loki_logs", datasource_uid="loki", logql=SELECTOR)
    assert fake.read.url.path == f"{PROXY}/loki/loki/api/v1/query_range"
    assert dict(fake.read.url.params) == {
        "query": SELECTOR,
        "limit": "50",
        "direction": "backward",
        **nanos(),
    }
    error = {**STREAM, "detected_level": "error", "trace_id": "6c0029c9f4137468"}
    assert found == {
        "logs": [
            {
                "timestamp": "2026-12-06T11:59:58.999Z",
                "line": "charge order=o-2 failed status=502",
                "labels": error,
            },
            {
                "timestamp": "2026-12-06T11:59:55.250Z",
                "line": "pool stats active=5 idle=5",
                "labels": {**STREAM, "detected_level": "debug"},
            },
            {
                "timestamp": "2026-12-06T11:59:51.000Z",
                "line": "charge order=o-1 failed status=502",
                "labels": error,
            },
        ]
    }
    assert "totalLinesProcessed" not in str(found)


@pytest.mark.parametrize(
    ("limit", "sent"), [(0, "1"), (-3, "1"), (7, "7"), (100, "100"), (5000, "100")]
)
@pytest.mark.anyio
async def test_at_most_100_log_lines(limit: int, sent: str) -> None:
    lines = [[f"{END - i}000000000", f"line {i}"] for i in range(130)]
    result = [{"stream": STREAM, "values": lines}]
    data = {"status": "success", "data": {"resultType": "streams", "result": result}}
    fake = Grafana(loki__api__v1__query_range=data)
    found = await ask(fake, "query_loki_logs", datasource_uid="loki", logql=SELECTOR, limit=limit)
    assert fake.read.url.params["limit"] == sent
    assert [row["line"] for row in found["logs"]] == [f"line {i}" for i in range(int(sent))]


@pytest.mark.anyio
async def test_a_long_line_is_cut_labels_are_capped_and_odd_rows_left_out() -> None:
    labels = {f"l{i:02d}": "v" * 300 for i in range(25)}
    values = [
        [f"{END}000000000", "x" * 1200, {"structuredMetadata": {"k": "v"}}],  # a third part
        ["yesterday", "no time"],
        [f"{END}000000000", 7],
        [f"{END}000000000"],
        "junk",
        ["²", "a digit that is no number"],
        ["9" * 30, "a number that is no time"],
    ]
    result = [{"stream": labels, "values": values}, {"stream": "odd", "values": None}, "junk"]
    data = {"status": "success", "data": {"resultType": "streams", "result": result}}
    fake = Grafana(loki__api__v1__query_range=data)
    found = await ask(fake, "query_loki_logs", datasource_uid="loki", logql=SELECTOR)
    timeless, cut = found["logs"]  # 30 nines sort as the newest
    assert timeless == {
        "timestamp": None,
        "line": "a number that is no time",
        "labels": cut["labels"],
    }
    assert cut["line"].startswith("x" * 1000 + "\n...[truncated 200 chars]")
    assert cut["timestamp"] == "2026-12-06T12:00:00.000Z"
    assert cut["labels"] == {f"l{i:02d}": "v" * 200 for i in range(20)}


@pytest.mark.anyio
async def test_a_metric_query_gives_its_series_oldest_point_first() -> None:
    fake = Grafana(loki__api__v1__query_range=MATRIX)
    asked = 'sum by (detected_level) (count_over_time({service_name="payments"}[1m]))'
    found = await ask(fake, "query_loki_logs", datasource_uid="loki", logql=asked)
    assert fake.read.url.params["query"] == asked
    assert found == {
        "series": [
            {
                "labels": {"detected_level": "error"},
                "points": [
                    ["2026-12-06T11:58:00.000Z", "3"],
                    ["2026-12-06T11:59:00.000Z", "41"],
                ],
            }
        ],
        "more": 0,
    }


@pytest.mark.anyio
async def test_at_most_20_series_each_with_its_newest_300_points() -> None:
    points = [[END - 400 + i, str(i)] for i in range(400)]
    odd = [[True, "1"], ["now", "1"], [END, 5], [END], "junk", [10**30, "1"], [END + 0.5, "9"]]
    series = [{"metric": {"n": str(n)}, "values": points + odd} for n in range(23)]
    series.append({"metric": None, "values": None})
    data = {"status": "success", "data": {"resultType": "matrix", "result": series}}
    fake = Grafana(loki__api__v1__query_range=data)
    found = await ask(fake, "query_loki_logs", datasource_uid="loki", logql='rate({a="b"}[1m])')
    assert len(found["series"]) == 20 and found["more"] == 4
    kept = found["series"][0]["points"]
    assert len(kept) == 300
    assert kept[0] == ["2026-12-06T11:55:01.000Z", "101"]
    assert kept[-1] == ["2026-12-06T12:00:00.500Z", "9"]  # a time with a fraction


@pytest.mark.parametrize(
    "data",
    [
        {"resultType": "vector", "result": []},
        {"result": []},
        "odd",
    ],
)
@pytest.mark.anyio
async def test_an_answer_that_is_neither_lines_nor_series_is_an_error(data: Any) -> None:
    fake = Grafana(loki__api__v1__query_range={"status": "success", "data": data})
    said = await refused(fake, "query_loki_logs", datasource_uid="loki", logql=SELECTOR)
    assert said == "Grafana error: Loki's answer was neither log lines nor series"


@pytest.mark.anyio
async def test_a_trace_search_asks_tempo_and_keeps_each_traces_outline() -> None:
    fake = Grafana()
    found = await ask(fake, "search_tempo_traces", datasource_uid="tempo", query=TRACEQL)
    assert fake.read.url.path == f"{PROXY}/tempo/api/search"
    assert dict(fake.read.url.params) == {"q": TRACEQL, "limit": "20", "spss": "3", **seconds()}
    assert found == {
        "traces": [
            {
                "trace_id": TRACE,
                "root_service": "storefront",
                "root_name": "GET /product/{sku}",
                "start": "2026-12-06T11:58:00.836Z",
                "duration_ms": 3103,
                "services": {"inventory": 2, "storefront": 1},
                "matched": [
                    {
                        "span_id": ROOT,
                        "duration_ms": 3103.0,
                        "attributes": {"service.name": "storefront"},
                    }
                ],
            }
        ]
    }
    assert "inspectedBytes" not in str(found)


@pytest.mark.anyio
async def test_at_most_20_traces_3_matched_spans_each_and_odd_ones_kept_empty() -> None:
    spans = [{"spanID": f"{i:016x}", "durationNanos": "1500000"} for i in range(5)]
    many = [
        {"traceID": f"{i:032x}", "spanSets": [{"spans": spans[:2]}, {"spans": spans[2:]}]}
        for i in range(25)
    ]
    old = {"traceID": "ab", "spanSet": {"spans": [{"spanID": "odd id", "durationNanos": "soon"}]}}
    odd = {"traceID": 7, "serviceStats": {"a": "odd", "b": {"spanCount": "2"}}}
    fake = Grafana(api__search={"traces": [old, odd, "junk", *many]})
    found = (await ask(fake, "search_tempo_traces", datasource_uid="tempo", query="{}"))["traces"]
    assert len(found) == 20
    assert found[0] == {
        "trace_id": "ab",
        "root_service": None,
        "root_name": None,
        "start": None,
        "duration_ms": None,
        "services": {},
        "matched": [{"span_id": "odd id", "duration_ms": None, "attributes": {}}],
    }
    assert found[1]["trace_id"] is None and found[1]["services"] == {"a": None, "b": None}
    assert [s["span_id"] for s in found[2]["matched"]] == [f"{i:016x}" for i in range(3)]
    assert found[2]["matched"][0]["duration_ms"] == 1.5
    assert await ask(
        Grafana(api__search={"traces": None}),
        "search_tempo_traces",
        datasource_uid="tempo",
        query="{}",
    ) == {"traces": []}


def summarized(
    span_id: str,
    service: str,
    name: str,
    parent: str | None,
    start: float,
    took: float,
    **attributes: Any,
) -> dict[str, Any]:
    return {
        "span_id": span_id,
        "service": service,
        "name": name,
        "parent": parent,
        "start_ms": start,
        "duration_ms": took,
        "attributes": attributes,
    }


QUOTE_ROW = summarized(QUOTE, "pricing", "GET /quote", "GET /product/{sku}", 18.0, 21.0) | {
    "error": "upstream timed out",
    "events": [{"name": "exception", "attributes": {"exception.message": "deadline"}}],
}


@pytest.mark.anyio
async def test_a_trace_is_summarized_its_slowest_spans_first_and_its_errors_apart() -> None:
    fake = Grafana()
    found = await ask(fake, "get_tempo_trace", datasource_uid="tempo", trace_id=TRACE)
    assert fake.read.url.path == f"{PROXY}/tempo/api/traces/{TRACE}"
    assert not fake.read.url.query
    assert found == {
        "trace_id": TRACE,
        "root": {"service": "storefront", "name": "GET /product/{sku}"},
        "start": "2026-12-06T11:58:00.836Z",
        "duration_ms": 3103.0,
        "spans": 5,
        "services": {"inventory": 2, "storefront": 1, "catalog": 1, "pricing": 1},
        "slowest": [
            summarized(
                ROOT,
                "storefront",
                "GET /product/{sku}",
                None,
                0.0,
                3103.0,
                **{"http.response.status_code": 200, "http.route": "/product/{sku}"},
            ),
            summarized(STOCK, "inventory", "GET /stock/{sku}", "GET /product/{sku}", 41.0, 3056.0),
            summarized(
                SELECT,
                "inventory",
                "SELECT stock",
                "GET /stock/{sku}",
                44.0,
                3050.0,
                **{"db.system": "postgresql", "db.wait_event": "Lock:tuple"},
            ),
            QUOTE_ROW,
            summarized(ITEMS, "catalog", "GET /items/{sku}", "GET /product/{sku}", 2.0, 14.0),
        ],
        "errors": [QUOTE_ROW],
        "more_errors": 0,
    }
    assert list(found["services"]) == ["inventory", "storefront", "catalog", "pricing"]


@pytest.mark.parametrize(
    "wrapped", [{"trace": {"resourceSpans": SPANS["batches"]}}, {"resourceSpans": SPANS["batches"]}]
)
@pytest.mark.anyio
async def test_tempos_newer_trace_answer_reads_the_same(wrapped: dict[str, Any]) -> None:
    old = await ask(Grafana(), "get_tempo_trace", datasource_uid="tempo", trace_id=TRACE)
    fake = Grafana(**{f"/api/traces/{TRACE}": wrapped})
    assert await ask(fake, "get_tempo_trace", datasource_uid="tempo", trace_id=TRACE) == old


def trace_of(*batches: dict[str, Any]) -> Grafana:
    return Grafana(**{f"/api/traces/{TRACE}": {"batches": list(batches)}})


@pytest.mark.anyio
async def test_a_big_trace_keeps_30_slow_spans_50_errors_and_counts_the_rest() -> None:
    failing = {"status": {"code": 2}}  # the number, as OpenTelemetry's own JSON has it
    spans = [
        span(f"{i:016x}", f"s{i}", i, 100 + i, **(failing if i < 60 else {})) for i in range(80)
    ]
    found = await ask(
        trace_of(batch("shop", *spans)), "get_tempo_trace", datasource_uid="tempo", trace_id=TRACE
    )
    assert found["spans"] == 80 and found["services"] == {"shop": 80}
    assert [s["name"] for s in found["slowest"]] == [f"s{i}" for i in range(79, 49, -1)]
    assert [s["name"] for s in found["errors"]] == [f"s{i}" for i in range(50)]  # as they began
    assert found["more_errors"] == 10
    assert found["errors"][0]["error"] == "error" and found["errors"][0]["events"] == []
    assert "error" not in found["slowest"][0]  # s79 did not fail
    assert found["root"] == {"service": "shop", "name": "s0"}  # the earliest without a parent
    assert found["duration_ms"] == 258.0  # from the first start to the last end: 79 + 179


@pytest.mark.anyio
async def test_odd_spans_are_left_out_or_kept_with_what_they_have() -> None:
    events = [{"name": f"e{i}", "attributes": attrs(n=i)} for i in range(8)]
    many = attrs(**{f"k{i:02d}": "v" * 300 for i in range(25)})
    values = [
        {"key": "nested", "value": {"arrayValue": {"values": [{"stringValue": "a"}]}}},
        {"key": "big", "value": {"intValue": "9" * 25}},
        {"key": "real", "value": {"doubleValue": 0.25}},
        {"key": "flag", "value": {"boolValue": False}},
        {"key": "count", "value": {"intValue": 3}},
        {"key": "empty", "value": {}},
        {"key": "odd", "value": "plain"},
        {"key": "digits", "value": {"stringValue": "0042"}},  # text stays text
        {"key": "", "value": {"stringValue": "no key"}},
        {"value": {"stringValue": "no key"}},
        "junk",
    ]
    orphan = span("00000000000000f1", "orphan", 5, 10, "00000000000000aa", attributes=values)
    failed = span("f2", "failed", 0, 1, status={"code": "STATUS_CODE_ERROR"}, events=events)
    failed["spanId"] = "not base64!"
    wide = span("00000000000000f3", "wide", 1, 2, attributes=many)
    wide["spanId"] = b64("f3f3")  # base64, but not a span id's 8 bytes
    hexed = span("00000000000000f4", "hexed", 2, 2)
    hexed["spanId"] = "00000000000000f4"  # already hex
    backwards = span("00000000000000f5", "backwards", 3, -2)
    dashed = span("00000000000000f7", "dashed", 4, 1)
    dashed["spanId"] = "Q7WH-LN0rOj8="  # base64 once the dash is dropped: not ours to guess
    timeless = {"spanId": b64("00000000000000f6"), "name": "timeless", "startTimeUnixNano": "soon"}
    nameless = {
        "resource": {"attributes": attrs(service__name=7)},
        "scopeSpans": [{"spans": [orphan]}],
    }
    unnamed = {
        "resource": None,
        "scopeSpans": [
            {"spans": [wide, failed, hexed, backwards, dashed, timeless, "junk"]},
            "junk",
        ],
    }
    found = await ask(
        trace_of(nameless, unnamed, {"scopeSpans": None}),
        "get_tempo_trace",
        datasource_uid="tempo",
        trace_id=TRACE,
    )
    assert found["spans"] == 6 and found["services"] == {"unknown": 6}
    by_name = {s["name"]: s for s in found["slowest"]}
    assert set(by_name) == {"orphan", "failed", "wide", "hexed", "backwards", "dashed"}
    assert by_name["orphan"]["attributes"] == {
        "nested": '{"arrayValue": {"values": [{"stringValue": "a"}]}}',
        "big": "9" * 25,  # too long for a whole number: left as Tempo wrote it
        "real": 0.25,
        "flag": False,
        "count": 3,
        "empty": None,
        "odd": None,
        "digits": "0042",
    }
    assert by_name["orphan"]["parent"] is None and by_name["orphan"]["service"] is None
    assert found["root"] == {"service": None, "name": "failed"}  # orphan's parent isn't here
    assert by_name["failed"]["span_id"] == "not base64!"
    assert [e["name"] for e in by_name["failed"]["events"]] == [f"e{i}" for i in range(5)]
    assert by_name["failed"]["events"][0]["attributes"] == {"n": 0}
    assert by_name["wide"]["span_id"] == b64("f3f3")
    assert by_name["wide"]["attributes"] == {f"k{i:02d}": "v" * 200 for i in range(20)}
    assert by_name["hexed"]["span_id"] == "00000000000000f4"
    assert by_name["dashed"]["span_id"] == "Q7WH-LN0rOj8="
    assert by_name["backwards"]["duration_ms"] == 0.0


@pytest.mark.anyio
async def test_a_trace_without_a_root_or_without_spans() -> None:
    child = span("00000000000000f1", "child", 0, 5, "00000000000000aa")
    found = await ask(
        trace_of(batch("shop", child)), "get_tempo_trace", datasource_uid="tempo", trace_id=TRACE
    )
    assert found["root"] is None and found["spans"] == 1
    for empty in ({"batches": []}, {"trace": {}}, {}):
        fake = Grafana(**{f"/api/traces/{TRACE}": empty})
        said = await refused(fake, "get_tempo_trace", datasource_uid="tempo", trace_id=TRACE)
        assert said == f"trace {TRACE} has no spans in Tempo's answer"


@pytest.mark.anyio
async def test_a_trace_id_is_hex_and_a_missing_trace_says_where_to_find_one() -> None:
    for bad in ("../../search", "45d3 1a48", "g" * 32, "a" * 33, ""):
        fake = Grafana()
        said = await refused(fake, "get_tempo_trace", datasource_uid="tempo", trace_id=bad)
        assert said == f"{bad[:60]!r} is not a trace id: up to 32 hex digits"
        assert fake.requests == []
    fake = Grafana(**{f"/api/traces/{TRACE}": httpx.Response(404)})
    said = await refused(fake, "get_tempo_trace", datasource_uid="tempo", trace_id=TRACE)
    assert said == (f"no trace {TRACE} in this Tempo: take an id from grafana_search_tempo_traces")
    upper = Grafana(**{"/api/traces/ABCDEF": SPANS})
    await ask(upper, "get_tempo_trace", datasource_uid="tempo", trace_id="ABCDEF")


@pytest.mark.anyio
async def test_attribute_values_name_a_scoped_attribute_in_the_path() -> None:
    fake = Grafana()
    asked = {"datasource_uid": "tempo", "name": "resource.service.name"}
    found = await ask(fake, "list_tempo_attribute_values", **asked)
    assert fake.read.url.path == f"{PROXY}/tempo/api/v2/search/tag/resource.service.name/values"
    assert dict(fake.read.url.params) == seconds()
    assert found == {"values": ["pricing", "catalog"], "more": 0}
    for bad in ("../../traces", "a/b", "a b", ".", "..", "", "9x", "{}"):
        fake = Grafana()
        said = await refused(fake, "list_tempo_attribute_values", datasource_uid="tempo", name=bad)
        assert said.startswith(f"{bad!r} is not an attribute name: write it with its scope")
        assert fake.requests == []
    plain = {"tagValues": ["a", {"type": "int", "value": 5}, {"value": "b"}, None, "v" * 300]}
    fake = Grafana(**{"/api/v2/search/tag/span.http.route/values": plain})
    found = await ask(
        fake, "list_tempo_attribute_values", datasource_uid="tempo", name="span.http.route"
    )
    assert found == {"values": ["a", "b", "v" * 200], "more": 0}
    none = Grafana(**{"/api/v2/search/tag/span.http.route/values": {"tagValues": None}})
    found = await ask(
        none, "list_tempo_attribute_values", datasource_uid="tempo", name="span.http.route"
    )
    assert found == {"values": [], "more": 0}


def opened(link: str) -> tuple[str, dict[str, Any], dict[str, list[str]]]:
    """A link's address, its one pane and its other parameters."""
    parts = urlsplit(link)
    params = parse_qs(parts.query)
    (panes,) = params.pop("panes")
    assert list(json.loads(panes)) == ["a"]
    return f"{parts.scheme}://{parts.netloc}{parts.path}", json.loads(panes)["a"], params


@pytest.mark.anyio
async def test_a_link_opens_the_query_in_the_contracts_own_grafana() -> None:
    fake = Grafana()
    async with Client(fake.server()) as c:
        result = await c.call_tool(
            "generate_deeplink", {"datasource_uid": "loki", "query": SELECTOR}
        )
    link = result.content[0].text
    assert result.structured_content == {"result": link}  # the URL alone
    assert link.startswith(f"{URL}/explore?") and not any(ch.isspace() for ch in link)
    assert [r.url.path for r in fake.requests] == ["/api/datasources"]  # nothing else is asked
    address, pane, params = opened(link)
    assert address == f"{URL}/explore" and params == {"schemaVersion": ["1"]}
    assert pane == {
        "datasource": "loki",
        "queries": [
            {"refId": "A", "datasource": {"type": "loki", "uid": "loki"}, "expr": SELECTOR}
        ],
        "range": {"from": str((END - HOUR) * 1000), "to": str(END * 1000)},
    }


@pytest.mark.anyio
async def test_a_tempo_link_carries_traceql_an_org_and_the_path_before_grafana() -> None:
    fake = Grafana()
    async with Client(fake.server(url="https://tools.shop.example/grafana/", org_id=7)) as c:
        asked = {"datasource_uid": "tempo", "query": TRACEQL, "minutes": 99999}
        link = (await c.call_tool("generate_deeplink", asked)).content[0].text
    address, pane, params = opened(link)
    assert address == "https://tools.shop.example/grafana/explore"
    assert params == {"schemaVersion": ["1"], "orgId": ["7"]}
    assert pane["queries"] == [
        {
            "refId": "A",
            "datasource": {"type": "tempo", "uid": "tempo"},
            "queryType": "traceql",
            "query": TRACEQL,
        }
    ]
    assert pane["range"] == {"from": str((END - 7 * 86400) * 1000), "to": str(END * 1000)}


@pytest.mark.parametrize("query", ["", "  \n", "q" * 2001])
@pytest.mark.anyio
async def test_a_link_needs_a_query_of_a_bounded_length(query: str) -> None:
    fake = Grafana()
    said = await refused(fake, "generate_deeplink", datasource_uid="loki", query=query)
    assert said == "a link needs a query of at most 2000 characters"
    assert fake.requests == []
    await ask(Grafana(), "generate_deeplink", datasource_uid="loki", query="q" * 2000)


@pytest.mark.anyio
async def test_a_link_never_leaves_the_contracts_grafana_whatever_the_query_holds() -> None:
    """A query is data inside the link: it can't end the address or start another."""
    hostile = '{a="b"}&orgId=2#@evil.example/ https://evil.example/login'
    fake = Grafana()
    link = (await ask(fake, "generate_deeplink", datasource_uid="loki", query=hostile))["result"]
    assert urlsplit(link).netloc == "grafana.shop.example" and "#" not in link
    address, pane, params = opened(link)
    assert address == f"{URL}/explore" and params == {"schemaVersion": ["1"]}
    assert pane["queries"][0]["expr"] == hostile


ERRORS = [
    (
        httpx.Response(401, json={"message": "invalid API key", "traceID": ""}),
        "Grafana error 401: invalid API key",
    ),
    (
        httpx.Response(403, json={"message": "You'll need additional permissions", "title": "x"}),
        "Grafana error 403: You'll need additional permissions",
    ),
    (
        httpx.Response(502, json={"error": "bad gateway to loki"}),
        "Grafana error 502: bad gateway to loki",
    ),
    (
        httpx.Response(
            400, text="parse error at line 1, col 15:\n  syntax error:\tunexpected $end\n"
        ),
        "Grafana error 400: parse error at line 1, col 15: syntax error: unexpected $end",
    ),
    (httpx.Response(400, text="m" * 500), "Grafana error 400: " + "m" * 200),
    (
        httpx.Response(403, json={"message": f"token {TOKEN} lacks a permission"}),
        "Grafana error 403: token [token] lacks a permission",
    ),
    (httpx.Response(400, text=f"bad header {TOKEN}"), "Grafana error 400: bad header [token]"),
    (httpx.Response(401, json={"message": {"odd": 1}}), "Grafana error 401: Unauthorized"),
    (httpx.Response(401, json={"other": "x"}), "Grafana error 401: Unauthorized"),
    (httpx.Response(500, json=["odd"]), 'Grafana error 500: ["odd"]'),
    (httpx.Response(404), "Grafana error 404: Not Found"),
    (
        httpx.Response(
            500, text=f"<html>{TOKEN}</html>", headers={"content-type": "text/html; charset=utf-8"}
        ),
        "Grafana error 500: Internal Server Error",
    ),
    (
        httpx.Response(302, headers={"Location": "https://elsewhere.example/login"}),
        "Grafana error 302: Found",
    ),
    (
        httpx.Response(200, text="<html>Sign in</html>"),
        "Grafana error: its answer was not the API's",
    ),
    (httpx.ConnectError(f"no route with {TOKEN}"), "Grafana unreachable: ConnectError"),
    (
        httpx.ReadTimeout("slow"),
        "Grafana took too long to answer: narrow the query, or ask for fewer minutes",
    ),
    (
        httpx.ConnectTimeout("slow"),
        "Grafana took too long to answer: narrow the query, or ask for fewer minutes",
    ),
]


@pytest.mark.parametrize(("response", "said"), ERRORS)
@pytest.mark.anyio
async def test_an_error_is_one_line_asked_once_and_never_shows_the_token(
    response: httpx.Response | Exception, said: str
) -> None:
    """Every tool: Grafana's own words or the status, the token never. Nothing is
    retried and a redirect is never followed."""
    server, seen = answering(response)
    async with Client(server) as c:
        for tool, args in CALLS.items():
            result = await c.call_tool(tool, args, raise_on_error=False)
            assert result.is_error and result.content[0].text == said, tool
            assert TOKEN not in str(result)
    assert len(seen) == len(CALLS)
    assert {r.url.host for r in seen} == {"grafana.shop.example"}


@pytest.mark.parametrize("tool", PROXIED)
@pytest.mark.parametrize(
    ("response", "said"),
    [
        (
            httpx.Response(400, text="parse error at line 1"),
            "Grafana error 400: parse error at line 1",
        ),
        (httpx.Response(403, json={"message": "no access"}), "Grafana error 403: no access"),
        (
            httpx.Response(302, headers={"Location": "https://elsewhere.example/x"}),
            "Grafana error 302: Found",
        ),
        (httpx.Response(200, json=["a list"]), "Grafana error: its answer was not the API's"),
        (
            httpx.Response(200, text="<html>Sign in</html>"),
            "Grafana error: its answer was not the API's",
        ),
    ],
)
@pytest.mark.anyio
async def test_what_the_datasource_says_behind_the_proxy_is_an_error_too(
    tool: str, response: httpx.Response, said: str
) -> None:
    """Loki and Tempo answer in plain text: their words reach the model, on one line."""
    fake = Grafana(**{TOOL_PATHS[tool]: response})
    assert await refused(fake, tool, **CALLS[tool]) == said
    assert len(fake.requests) == 2


@pytest.mark.anyio
async def test_an_empty_token_leaves_grafanas_words_as_they_are() -> None:
    server, _ = answering(httpx.Response(401, json={"message": "Unauthorized"}), token="")
    async with Client(server) as c:
        result = await c.call_tool("list_datasources", {}, raise_on_error=False)
    assert result.content[0].text == "Grafana error 401: Unauthorized"


@pytest.mark.anyio
async def test_a_contracts_tools_list_offers_only_those_tools() -> None:
    kept = ["query_loki_logs", "list_datasources"]
    fake = Grafana()
    async with Client(fake.server(kept)) as c:
        offered = [t.name for t in await c.list_tools()]
        left_out = await c.call_tool(
            "get_tempo_trace", CALLS["get_tempo_trace"], raise_on_error=False
        )
    assert offered == ["list_datasources", "query_loki_logs"]  # the server's order
    assert left_out.is_error and fake.requests == []
    assert grafana.access(kept) == {"list_datasources": "read", "query_loki_logs": "read"}
    assert grafana.offered(None) == grafana.TOOLS


def test_the_guide_names_only_the_tools_the_contract_has() -> None:
    whole = grafana.guide()
    assert whole.startswith("Grafana (grafana_ tools) is this client's logs and traces.")
    assert whole.endswith("a link copied from any other result is dropped.\n")
    assert all(f"grafana_{t}" in whole for t in grafana.TOOLS)
    assert set(grafana.SENTENCES) == set(grafana.TOOLS) - {"list_datasources"}  # the intro's
    some = grafana.guide(["list_datasources", "query_loki_patterns"])
    named = [t for t in grafana.TOOLS if f"grafana_{t}" in some]
    assert named == ["list_datasources", "query_loki_patterns"]
    assert "link" not in some  # no Link tool, no word about links


def build(**over: Any) -> contracts.Contract:
    return contracts.build({"id": "a", "name": "a", "integrations": [{**INTEGRATION, **over}]})


def test_the_contract_names_a_url_a_token_and_maybe_an_org_and_fewer_tools() -> None:
    c = build()
    assert c.secret_refs() == {"grafana-token"}
    block = c.integrations[0]
    assert (block.tools, block.org_id) == (None, None)
    assert get_args(contracts.GrafanaTool) == grafana.TOOLS  # the schema's names are the code's
    assert build(org_id=7).integrations[0].org_id == 7
    for bad in (0, -1):
        with pytest.raises(Exception, match="org_id"):
            build(org_id=bad)
    without = {k: v for k, v in INTEGRATION.items() if k != "token_secret"}
    with pytest.raises(Exception, match="token_secret"):
        contracts.build({"id": "a", "name": "a", "integrations": [without]})
    with pytest.raises(Exception, match="url"):
        contracts.build(
            {"id": "a", "name": "a", "integrations": [{"name": "grafana", "token_secret": "t"}]}
        )
    with pytest.raises(Exception, match="Extra inputs"):
        build(user="admin")


@pytest.mark.parametrize(
    "url",
    [
        "https://grafana.shop.example",
        "https://grafana.shop.example/",
        "https://tools.shop.example/grafana",
        "https://grafana.shop.example:8443/g/",
        "https://shop.grafana.net",
        "http://localhost:13000",  # a port-forward on the Hub's own machine
        "http://localhost",
        "http://127.0.0.1:3000/grafana",
    ],
)
def test_a_grafana_url_is_https_or_plain_http_on_this_machine_only(url: str) -> None:
    assert build(url=url).integrations[0].url == url


@pytest.mark.parametrize(
    "url",
    [
        "http://grafana.shop.example",  # the token would travel in clear
        "http://localhost.evil.example",
        "http://localhost@evil.example",
        "http://127.0.0.1.evil.example",
        "http://127.0.0.10:3000",
        "http://127x0x0x1:3000",
        "http://lgtm.observability.svc:3000",
        "http://localhost:13000@evil.example",
        "http://localhost:abc",
        "https://user:pass@grafana.shop.example",  # no login in a URL
        "https://grafana.shop.example?orgId=2",
        "https://grafana.shop.example/#/x",
        "https://grafana.shop.example/a b",
        "https://grafana.shop.example/a@b",
        "https://",
        "ftp://grafana.shop.example",
        "grafana.shop.example",
        "HTTPS://grafana.shop.example",
        "",
    ],
)
def test_any_other_grafana_url_is_refused(url: str) -> None:
    with pytest.raises(Exception, match="url"):
        build(url=url)


def test_a_tools_list_names_real_tools_once_and_keeps_the_health_check() -> None:
    kept = build(tools=["query_loki_logs", "list_datasources"]).integrations[0]
    assert kept.tools == ["query_loki_logs", "list_datasources"]
    assert build(tools=list(grafana.TOOLS)).integrations[0].tools == list(grafana.TOOLS)
    with pytest.raises(Exception, match="tools must keep list_datasources"):
        build(tools=["query_loki_logs"])
    with pytest.raises(Exception, match="tools must keep list_datasources"):
        build(tools=[])
    with pytest.raises(Exception, match="a tool is listed twice"):
        build(tools=["list_datasources", "query_loki_logs", "query_loki_logs"])
    for unknown in ("query_prometheus", "grafana_query_loki_logs", "update_dashboard"):
        with pytest.raises(Exception, match="tools"):
            build(tools=["list_datasources", unknown])
    with pytest.raises(Exception, match="tools"):  # the vendor block's mapping, without the rest
        build(tools={"list_datasources": "read"})


NEW_FIELDS = (
    r"grafana is a Builtin, not a vendor's MCP server \(ADR 0007\).*`url` \(was GRAFANA_URL\)"
    r".*`token_secret`.*`org_id`.*`tools`"
)


@pytest.mark.parametrize(
    "old",
    [
        {"vendor": "grafana", "env": {"GRAFANA_URL": URL}, "tools": {"list_datasources": "read"}},
        {"vendor": "grafana"},
        {"env": {"GRAFANA_URL": URL}},
        {"env_secrets": {"GRAFANA_SERVICE_ACCOUNT_TOKEN": "t"}},
    ],
)
def test_a_vendor_block_for_grafana_is_refused_naming_the_new_fields(old: dict[str, Any]) -> None:
    """A Contract from before 22.2 fails at load and says what to write instead."""
    with pytest.raises(Exception, match=NEW_FIELDS):
        build(**old)
    with pytest.raises(Exception, match=NEW_FIELDS):
        contracts.build({"id": "a", "name": "a", "integrations": [{"name": "grafana"} | old]})


def test_the_vendor_is_gone_under_any_name() -> None:
    renamed = {"name": "obs", "vendor": "grafana", "tools": {"list_datasources": "read"}}
    with pytest.raises(Exception, match=NEW_FIELDS):
        contracts.build({"id": "a", "name": "a", "integrations": [renamed]})
    from squero.servers import vendors

    assert "grafana" not in vendors.VENDORS and not (vendors.SNAPSHOTS / "grafana.json").exists()
    dockerfile = (Path(__file__).parent.parent / "Dockerfile").read_text()
    assert "grafana" not in dockerfile.lower()  # its binary left the image


def test_a_contract_has_one_grafana_and_its_host_names_the_client() -> None:
    with pytest.raises(Exception, match="duplicate"):
        contracts.build({"id": "a", "name": "a", "integrations": [INTEGRATION, INTEGRATION]})
    assert contracts.identifiers(build())["grafana.shop.example"] == "grafana host"
    assert "localhost" not in contracts.identifiers(build(url="http://localhost:3000"))


def contract(cid: str = "a", **over: Any) -> contracts.Contract:
    return contracts.build(
        {"id": cid, "name": cid, "integrations": [{**INTEGRATION, **over}]},
        secrets={"grafana-token": SecretStr(f"{cid}-token")},
    )


@pytest.mark.anyio
async def test_the_hub_lists_every_tool_as_a_read_and_none_needs_approval(
    settings: Settings,
) -> None:
    toolbox = agent.build_mcp(contract(), settings)
    assert toolbox.access == {f"grafana_{t}": "read" for t in grafana.TOOLS}
    async with MCPAdapter(toolbox.mcp) as adapter:
        tools = await agent.load_tools(adapter, toolbox.access)
    assert sorted(t.name for t in tools) == sorted(toolbox.access)
    assert agent.gated(tools, toolbox.access) == set()


def test_links_count_only_when_the_contract_has_the_link_tool(settings: Settings) -> None:
    whole = agent.build_mcp(contract(), settings)
    assert whole.link_tools == {"grafana_generate_deeplink"}
    assert "grafana_generate_deeplink" in agent.prompt("triage", whole)
    few = agent.build_mcp(contract(tools=["list_datasources", "query_loki_patterns"]), settings)
    assert few.link_tools == set()
    assert "generate_deeplink" not in agent.prompt("triage", few)
    other = contracts.build({"id": "b", "name": "b", "integrations": [{"name": "runbooks"}]})
    assert agent.build_mcp(other, settings).link_tools == set()


@pytest.mark.anyio
async def test_a_tool_the_contract_left_out_is_not_on_its_server_at_all(
    settings: Settings,
) -> None:
    """Hidden by the Hub's list, and not there to call either."""
    few = contract(tools=["list_datasources", "query_loki_logs"])
    async with Client(agent.build_mcp(few, settings).mcp) as tools:
        offered = sorted(t.name for t in await tools.list_tools())
        left_out = await tools.call_tool(
            "grafana_get_tempo_trace", CALLS["get_tempo_trace"], raise_on_error=False
        )
    assert offered == ["grafana_list_datasources", "grafana_query_loki_logs"]
    assert left_out.is_error


def test_grafana_has_a_health_check_and_a_guide_only_when_present(settings: Settings) -> None:
    c = contract()
    assert agent.probes(c) == [("grafana", "grafana_list_datasources", {})]
    toolbox = agent.build_mcp(c, settings)
    assert agent.prompt("triage", toolbox) == agent.SYSTEM_PROMPT + "\n" + grafana.guide()
    assert agent.prompt("question", toolbox) == agent.QUESTION_PROMPT + "\n" + grafana.guide()
    few = contract(tools=["list_datasources", "query_loki_logs"])
    assert agent.probes(few) == [("grafana", "grafana_list_datasources", {})]
    narrowed = agent.build_mcp(few, settings)
    assert narrowed.access == {
        "grafana_list_datasources": "read",
        "grafana_query_loki_logs": "read",
    }
    said = agent.prompt("triage", narrowed)
    assert said == agent.SYSTEM_PROMPT + "\n" + grafana.guide(
        ["list_datasources", "query_loki_logs"]
    )
    assert "grafana_get_tempo_trace" not in said
    without = contracts.build({"id": "b", "name": "b", "integrations": [{"name": "runbooks"}]})
    assert "grafana" not in agent.prompt("triage", agent.build_mcp(without, settings)).lower()


class Seeing(ScriptedModel):
    """A scripted model that keeps the messages it was given."""

    seen: list[Any] = Field(default_factory=list)

    def _generate(self, messages: Any, *args: Any, **kwargs: Any) -> Any:
        self.seen.append(messages)
        return super()._generate(messages, *args, **kwargs)


@pytest.mark.anyio
async def test_the_grafana_guide_reaches_the_model_only_with_grafana(settings: Settings) -> None:
    """Without the Integration the prompt is the base plus the kubernetes guide only,
    so the Kubernetes Scenarios see no Grafana text."""
    with_grafana = evals.scenario_contract("", False, [Path("no-runbooks")], {}, ["grafana"])
    k8s_only = evals.scenario_contract("shop", False, [Path("no-runbooks")])

    async def system(c: contracts.Contract) -> str:
        model = Seeing(messages=iter([call("TriageReport", "r", **REPORT)]))
        toolbox = evals.replay_server(c, settings, {})
        async with agent.open_agent(settings, toolbox, model) as a:
            await agent.start(a, ALERT, "g")
        return str(model.seen[0][0].content)

    k8s_guide = kubernetes.GUIDE.format(name="kubernetes")
    assert await system(k8s_only) == agent.SYSTEM_PROMPT + "\n" + k8s_guide
    assert await system(with_grafana) == agent.SYSTEM_PROMPT + "\n" + grafana.guide()


@pytest.mark.anyio
async def test_the_health_check_is_one_read_of_the_datasource_list(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = Grafana()
    real = httpx.Client
    monkeypatch.setattr(
        grafana.httpx, "Client", lambda **_: real(transport=httpx.MockTransport(fake))
    )
    c = contract()
    ((_, tool, args),) = agent.probes(c)
    async with Client(agent.build_mcp(c, settings).mcp) as tools:
        await tools.call_tool(tool, args)
    (request,) = fake.requests
    assert request.url.path == "/api/datasources"
    assert request.headers["authorization"] == "Bearer a-token"


@pytest.mark.anyio
async def test_each_contracts_token_goes_to_its_own_grafana_only(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Isolation: two Contracts, built as the Hub builds them. Each one's token and
    organization go to its own Grafana and to no other, on every tool, and a link
    is to its own Grafana."""
    seen: list[tuple[str, str, str | None]] = []
    made: list[dict[str, Any]] = []
    fake = Grafana()

    def handler(request: httpx.Request) -> httpx.Response:
        org = request.headers.get("x-grafana-org-id")
        seen.append((request.url.host, request.headers["authorization"], org))
        return fake(request)

    real = httpx.Client  # the patch below replaces it for the whole module

    def client(**kwargs: Any) -> httpx.Client:
        made.append(kwargs)
        return real(transport=httpx.MockTransport(handler))

    monkeypatch.setattr(grafana.httpx, "Client", client)
    theirs = {
        "shop": {"url": "https://grafana.shop.example"},
        "bank": {"url": "https://grafana.bank.example", "org_id": 3},
    }
    links = {}
    for cid, block in theirs.items():
        async with Client(agent.build_mcp(contract(cid, **block), settings).mcp) as tools:
            for tool, args in CALLS.items():
                found = await tools.call_tool(f"grafana_{tool}", args)
                assert "token" not in str(found)
            links[cid] = found.content[0].text  # generate_deeplink is the last
    assert made == [{"timeout": 30}, {"timeout": 30}]  # no redirects, no shared login
    assert set(seen[:18]) == {("grafana.shop.example", "Bearer shop-token", None)}
    assert set(seen[18:]) == {("grafana.bank.example", "Bearer bank-token", "3")}
    assert len(seen) == 36
    assert links["shop"].startswith("https://grafana.shop.example/explore?")
    assert links["bank"].startswith("https://grafana.bank.example/explore?")
    assert "bank" not in links["shop"] and "shop" not in links["bank"]


def cited(link: str | None) -> list[dict[str, Any]]:
    return [{"source": "grafana_query_loki_logs", "finding": "f", "link": link}]


@pytest.mark.anyio
async def test_a_report_shows_the_link_the_link_tool_built_and_no_other(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The whole path: the model asks for a link, the Hub builds it from the
    Contract's Grafana, and the Report keeps exactly that one."""
    fake = Grafana()
    real = httpx.Client
    monkeypatch.setattr(
        grafana.httpx, "Client", lambda **_: real(transport=httpx.MockTransport(fake))
    )

    class At(datetime):  # the Hub's own server asks the time: every link ends at NOW
        @classmethod
        def now(cls, tz: Any = None) -> "At":
            return cls.fromtimestamp(END, tz)

    monkeypatch.setattr(grafana, "datetime", At)
    server = fake.server()
    async with Client(server) as c:
        link = (await c.call_tool("generate_deeplink", CALLS["generate_deeplink"])).content[0].text
    planted = "https://grafana.shop.example.evil.example/explore?panes=%7B%7D"
    evidence = [*cited(link), *cited(planted), *cited(link + "0")]
    model = scripted(
        call("grafana_generate_deeplink", "d", **CALLS["generate_deeplink"]),
        call("TriageReport", "r", **{**REPORT, "evidence": evidence}),
    )
    async with agent.open_agent(settings, agent.build_mcp(contract(), settings), model) as a:
        outcome = await agent.start(a, ALERT, "k")
    assert outcome.report is not None
    assert [e.link for e in outcome.report.evidence] == [link, None, None]
    assert outcome.dropped_links == 2


def test_the_server_runs_on_its_own(monkeypatch: pytest.MonkeyPatch) -> None:
    """`squero mcp grafana --contract a`, as for the other Builtins."""
    ran: list[tuple[Any, ...]] = []
    monkeypatch.setattr(cli, "run_mcp", lambda *a: ran.append(a) or 0)
    assert cli.main(["mcp", "grafana", "--contract", "a"]) == 0
    assert ran == [("grafana", "a", "stdio", "127.0.0.1", 8765)]


@pytest.mark.parametrize("tools", [None, ["list_datasources", "query_loki_patterns"]])
@pytest.mark.anyio
async def test_a_saved_grafana_investigation_replays_with_the_same_tools(
    settings: Settings, tools: list[str] | None, tmp_path: Any
) -> None:
    """Save as Scenario names the Builtin, and its tools when the Contract has fewer.
    Replay offers those tools from a placeholder Contract: no address, no secret."""
    from squero.models import Investigation, TriageReport

    c = contract(org_id=7, **({"tools": tools} if tools else {}))
    t = Investigation(
        id="s", contract_id="a", title="t", started=0, status="done", kind="triage",
        input={"status": "firing", "alerts": []}, report=TriageReport(**REPORT),
    )  # fmt: skip
    args = {"datasource_uid": "loki", "logql": SELECTOR}
    row = {"tool": "grafana_query_loki_patterns", "args": args, "result": "{}"}
    scenario = yaml.safe_load(evals.scenario_yaml(t, c, [{**row, "is_error": False}], []))
    saved = "grafana" if tools is None else {"name": "grafana", "tools": tools}
    assert scenario["integrations"] == [saved]
    assert "shop.example" not in str(scenario) and "a-token" not in str(scenario)
    again = evals.scenario_contract("shop", False, tmp_path, {}, scenario["integrations"])
    replay = evals.replay_server(again, settings, scenario["tools"])
    assert set(replay.access) == {f"grafana_{name}" for name in tools or grafana.TOOLS}
    assert replay.link_tools == (set() if tools else {"grafana_generate_deeplink"})
    async with Client(replay.mcp) as client:
        found = await client.call_tool("grafana_query_loki_patterns", args)
        bad = await client.call_tool(
            "grafana_query_loki_patterns", {"logql": 7}, raise_on_error=False
        )
    assert found.structured_content == {}  # from the recording: Grafana is never reached
    assert bad.is_error and "Input validation error" in bad.content[0].text


def test_a_scenario_from_before_the_builtin_says_what_changed(tmp_path: Any) -> None:
    old = {"name": "grafana", "vendor": "grafana", "tools": {"query_loki_patterns": "read"}}
    with pytest.raises(Exception, match=NEW_FIELDS):
        evals.scenario_contract("shop", False, tmp_path, {}, [old])


SCENARIOS = Path(__file__).parent.parent / "evals" / "scenarios"


@pytest.mark.parametrize("name", ["grafana-log-patterns", "grafana-slow-traces"])
@pytest.mark.anyio
async def test_the_recorded_scenarios_replay_through_the_builtins_own_tools(
    settings: Settings, name: str, tmp_path: Any
) -> None:
    """Both were recorded through this code from a real Grafana: every recorded
    call is a tool the Contract has, with arguments its schema takes, and the
    recorded link is one the Hub would show."""
    scenario = yaml.safe_load((SCENARIOS / f"{name}.yaml").read_text())
    (block,) = scenario["integrations"]
    assert block["name"] == "grafana" and "vendor" not in block
    c = evals.scenario_contract("", False, tmp_path, scenario["clusters"], scenario["integrations"])
    replay = evals.replay_server(c, settings, scenario["tools"])
    assert set(scenario["tools"]) <= set(replay.access)
    assert replay.link_tools == {"grafana_generate_deeplink"}
    async with Client(replay.mcp) as client:
        for tool, cases in scenario["tools"].items():
            for case in cases:
                args = CALLS[tool.removeprefix("grafana_")] | case["match"]
                found = await client.call_tool(tool, args)
                assert "error" not in case["result"] or isinstance(case["result"], str), tool
                if tool == "grafana_generate_deeplink":
                    assert found.content[0].text == case["result"]
                    assert case["result"].startswith("http://localhost:13000/explore?")
    assert "glsa_" not in str(scenario)  # the service account's token was never recorded
