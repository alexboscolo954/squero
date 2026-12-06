"""The Datadog Builtin (slice 22.1b): the Contract's Datadog organization as Evidence,
read through Datadog's API by the Hub's own code (ADR 0007). Answers are synthetic,
in the shapes Datadog's API reference documents."""

import json
from datetime import UTC, datetime
from typing import Any, get_args

import httpx
import pytest
import yaml
from fastmcp import Client
from langchain.mcp import MCPAdapter
from pydantic import SecretStr

from squero import agent, cli, contracts, evals
from squero.config import Settings
from squero.servers import datadog
from tests.conftest import REPORT

SITE = "datadoghq.eu"
TOKEN = "synthetic-access-token-0001"
NOW = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)
END_MS = int(NOW.timestamp() * 1000)
HOUR_MS = 60 * 60 * 1000
INTEGRATION = {"name": "datadog", "site": SITE, "token_secret": "datadog-token"}

MONITORS = {
    "counts": {"status": [{"count": 1, "name": "Alert"}]},
    "metadata": {"page": 0, "page_count": 1, "per_page": 50, "total_count": 7},
    "monitors": [
        {
            "id": 2738266,
            "name": "checkout error rate",
            "status": "Alert",
            "type": "query alert",
            "query": "sum(last_5m):sum:trace.http.request.errors{service:checkout} > 5",
            "tags": ["service:checkout", "team:shop"],
            "scopes": ["env:prod"],
            "last_triggered_ts": 1796558400,
            "org_id": 1234,
            "creator": {"handle": "someone@example.com", "name": "Someone"},
            "notifications": [{"handle": "slack-shop", "name": "slack"}],
        }
    ],
}
LOGS = {
    "data": [
        {
            "id": "AAAAAXGLdD0AAABPV-5whqgB",
            "type": "log",
            "attributes": {
                "timestamp": "2026-12-06T11:58:03.119Z",
                "status": "error",
                "service": "checkout",
                "host": "checkout-7d9f-x2x",
                "message": "payment failed: fraud-check refused the connection",
                "attributes": {"http": {"status_code": 502}, "error": {"kind": "ConnectError"}},
                "tags": ["env:prod", "team:shop"],
            },
        }
    ],
    "links": {"next": "https://api.datadoghq.eu/api/v2/logs/events?page[cursor]=abc"},
    "meta": {"elapsed": 132, "page": {"after": "abc"}, "request_id": "r1", "status": "done"},
}
LOG_BUCKETS = {
    "data": {
        "buckets": [
            {"by": {"service": "checkout", "status": "error"}, "computes": {"c0": 412}},
            {"by": {"service": "cart", "status": "error"}, "computes": {"c0": 3}},
        ]
    },
    "meta": {"elapsed": 40, "request_id": "r2", "status": "done"},
}
SERIES = {
    "status": "ok",
    "res_type": "time_series",
    "from_date": END_MS - HOUR_MS,
    "to_date": END_MS,
    "group_by": ["host"],
    "series": [
        {
            "metric": "system.cpu.user",
            "expression": "avg:system.cpu.user{service:checkout,host:a}",
            "scope": "host:a,service:checkout",
            "interval": 60,
            "length": 2,
            "pointlist": [[END_MS - 120_000, 41.5], [END_MS - 60_000, 97.25]],
            "unit": [{"family": "percentage", "name": "percent", "short_name": "%"}, None],
        }
    ],
}
METRICS = {
    "data": [
        {"id": "system.cpu.user", "type": "metrics"},
        {"id": "Checkout.Orders.Count", "type": "manage_tags", "attributes": {"tags": ["env"]}},
        {"id": "checkout.latency", "type": "metrics"},
    ],
    "meta": {"pagination": {"next_cursor": None, "limit": 10000, "type": "cursor_limit"}},
}
SPANS = {
    "data": [
        {
            "id": "AQAAAYq0S",
            "type": "spans",
            "attributes": {
                "start_timestamp": "2026-12-06T11:57:01.000Z",
                "end_timestamp": "2026-12-06T11:57:03.250Z",
                "service": "checkout",
                "resource_name": "POST /pay",
                "type": "web",
                "env": "prod",
                "host": "checkout-7d9f-x2x",
                "trace_id": "5731027434206469342",
                "span_id": "8206164839414203573",
                "parent_id": "0",
                "attributes": {"status": "error", "duration": 2250000000},
                "custom": {"http": {"status_code": "502"}},
                "tags": ["env:prod"],
            },
        }
    ],
    "meta": {"elapsed": 80, "page": {}, "request_id": "r3", "status": "done"},
}
SPAN_BUCKETS = {
    "data": [
        {
            "id": "b1",
            "type": "bucket",
            "attributes": {"by": {"resource_name": "POST /pay"}, "compute": {"c0": 2250000000}},
        },
        {
            "id": "b2",
            "type": "bucket",
            "attributes": {"by": {"resource_name": "GET /cart"}, "compute": {"c0": 41000000}},
        },
    ],
    "meta": {"elapsed": 55, "request_id": "r4", "status": "done"},
}
EVENTS = {
    "data": [
        {
            "id": "AAAAAY",
            "type": "event",
            "attributes": {
                "timestamp": "2026-12-06T11:40:00.000Z",
                "message": "Deployed checkout 2.14.0 to prod",
                "tags": ["service:checkout", "env:prod"],
                "attributes": {
                    "title": "Deploy: checkout 2.14.0",
                    "status": "info",
                    "service": "checkout",
                    "source_type_name": "kubernetes",
                    "timestamp": END_MS - 20 * 60_000,
                },
            },
        }
    ],
    "meta": {"elapsed": 12, "page": {}, "request_id": "r5", "status": "done"},
}
ANSWERS = {
    "/api/v1/monitor/search": MONITORS,
    "/api/v2/logs/events/search": LOGS,
    "/api/v2/logs/analytics/aggregate": LOG_BUCKETS,
    "/api/v1/query": SERIES,
    "/api/v2/metrics": METRICS,
    "/api/v2/spans/events/search": SPANS,
    "/api/v2/spans/analytics/aggregate": SPAN_BUCKETS,
    "/api/v2/events/search": EVENTS,
}
# One call of every tool, with the arguments it can't do without.
CALLS: dict[str, dict[str, Any]] = {
    "search_monitors": {},
    "search_logs": {"query": "service:checkout"},
    "aggregate_logs": {"query": "status:error"},
    "query_metrics": {"query": "avg:system.cpu.user{*}"},
    "search_metrics": {},
    "search_spans": {"query": "service:checkout"},
    "aggregate_spans": {"query": "service:checkout"},
    "search_events": {},
}


