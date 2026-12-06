"""A remote Vendor server (slice 5.3a): https urls in place of a command, several
merged into one, and a refusal that reaches the client with its reason. No vendor in
the registry is remote since Google Cloud became a Builtin (slice 22.3); the code
goes with the registry in 22.5."""

import json
from typing import Any

import httpx2
import pytest
from fastmcp import Client, FastMCP

from squero.servers import vendors


def test_a_vendor_is_a_command_or_https_urls() -> None:
    for bad in ({}, {"urls": ("https://x.example/mcp",), "command": ("/bin/x",)}):
        with pytest.raises(ValueError, match="exactly one"):
            vendors.Spec(bad.get("command", ()), frozenset(), urls=bad.get("urls", ()))
    with pytest.raises(ValueError, match="must be https"):
        vendors.Spec((), frozenset(), urls=("http://x.example/mcp",))


def test_no_vendor_in_the_registry_is_remote() -> None:
    assert all(spec.command and not spec.urls for spec in vendors.VENDORS.values())


@pytest.mark.anyio
async def test_the_remote_servers_merge_into_one_and_a_clash_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    logs, metrics = FastMCP("logs"), FastMCP("metrics")

    @logs.tool
    def list_log_names(parent: str) -> str:
        return parent

    @metrics.tool
    def query_range(name: str) -> str:
        return name

    servers = {"https://a.example/mcp": logs, "https://b.example/mcp": metrics}
    auths: list[Any] = []

    def remote(url: str, auth: Any = None) -> Client[Any]:
        auths.append(auth)
        return Client(servers[url])

    monkeypatch.setattr(vendors, "remote", remote)
    key = object()
    spec = vendors.Spec((), frozenset(), urls=tuple(servers), auth=lambda env: key)  # type: ignore[arg-type,return-value]
    assert [t["name"] for t in json.loads(await vendors.capture(spec))] == [
        "list_log_names",
        "query_range",
    ]
    assert auths == [None, None]  # a snapshot lists tools with no credential
    async with Client(vendors.server(spec, {}, "two")) as c:
        assert (await c.call_tool("query_range", {"name": "projects/x"})).data == "projects/x"
    assert auths[2:] == [key, key]  # one auth for every server: one token per Run

    metrics.tool(list_log_names)
    with pytest.raises(ValueError, match=r"offer \['list_log_names'\]"):
        await vendors.capture(spec)


@pytest.mark.anyio
async def test_a_refusal_reaches_the_client_with_its_reason() -> None:
    refused = {"jsonrpc": "2.0", "id": 1, "result": {"isError": True, "content": []}}
    answers = {
        "/result": httpx2.Response(403, json=refused),
        "/error": httpx2.Response(403, json={"jsonrpc": "2.0", "id": 1, "error": {"code": 1}}),
        "/html": httpx2.Response(403, text="<html>no</html>"),
    }
    assert vendors.remote("https://x.example/mcp").transport.httpx_client_factory is (
        vendors.http_client
    )
    http = vendors.http_client(headers={"a": "b"}, timeout=None, auth=None, follow_redirects=True)
    assert isinstance(http._transport, vendors.Reasons) and http.follow_redirects
    assert http.timeout.read == vendors.CALL_SECONDS and http.headers["a"] == "b"
    reasons = vendors.Reasons(httpx2.MockTransport(lambda r: answers[r.url.path]))
    async with httpx2.AsyncClient(transport=reasons) as http:
        passed = await http.post("https://mcp.x.example/result")
        assert passed.status_code == 200 and passed.json() == refused
        assert (await http.post("https://mcp.x.example/error")).status_code == 403
        assert (await http.post("https://mcp.x.example/html")).status_code == 403