class Datadog:
    """A fake organization: records every request and answers each path with its
    documented shape, whatever was asked."""

    def __init__(self, **answers: Any) -> None:
        self.requests: list[httpx.Request] = []
        self.answers = ANSWERS | {f"/api/{k.replace('__', '/')}": v for k, v in answers.items()}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return httpx.Response(200, json=self.answers[request.url.path])

    def server(self, tools: list[str] | None = None, site: str = SITE) -> Any:
        http = httpx.Client(transport=httpx.MockTransport(self))
        return datadog.build_server(site, SecretStr(TOKEN), tools, http, now=lambda: NOW)

    def body(self, index: int = -1) -> Any:
        return json.loads(self.requests[index].content)


def answering(response: httpx.Response | Exception, token: str = TOKEN) -> tuple[Any, list[Any]]:
    """A server whose Datadog always answers `response`, and the requests it got. Its
    client would follow a redirect: the server must say not to."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if isinstance(response, Exception):
            raise response
        return response

    http = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)
    return datadog.build_server(SITE, SecretStr(token), None, http, now=lambda: NOW), seen


async def ask(fake: Datadog, tool: str, **args: Any) -> dict[str, Any]:
    async with Client(fake.server()) as c:
        result = await c.call_tool(tool, args)
    assert TOKEN not in str(result)
    return dict(result.structured_content)


def window(query: str, minutes: int = 60) -> dict[str, str]:
    return {"query": query, "from": str(END_MS - minutes * 60_000), "to": str(END_MS)}


@pytest.mark.anyio
async def test_eight_tools_and_every_one_claims_to_be_a_read() -> None:
    """A tool that doesn't claim read-only is interrupted for approval."""
    async with Client(Datadog().server()) as c:
        tools = {t.name: t.annotations.read_only_hint for t in await c.list_tools()}
    assert tools == dict.fromkeys(datadog.TOOLS, True)
    assert datadog.access() == dict.fromkeys(datadog.TOOLS, "read")
    assert set(CALLS) == set(datadog.TOOLS) and len(datadog.TOOLS) == 8


@pytest.mark.parametrize("tool", datadog.TOOLS)
@pytest.mark.anyio
async def test_every_request_goes_to_the_sites_api_host_with_the_token_as_a_bearer(
    tool: str,
) -> None:
    """The Hub writes the request: the host is api.<site>, over https, and the token
    is in the Authorization header only."""
    fake = Datadog()
    await ask(fake, tool, **CALLS[tool])
    (request,) = fake.requests
    assert (request.url.scheme, request.url.host, request.url.port) == (
        "https",
        "api.datadoghq.eu",
        None,
    )
    assert request.headers["authorization"] == f"Bearer {TOKEN}"
    assert request.headers["accept"] == "application/json"
    assert TOKEN not in str(request.url) and TOKEN.encode() not in request.content
    assert "dd-api-key" not in request.headers and "dd-application-key" not in request.headers


@pytest.mark.anyio
async def test_search_monitors_asks_the_monitor_search_and_keeps_what_matters() -> None:
    fake = Datadog()
    found = await ask(fake, "search_monitors", query="status:alert")
    (request,) = fake.requests
    assert request.method == "GET" and request.url.path == "/api/v1/monitor/search"
    assert dict(request.url.params) == {"page": "0", "per_page": "50", "query": "status:alert"}
    assert request.content == b""
    assert found == {
        "total": 7,  # Datadog's count, not the page's
        "monitors": [
            {
                "id": 2738266,
                "name": "checkout error rate",
                "status": "Alert",
                "type": "query alert",
                "query": "sum(last_5m):sum:trace.http.request.errors{service:checkout} > 5",
                "tags": ["service:checkout", "team:shop"],
                "groups": ["env:prod"],
                "last_triggered": "2026-12-06T12:00:00Z",  # its seconds, as a time
            }
        ],
    }
    assert "someone@example.com" not in str(found)  # who made it is no Evidence


@pytest.mark.parametrize(
    ("asked", "params"),
    [
        ({}, {"page": "0", "per_page": "50"}),  # no query: every monitor
        ({"query": "  "}, {"page": "0", "per_page": "50"}),
        ({"limit": 0}, {"page": "0", "per_page": "1"}),
        ({"limit": 100}, {"page": "0", "per_page": "100"}),
        ({"limit": 5000}, {"page": "0", "per_page": "100"}),
    ],
)
@pytest.mark.anyio
async def test_monitor_search_bounds_its_page(
    asked: dict[str, Any], params: dict[str, str]
) -> None:
    fake = Datadog()
    await ask(fake, "search_monitors", **asked)
    assert dict(fake.requests[0].url.params) == params


@pytest.mark.anyio
async def test_monitors_without_a_total_are_counted_and_odd_fields_are_empty() -> None:
    odd = {"id": "x", "name": 7, "status": None, "tags": "a", "last_triggered_ts": True}
    fake = Datadog(
        v1__monitor__search={"monitors": [odd, "not a monitor", MONITORS["monitors"][0]]}
    )
    found = await ask(fake, "search_monitors")
    assert found["total"] == 2
    assert found["monitors"][0] == {
        "id": None,
        "name": None,
        "status": None,
        "type": None,
        "query": None,
        "tags": [],
        "groups": [],
        "last_triggered": None,
    }
    assert found["monitors"][1]["id"] == 2738266
    never = Datadog(v1__monitor__search={"monitors": [{"last_triggered_ts": 10**30}]})
    listed = await ask(never, "search_monitors")  # a number that is no time
    assert listed["monitors"][0]["last_triggered"] is None


@pytest.mark.anyio
async def test_search_logs_posts_its_own_body_around_the_models_query() -> None:
    fake = Datadog()
    found = await ask(fake, "search_logs", query="service:checkout status:error")
    (request,) = fake.requests
    assert request.method == "POST" and request.url.path == "/api/v2/logs/events/search"
    assert dict(request.url.params) == {}
    assert fake.body() == {
        "filter": window("service:checkout status:error"),
        "sort": "-timestamp",
        "page": {"limit": 50},
    }
    assert found == {
        "logs": [
            {
                "timestamp": "2026-12-06T11:58:03.119Z",
                "status": "error",
                "service": "checkout",
                "host": "checkout-7d9f-x2x",
                "message": "payment failed: fraud-check refused the connection",
                "attributes": '{"http": {"status_code": 502}, "error": {"kind": "ConnectError"}}',
                "tags": ["env:prod", "team:shop"],
            }
        ],
        "more": True,  # Datadog gave a cursor: there are older rows
    }


@pytest.mark.parametrize("tool", ["search_logs", "search_spans", "search_events"])
@pytest.mark.parametrize(
    ("asked", "minutes", "limit"),
    [
        ({"minutes": 0}, 1, 50),
        ({"minutes": -5}, 1, 50),
        ({"minutes": 7 * 24 * 60}, 7 * 24 * 60, 50),
        ({"minutes": 7 * 24 * 60 + 1}, 7 * 24 * 60, 50),  # never more than 7 days back
        ({"limit": 0}, 60, 1),
        ({"limit": 100}, 60, 100),
        ({"limit": 101}, 60, 100),
    ],
)
@pytest.mark.anyio
async def test_a_search_stays_within_7_days_and_100_rows(
    tool: str, asked: dict[str, int], minutes: int, limit: int
) -> None:
    fake = Datadog()
    await ask(fake, tool, **({"query": "q", "minutes": 60} | asked))
    body = fake.body()
    body = body["data"]["attributes"] if tool == "search_spans" else body
    assert body == {"filter": window("q", minutes), "sort": "-timestamp", "page": {"limit": limit}}


@pytest.mark.anyio
async def test_a_long_message_and_long_attributes_are_cut_and_tags_capped() -> None:
    log = {
        "attributes": {
            "message": "m" * 1500,
            "attributes": {"stack": "s" * 2000},
            "tags": [f"t:{i}" for i in range(40)] + [7],
        }
    }
    fake = Datadog(v2__logs__events__search={"data": [log, {"attributes": "odd"}, None]})
    found = await ask(fake, "search_logs", query="*")
    first, odd = found["logs"]
    assert first["message"].startswith("m" * 1000 + "\n...[truncated 500 chars]")
    assert len(first["attributes"]) == 500
    assert first["tags"] == [f"t:{i}" for i in range(20)]
    assert odd == {
        "timestamp": None,
        "status": None,
        "service": None,
        "host": None,
        "message": "",
        "attributes": None,
        "tags": [],
    }
    assert found["more"] is False


@pytest.mark.parametrize(
    ("tool", "path", "key"),
    [
        ("search_logs", "v2__logs__events__search", "logs"),
        ("search_spans", "v2__spans__events__search", "spans"),
        ("search_events", "v2__events__search", "events"),
        ("aggregate_logs", "v2__logs__analytics__aggregate", "buckets"),
        ("aggregate_spans", "v2__spans__analytics__aggregate", "buckets"),
    ],
)
@pytest.mark.anyio
async def test_a_timeout_inside_datadog_is_said_not_hidden(tool: str, path: str, key: str) -> None:
    """Datadog answers 200 with some of the rows: the model must not read it as all."""
    fake = Datadog(**{path: {"data": [], "meta": {"status": "timeout"}}})
    found = await ask(fake, tool, query="q")
    assert found[key] == []
    assert found["partial"].startswith("Datadog timed out")
    assert "partial" not in await ask(Datadog(), tool, query="q")


@pytest.mark.anyio
async def test_aggregate_logs_counts_by_facets_the_largest_groups_first() -> None:
    fake = Datadog()
    found = await ask(fake, "aggregate_logs", query="status:error", group_by=["service", "status"])
    (request,) = fake.requests
    assert request.method == "POST" and request.url.path == "/api/v2/logs/analytics/aggregate"
    sort = {"type": "measure", "aggregation": "count", "order": "desc"}
    assert fake.body() == {
        "filter": window("status:error"),
        "compute": [{"aggregation": "count", "type": "total"}],
        "group_by": [
            {"facet": "service", "limit": 20, "sort": sort},
            {"facet": "status", "limit": 20, "sort": sort},
        ],
    }
    assert found == {
        "buckets": [
            {"by": {"service": "checkout", "status": "error"}, "value": 412},
            {"by": {"service": "cart", "status": "error"}, "value": 3},
        ],
        "more": 0,
    }


@pytest.mark.anyio
async def test_aggregate_spans_wraps_the_same_request_and_reads_compute() -> None:
    """Spans answer under `compute` and inside `attributes`; logs under `computes`."""
    fake = Datadog()
    found = await ask(
        fake,
        "aggregate_spans",
        query="service:checkout",
        group_by=["resource_name"],
        aggregation="pc95",
        measure="@duration",
        minutes=30,
    )
    (request,) = fake.requests
    assert request.method == "POST" and request.url.path == "/api/v2/spans/analytics/aggregate"
    sort = {"type": "measure", "aggregation": "pc95", "order": "desc", "metric": "@duration"}
    assert fake.body() == {
        "data": {
            "type": "aggregate_request",
            "attributes": {
                "filter": window("service:checkout", 30),
                "compute": [{"aggregation": "pc95", "type": "total", "metric": "@duration"}],
                "group_by": [{"facet": "resource_name", "limit": 20, "sort": sort}],
            },
        }
    }
    assert found == {
        "buckets": [
            {"by": {"resource_name": "POST /pay"}, "value": 2250000000},
            {"by": {"resource_name": "GET /cart"}, "value": 41000000},
        ],
        "more": 0,
    }


@pytest.mark.parametrize("tool", ["aggregate_logs", "aggregate_spans"])
@pytest.mark.anyio
async def test_an_aggregation_is_one_number_of_one_measure_by_at_most_two_facets(
    tool: str,
) -> None:
    fake = Datadog()
    async with Client(fake.server()) as c:
        three = await c.call_tool(
            tool, {"query": "q", "group_by": ["a", "b", "c"]}, raise_on_error=False
        )
        bare = await c.call_tool(tool, {"query": "q", "aggregation": "avg"}, raise_on_error=False)
        empty = await c.call_tool(
            tool, {"query": "q", "aggregation": "avg", "measure": ""}, raise_on_error=False
        )
        other = await c.call_tool(
            tool, {"query": "q", "aggregation": "cardinality"}, raise_on_error=False
        )
        assert fake.requests == []  # nothing was asked of Datadog
        await c.call_tool(tool, {"query": "q", "measure": "@duration"})  # a count of rows
        await c.call_tool(tool, {"query": "q", "group_by": ["a", "b"]})
    assert three.is_error and three.content[0].text == "group by at most 2 facets"
    for refused in (bare, empty):
        assert refused.is_error
        assert refused.content[0].text == "avg needs a measure, such as @duration"
    assert other.is_error  # not one of the eight statistics: refused by the schema
    counted, grouped = (json.loads(r.content) for r in fake.requests)
    if tool == "aggregate_spans":
        counted, grouped = (b["data"]["attributes"] for b in (counted, grouped))
    assert counted["compute"] == [{"aggregation": "count", "type": "total"}]  # no measure sent
    assert counted["group_by"] == []
    assert [g["facet"] for g in grouped["group_by"]] == ["a", "b"]


def test_the_statistics_are_a_count_an_average_and_percentiles() -> None:
    assert get_args(datadog.Aggregation) == (
        "count",
        "avg",
        "median",
        "pc75",
        "pc90",
        "pc95",
        "pc98",
        "pc99",
    )


@pytest.mark.anyio
async def test_at_most_100_buckets_and_the_rest_are_counted() -> None:
    rows = [{"by": {"service": f"s{i}", 7: "x" * 300}, "computes": {"c0": i}} for i in range(130)]
    odd = [{"by": "odd", "computes": None}, "not a bucket"]
    fake = Datadog(v2__logs__analytics__aggregate={"data": {"buckets": rows + odd}})
    found = await ask(fake, "aggregate_logs", query="*")
    assert len(found["buckets"]) == 100 and found["more"] == 31
    assert found["buckets"][0] == {"by": {"service": "s0", "7": "x" * 200}, "value": 0}
    nothing = Datadog(v2__logs__analytics__aggregate={"data": []})
    assert await ask(nothing, "aggregate_logs", query="*") == {"buckets": [], "more": 0}


@pytest.mark.anyio
async def test_query_metrics_reads_one_query_between_two_times_in_seconds() -> None:
    fake = Datadog()
    query = "avg:system.cpu.user{service:checkout} by {host}"
    found = await ask(fake, "query_metrics", query=query, minutes=30)
    (request,) = fake.requests
    assert request.method == "GET" and request.url.path == "/api/v1/query"
    end = int(NOW.timestamp())
    assert dict(request.url.params) == {"from": str(end - 1800), "to": str(end), "query": query}
    assert found == {
        "series": [
            {
                "series": "avg:system.cpu.user{service:checkout,host:a}",
                "scope": "host:a,service:checkout",
                "unit": "percent",
                "points": [["2026-12-06T11:58:00Z", 41.5], ["2026-12-06T11:59:00Z", 97.25]],
            }
        ],
        "more": 0,
    }


@pytest.mark.parametrize(("minutes", "seconds"), [(0, 60), (20000, 7 * 24 * 3600)])
@pytest.mark.anyio
async def test_a_metric_query_stays_within_7_days(minutes: int, seconds: int) -> None:
    fake = Datadog()
    await ask(fake, "query_metrics", query="q", minutes=minutes)
    params = fake.requests[0].url.params
    assert int(params["to"]) - int(params["from"]) == seconds


@pytest.mark.anyio
async def test_at_most_20_series_each_with_its_newest_300_points() -> None:
    points = [[END_MS - i * 1000, float(i)] for i in range(400, 0, -1)]  # oldest first
    one = {"metric": "m", "pointlist": [*points, "odd", [1], ["x", 2.0], [END_MS, None]]}
    fake = Datadog(v1__query={"status": "ok", "series": [one] * 25 + ["odd"]})
    found = await ask(fake, "query_metrics", query="q")
    assert len(found["series"]) == 20 and found["more"] == 5
    first = found["series"][0]
    assert first["series"] == "m" and first["scope"] is None and first["unit"] is None
    assert len(first["points"]) == 300
    assert first["points"][-1] == ["2026-12-06T12:00:00Z", None]  # a gap is kept as one
    assert first["points"][0] == ["2026-12-06T11:55:01Z", 299.0]  # the 101 oldest are dropped
    empty = Datadog(v1__query={"status": "ok", "series": [{"pointlist": None, "unit": [None]}]})
    assert (await ask(empty, "query_metrics", query="q"))["series"][0]["points"] == []


@pytest.mark.anyio
async def test_a_metric_query_datadog_calls_wrong_is_an_error_not_an_empty_answer() -> None:
    wrong = {"status": "error", "error": "Rule of 3 violated:\n  unexpected token\t'{'"}
    silent = {"status": "error"}
    for answer, said in (
        (wrong, "Datadog error: Rule of 3 violated: unexpected token '{'"),
        (silent, "Datadog error: the query failed"),
        ({"status": "error", "error": "e" * 500}, "Datadog error: " + "e" * 200),
    ):
        async with Client(Datadog(v1__query=answer).server()) as c:
            result = await c.call_tool("query_metrics", {"query": "avg:{"}, raise_on_error=False)
        assert result.is_error and result.content[0].text == said


@pytest.mark.anyio
async def test_search_metrics_lists_what_reported_and_filters_names_itself() -> None:
    fake = Datadog()
    found = await ask(fake, "search_metrics", name="CHECKOUT", tags="service:checkout", minutes=90)
    (request,) = fake.requests
    assert request.method == "GET" and request.url.path == "/api/v2/metrics"
    assert dict(request.url.params) == {
        "window[seconds]": "5400",
        "page[size]": "10000",
        "filter[tags]": "service:checkout",
    }
    assert found == {"metrics": ["Checkout.Orders.Count", "checkout.latency"], "more": 0}
    everything = await ask(fake, "search_metrics")
    assert dict(fake.requests[-1].url.params) == {"window[seconds]": "3600", "page[size]": "10000"}
    assert everything["metrics"] == ["Checkout.Orders.Count", "checkout.latency", "system.cpu.user"]
    assert (await ask(fake, "search_metrics", name=" cpu "))["metrics"] == ["system.cpu.user"]


@pytest.mark.anyio
async def test_at_most_100_metric_names_and_a_cut_list_is_said() -> None:
    names = [{"id": f"shop.m{i:03}"} for i in range(150)] + [{"id": 7}, "odd", {"id": "shop.m000"}]
    cut = {"data": names, "meta": {"pagination": {"next_cursor": "abc"}}}
    found = await ask(Datadog(v2__metrics=cut), "search_metrics", name="shop")
    assert found["metrics"] == [f"shop.m{i:03}" for i in range(100)] and found["more"] == 50
    assert found["partial"] == "Only the first 10000 metrics were searched: narrow with tags."
    assert "partial" not in await ask(Datadog(v2__metrics={"data": names}), "search_metrics")


@pytest.mark.anyio
async def test_search_spans_wraps_its_request_and_gives_each_spans_duration() -> None:
    fake = Datadog()
    found = await ask(fake, "search_spans", query="service:checkout status:error", limit=5)
    (request,) = fake.requests
    assert request.method == "POST" and request.url.path == "/api/v2/spans/events/search"
    assert fake.body() == {
        "data": {
            "type": "search_request",
            "attributes": {
                "filter": window("service:checkout status:error"),
                "sort": "-timestamp",
                "page": {"limit": 5},
            },
        }
    }
    assert found == {
        "spans": [
            {
                "start": "2026-12-06T11:57:01.000Z",
                "duration_ms": 2250.0,
                "service": "checkout",
                "resource": "POST /pay",
                "type": "web",
                "env": "prod",
                "host": "checkout-7d9f-x2x",
                "trace_id": "5731027434206469342",
                "span_id": "8206164839414203573",
                "attributes": '{"status": "error", "duration": 2250000000}',
                "custom": '{"http": {"status_code": "502"}}',
            }
        ],
        "more": False,
    }


@pytest.mark.anyio
async def test_a_span_without_readable_times_has_no_duration() -> None:
    rows = [
        {"attributes": {"start_timestamp": "yesterday", "end_timestamp": "2026-12-06T11:57:03Z"}},
        {"attributes": {"start_timestamp": "2026-12-06T11:57:03Z"}},
        {"attributes": {"start_timestamp": 5, "end_timestamp": 9, "resource_name": "r" * 400}},
    ]
    fake = Datadog(v2__spans__events__search={"data": rows, "meta": {"page": {"after": "x"}}})
    found = await ask(fake, "search_spans", query="*")
    assert [s["duration_ms"] for s in found["spans"]] == [None, None, None]
    assert found["spans"][2]["resource"] == "r" * 300 and found["more"] is True


@pytest.mark.anyio
async def test_search_events_reads_what_changed_newest_first() -> None:
    fake = Datadog()
    found = await ask(fake, "search_events", query="source:kubernetes")
    (request,) = fake.requests
    assert request.method == "POST" and request.url.path == "/api/v2/events/search"
    assert fake.body() == {
        "filter": window("source:kubernetes", 180),  # three hours back by default
        "sort": "-timestamp",
        "page": {"limit": 50},
    }
    assert found == {
        "events": [
            {
                "timestamp": "2026-12-06T11:40:00.000Z",
                "title": "Deploy: checkout 2.14.0",
                "message": "Deployed checkout 2.14.0 to prod",
                "status": "info",
                "service": "checkout",
                "source": "kubernetes",
                "tags": ["service:checkout", "env:prod"],
            }
        ],
        "more": False,
    }
    await ask(fake, "search_events")  # no query: every event
    assert fake.body()["filter"]["query"] == ""
    long = {"attributes": {"message": "e" * 1200, "attributes": "odd"}}
    cut = await ask(Datadog(v2__events__search={"data": [long]}), "search_events")
    assert cut["events"][0]["message"].startswith("e" * 1000 + "\n...[truncated 200 chars]")
    assert cut["events"][0]["title"] is None


ERRORS = [
    (
        httpx.Response(403, json={"errors": ["Forbidden", "Missing scope: logs_read_data"]}),
        "Datadog error 403: Forbidden Missing scope: logs_read_data",
    ),
    (
        httpx.Response(400, json={"errors": [{"title": "Bad", "detail": "Unknown facet @x"}]}),
        "Datadog error 400: Unknown facet @x",
    ),
    (
        httpx.Response(422, json={"errors": [{"title": "Unprocessable"}, {"status": "422"}, 7]}),
        "Datadog error 422: Unprocessable",
    ),
    (httpx.Response(400, json={"errors": ["m" * 500]}), "Datadog error 400: " + "m" * 200),
    (
        httpx.Response(400, json={"errors": ["Bad\n  query\tgiven \n"]}),
        "Datadog error 400: Bad query given",
    ),
    (
        httpx.Response(403, json={"errors": [f"token {TOKEN} lacks a scope"]}),
        "Datadog error 403: token [token] lacks a scope",
    ),
    (httpx.Response(401, json={"errors": "nope"}), "Datadog error 401: Unauthorized"),
    (httpx.Response(401, json={"errors": []}), "Datadog error 401: Unauthorized"),
    (httpx.Response(401, json=["nope"]), "Datadog error 401: Unauthorized"),
    (
        httpx.Response(500, text=f"<html>{TOKEN}</html>"),
        "Datadog error 500: Internal Server Error",
    ),
    (
        httpx.Response(302, headers={"Location": "https://elsewhere.example/api/v1/steal"}),
        "Datadog error 302: Found",
    ),
    (
        httpx.Response(200, text="<html>Sign in</html>"),
        "Datadog error: its answer was not the API's",
    ),
    (httpx.Response(200, json=[MONITORS]), "Datadog error: its answer was not the API's"),
    (httpx.ConnectError(f"no route with {TOKEN}"), "Datadog unreachable: ConnectError"),
    (httpx.ReadTimeout("slow"), "Datadog unreachable: ReadTimeout"),
    (
        httpx.Response(429, headers={"X-RateLimit-Reset": "37"}, json={"errors": ["Too many"]}),
        "Datadog's rate limit is reached: it resets in 37 seconds. Don't call this tool "
        "again before then; go on with other Evidence.",
    ),
    (
        httpx.Response(429, headers={"X-RateLimit-Reset": "soon"}),
        "Datadog's rate limit is reached: wait a minute. Don't call this tool again "
        "before then; go on with other Evidence.",
    ),
    (
        httpx.Response(429, headers=[(b"X-RateLimit-Reset", "²".encode("latin-1"))]),
        "Datadog's rate limit is reached: wait a minute. Don't call this tool again "
        "before then; go on with other Evidence.",
    ),
    (
        httpx.Response(429, text="slow down"),
        "Datadog's rate limit is reached: wait a minute. Don't call this tool again "
        "before then; go on with other Evidence.",
    ),
]


@pytest.mark.parametrize(("response", "said"), ERRORS)
@pytest.mark.anyio
async def test_an_error_is_one_line_asked_once_and_never_shows_the_token(
    response: httpx.Response | Exception, said: str
) -> None:
    """Every tool: Datadog's own words or the status, the token never. Nothing is
    retried (a rate limit too) and a redirect is never followed."""
    server, seen = answering(response)
    async with Client(server) as c:
        for tool, args in CALLS.items():
            result = await c.call_tool(tool, args, raise_on_error=False)
            assert result.is_error and result.content[0].text == said, tool
            assert TOKEN not in str(result)
    assert len(seen) == len(CALLS)
    assert {r.url.host for r in seen} == {"api.datadoghq.eu"}


@pytest.mark.anyio
async def test_an_empty_token_leaves_datadogs_words_as_they_are() -> None:
    server, _ = answering(httpx.Response(401, json={"errors": ["Unauthorized"]}), token="")
    async with Client(server) as c:
        result = await c.call_tool("search_monitors", {}, raise_on_error=False)
    assert result.content[0].text == "Datadog error 401: Unauthorized"


@pytest.mark.anyio
async def test_a_contracts_tools_list_offers_only_those_tools() -> None:
    kept = ["search_logs", "search_monitors"]
    fake = Datadog()
    async with Client(fake.server(kept)) as c:
        offered = [t.name for t in await c.list_tools()]
        refused = await c.call_tool("query_metrics", {"query": "q"}, raise_on_error=False)
    assert offered == ["search_monitors", "search_logs"]  # the server's order
    assert refused.is_error and fake.requests == []
    assert datadog.access(kept) == {"search_monitors": "read", "search_logs": "read"}
    assert datadog.offered(None) == datadog.TOOLS


def test_the_guide_names_only_the_tools_the_contract_has() -> None:
    whole = datadog.guide()
    assert whole.startswith("Datadog (datadog_ tools) is this client's monitoring.")
    assert whole.endswith("go on with other Evidence.\n")
    assert all(f"datadog_{t}" in whole for t in datadog.TOOLS)
    assert set(datadog.SENTENCES) == set(datadog.TOOLS)
    some = datadog.guide(["search_monitors", "search_events"])
    named = [t for t in datadog.TOOLS if f"datadog_{t}" in some]
    assert named == ["search_monitors", "search_events"]
    assert "rate limit" in some


def build(**over: Any) -> contracts.Contract:
    return contracts.build({"id": "a", "name": "a", "integrations": [{**INTEGRATION, **over}]})


def test_the_contract_names_a_site_a_token_and_maybe_fewer_tools() -> None:
    c = build()
    assert c.secret_refs() == {"datadog-token"}
    assert c.integrations[0].tools is None
    assert get_args(contracts.DatadogTool) == datadog.TOOLS  # the schema's names are the code's
    assert set(get_args(contracts.DatadogSite)) == {
        "datadoghq.com",
        "us3.datadoghq.com",
        "us5.datadoghq.com",
        "datadoghq.eu",
        "ap1.datadoghq.com",
        "ap2.datadoghq.com",
        "uk1.datadoghq.com",
    }
    for site in get_args(contracts.DatadogSite):
        assert build(site=site).integrations[0].site == site
    for site in (
        "ddog-gov.com",  # not one of the seven
        "api.datadoghq.eu",
        "https://datadoghq.eu",
        "datadoghq.eu/api",
        "datadoghq.eu.evil.example",
        "DATADOGHQ.EU",
        "",
    ):
        with pytest.raises(Exception, match="site"):
            build(site=site)
    with pytest.raises(Exception, match="token_secret"):
        contracts.build(
            {"id": "a", "name": "a", "integrations": [{"name": "datadog", "site": SITE}]}
        )
    with pytest.raises(Exception, match="Extra inputs"):
        build(url="https://api.datadoghq.eu")  # a host is never the Contract's to give


def test_a_tools_list_names_real_tools_once_and_keeps_the_health_check() -> None:
    kept = build(tools=["search_logs", "search_monitors"]).integrations[0]
    assert kept.tools == ["search_logs", "search_monitors"]
    assert build(tools=list(datadog.TOOLS)).integrations[0].tools == list(datadog.TOOLS)
    with pytest.raises(Exception, match="tools must keep search_monitors"):
        build(tools=["search_logs"])
    with pytest.raises(Exception, match="tools must keep search_monitors"):
        build(tools=[])
    with pytest.raises(Exception, match="a tool is listed twice"):
        build(tools=["search_monitors", "search_logs", "search_logs"])
    for unknown in ("execute_code", "datadog_search_logs", "search_rum_events"):
        with pytest.raises(Exception, match="tools"):
            build(tools=["search_monitors", unknown])


@pytest.mark.parametrize("field", ["api_key_secret", "app_key_secret", "application_key_secret"])
def test_the_api_key_and_application_key_pair_is_refused(field: str) -> None:
    with pytest.raises(Exception, match="API key and application key aren't used"):
        build(**{field: "datadog-key"})
    without = {k: v for k, v in INTEGRATION.items() if k != "token_secret"}
    with pytest.raises(Exception, match="create one access token"):
        contracts.build({"id": "a", "name": "a", "integrations": [{**without, field: "k"}]})


@pytest.mark.parametrize(
    "old",
    [{"vendor": "datadog"}, {"env": {"DD_SITE": SITE}}, {"env_secrets": {"DD_ACCESS_TOKEN": "t"}}],
)
def test_a_vendor_block_named_datadog_is_refused_naming_the_new_fields(old: dict[str, Any]) -> None:
    with pytest.raises(Exception, match=r"datadog is a Builtin.*`site`, `token_secret`"):
        build(**old)


def test_a_contract_has_one_datadog_and_its_site_names_no_client() -> None:
    with pytest.raises(Exception, match="duplicate"):
        contracts.build({"id": "a", "name": "a", "integrations": [INTEGRATION, INTEGRATION]})
    assert SITE not in contracts.identifiers(build())  # every client on a site shares it


def contract(cid: str = "a", **over: Any) -> contracts.Contract:
    return contracts.build(
        {"id": cid, "name": cid, "integrations": [{**INTEGRATION, **over}]},
        secrets={"datadog-token": SecretStr(f"{cid}-token")},
    )


@pytest.mark.anyio
async def test_the_hub_lists_every_tool_as_a_read_and_none_needs_approval(
    settings: Settings,
) -> None:
    toolbox = agent.build_mcp(contract(), settings)
    assert toolbox.access == {f"datadog_{t}": "read" for t in datadog.TOOLS}
    async with MCPAdapter(toolbox.mcp) as adapter:
        tools = await agent.load_tools(adapter, toolbox.access)
    assert sorted(t.name for t in tools) == sorted(toolbox.access)
    assert agent.gated(tools, toolbox.access) == set()
    assert toolbox.link_tools == set()  # no links to Datadog in a Report yet


@pytest.mark.anyio
async def test_a_tool_the_contract_left_out_is_not_on_its_server_at_all(
    settings: Settings,
) -> None:
    """Hidden by the Hub's list, and not there to call either."""
    few = contract(tools=["search_monitors", "search_logs"])
    async with Client(agent.build_mcp(few, settings).mcp) as tools:
        offered = sorted(t.name for t in await tools.list_tools())
        refused = await tools.call_tool(
            "datadog_query_metrics", {"query": "q"}, raise_on_error=False
        )
    assert offered == ["datadog_search_logs", "datadog_search_monitors"]
    assert refused.is_error


def test_datadog_has_a_health_check_and_a_guide_only_when_present(settings: Settings) -> None:
    c = contract()
    assert agent.probes(c) == [("datadog", "datadog_search_monitors", {"limit": 1})]
    toolbox = agent.build_mcp(c, settings)
    assert agent.prompt("triage", toolbox) == agent.SYSTEM_PROMPT + "\n" + datadog.guide()
    few = contract(tools=["search_monitors", "search_logs"])
    assert agent.probes(few) == [("datadog", "datadog_search_monitors", {"limit": 1})]
    narrowed = agent.build_mcp(few, settings)
    assert narrowed.access == {"datadog_search_monitors": "read", "datadog_search_logs": "read"}
    said = agent.prompt("triage", narrowed)
    assert said == agent.SYSTEM_PROMPT + "\n" + datadog.guide(["search_monitors", "search_logs"])
    assert "datadog_query_metrics" not in said
    without = contracts.build({"id": "b", "name": "b", "integrations": [{"name": "runbooks"}]})
    assert "datadog" not in agent.prompt("triage", agent.build_mcp(without, settings)).lower()


@pytest.mark.anyio
async def test_the_health_check_is_one_cheap_read_through_the_agents_tools(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = Datadog()
    real = httpx.Client
    monkeypatch.setattr(
        datadog.httpx, "Client", lambda **_: real(transport=httpx.MockTransport(fake))
    )
    c = contract()
    ((_, tool, args),) = agent.probes(c)
    async with Client(agent.build_mcp(c, settings).mcp) as tools:
        await tools.call_tool(tool, args)
    (request,) = fake.requests
    assert request.url.path == "/api/v1/monitor/search"
    assert dict(request.url.params) == {"page": "0", "per_page": "1"}


@pytest.mark.anyio
async def test_each_contracts_token_goes_to_its_own_site_only(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Isolation: two Contracts, built as the Hub builds them. Each one's token is
    sent to its own site's API host and to no other, on every tool."""
    seen: list[tuple[str, str]] = []
    made: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.url.host, request.headers["authorization"]))
        return httpx.Response(200, json=ANSWERS[request.url.path])

    real = httpx.Client  # the patch below replaces it for the whole module

    def client(**kwargs: Any) -> httpx.Client:
        made.append(kwargs)
        return real(transport=httpx.MockTransport(handler))

    monkeypatch.setattr(datadog.httpx, "Client", client)
    sites = {"shop": "datadoghq.eu", "bank": "us5.datadoghq.com"}
    for cid, site in sites.items():
        async with Client(agent.build_mcp(contract(cid, site=site), settings).mcp) as tools:
            for tool, args in CALLS.items():
                found = await tools.call_tool(f"datadog_{tool}", args)
                assert "token" not in str(found)
    assert made == [{"timeout": 20}, {"timeout": 20}]  # no redirects, no shared login
    assert set(seen[:8]) == {("api.datadoghq.eu", "Bearer shop-token")}
    assert set(seen[8:]) == {("api.us5.datadoghq.com", "Bearer bank-token")}
    assert len(seen) == 16


def test_the_server_runs_on_its_own(monkeypatch: pytest.MonkeyPatch) -> None:
    """`squero mcp datadog --contract a`, as for the other Builtins."""
    ran: list[tuple[Any, ...]] = []
    monkeypatch.setattr(cli, "run_mcp", lambda *a: ran.append(a) or 0)
    assert cli.main(["mcp", "datadog", "--contract", "a"]) == 0
    assert ran == [("datadog", "a", "stdio", "127.0.0.1", 8765)]


@pytest.mark.parametrize("tools", [None, ["search_monitors", "search_logs"]])
@pytest.mark.anyio
async def test_a_saved_datadog_investigation_replays_with_the_same_tools(
    settings: Settings, tools: list[str] | None, tmp_path: Any
) -> None:
    """Save as Scenario names the Builtin, and its tools when the Contract has fewer.
    Replay offers those tools from a placeholder Contract: no site, no secret."""
    from squero.models import Investigation, TriageReport

    c = contract(**({"tools": tools} if tools else {}))
    t = Investigation(
        id="s", contract_id="a", title="t", started=0, status="done", kind="triage",
        input={"status": "firing", "alerts": []}, report=TriageReport(**REPORT),
    )  # fmt: skip
    row = {"tool": "datadog_search_logs", "args": {"query": "status:error"}, "result": "{}"}
    scenario = yaml.safe_load(evals.scenario_yaml(t, c, [{**row, "is_error": False}], []))
    saved = "datadog" if tools is None else {"name": "datadog", "tools": tools}
    assert scenario["integrations"] == [saved]
    assert SITE not in str(scenario) and "a-token" not in str(scenario)
    again = evals.scenario_contract("shop", False, tmp_path, {}, scenario["integrations"])
    replay = evals.replay_server(again, settings, scenario["tools"])
    assert set(replay.access) == {f"datadog_{name}" for name in tools or datadog.TOOLS}
    async with Client(replay.mcp) as client:
        found = await client.call_tool("datadog_search_logs", {"query": "status:error"})
    assert found.structured_content == {}  # from the recording: Datadog is never reached
