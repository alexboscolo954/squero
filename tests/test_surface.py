"""Each Builtin's Tool surface is a committed file that a test compares with the code
(slice 22.1a, ADR 0007): a change the model sees fails here until the file is
regenerated, and the evals are rerun with it."""

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from squero import contracts, evals, surface
from squero.config import Settings

COMMITTED = Path(__file__).parent / "fixtures" / "surface"


@pytest.fixture(scope="module")
def built() -> dict[str, list[dict[str, Any]]]:
    return surface.build()


@pytest.mark.parametrize("name", contracts.BUILTINS)
def test_the_committed_tool_surface_is_the_codes(
    name: str, built: dict[str, list[dict[str, Any]]]
) -> None:
    assert (COMMITTED / f"{name}.json").read_text() == surface.text(built[name]), (
        f"what the model sees of {name}'s tools changed: run `make surface`, commit "
        "the result, and rerun the evals (AGENTS.md, 'Evals')"
    )


def test_every_builtin_has_a_file_and_no_file_is_left_behind(
    built: dict[str, list[dict[str, Any]]],
) -> None:
    assert sorted(built) == sorted(contracts.BUILTINS)
    assert sorted(p.stem for p in COMMITTED.iterdir()) == sorted(contracts.BUILTINS)
    assert surface.stale(COMMITTED, built) == []


def test_a_tool_is_filed_under_its_builtin_as_the_model_is_given_it(
    built: dict[str, list[dict[str, Any]]],
) -> None:
    for name, tools in built.items():
        assert tools, name
        for tool in tools:
            assert list(tool) == ["name", "description", "inputSchema"]
            assert tool["name"].startswith(f"{name}_")
            assert tool["description"]
            assert tool["inputSchema"]["type"] == "object"


def test_the_surface_is_the_widest_one_write_tools_and_the_cluster_argument_too(
    built: dict[str, list[dict[str, Any]]],
) -> None:
    kubernetes = {t["name"]: t for t in built["kubernetes"]}
    assert {"kubernetes_evict_pod", "kubernetes_scale_deployment"} <= set(kubernetes)
    cluster = kubernetes["kubernetes_list_pods"]["inputSchema"]["properties"]["cluster"]
    assert cluster["enum"] == [evals.EVAL_CLUSTER]
    prometheus = built["prometheus"][0]["inputSchema"]
    assert "cluster" in prometheus["properties"]


def test_the_surface_is_read_from_one_fixed_contract_with_placeholders_only() -> None:
    whole = "".join(p.read_text() for p in sorted(COMMITTED.iterdir()))
    assert "replay" not in whole.lower()  # no url, user or project of the Contract's
    assert surface.build() == surface.build()


@pytest.mark.anyio
async def test_a_tool_the_hubs_list_leaves_out_is_not_in_the_surface(
    tmp_path: Path, settings: Settings
) -> None:
    toolbox = evals.replay_server(surface.contract(tmp_path), settings, {})
    access = {k: v for k, v in toolbox.access.items() if k != "aws_describe_alarms"}
    assert "aws_describe_alarms" in toolbox.access

    read = await surface.read(replace(toolbox, access=access))

    assert "aws_describe_alarms" not in [t["name"] for t in read["aws"]]
    assert len(read["aws"]) == len((await surface.read(toolbox))["aws"]) - 1


@pytest.mark.anyio
async def test_a_tool_of_no_builtin_fails_the_read(tmp_path: Path, settings: Settings) -> None:
    toolbox = evals.replay_server(surface.contract(tmp_path), settings, {})

    @toolbox.mcp.tool
    def stray() -> str:
        """A tool mounted under no Builtin's name."""
        return ""

    with pytest.raises(ValueError, match="stray"):
        await surface.read(replace(toolbox, access=toolbox.access | {"stray": "read"}))


def tool(name: str = "aws_describe_alarms", **over: Any) -> dict[str, Any]:
    schema = {"type": "object", "properties": {"region": {"type": "string"}}}
    return {"name": name, "description": "Alarms in one region.", "inputSchema": schema} | over


def test_text_is_stable_sorted_by_name_and_ends_with_a_newline() -> None:
    a, b = tool("aws_a"), tool("aws_b")

    assert surface.text([b, a]) == surface.text([a, b])
    assert surface.text([a, b]).endswith("]\n")
    assert json.loads(surface.text([b, a])) == [a, b]
    # the arguments keep the order the code gives them: the model sees that order
    late = tool(inputSchema={"type": "object", "properties": {"z": {}, "a": {}}})
    assert surface.text([late]).index('"z"') < surface.text([late]).index('"a"')


def test_write_then_nothing_is_stale(tmp_path: Path) -> None:
    built = {"aws": [tool()], "jira": [tool("jira_search")]}

    surface.write(tmp_path / "new", built)

    assert sorted(p.name for p in (tmp_path / "new").iterdir()) == ["aws.json", "jira.json"]
    assert surface.stale(tmp_path / "new", built) == []


@pytest.mark.parametrize(
    "changed",
    [
        [tool(description="Alarms in one region, firing first.")],  # a description
        [tool("aws_alarms")],  # a name
        [tool(inputSchema={"type": "object", "properties": {}})],  # an argument gone
        [tool(), tool("aws_describe_instance")],  # a tool added
        [],  # a tool removed
    ],
)
def test_a_change_the_model_sees_makes_the_builtins_file_stale(
    tmp_path: Path, changed: list[dict[str, Any]]
) -> None:
    surface.write(tmp_path, {"aws": [tool()], "jira": [tool("jira_search")]})

    assert surface.stale(tmp_path, {"aws": changed, "jira": [tool("jira_search")]}) == ["aws"]


def test_a_builtin_without_a_file_and_a_file_without_a_builtin_are_stale(tmp_path: Path) -> None:
    surface.write(tmp_path, {"aws": [tool()], "jira": [tool("jira_search")]})

    assert surface.stale(tmp_path, {"aws": [tool()]}) == ["jira"]  # a Builtin removed
    both = {"aws": [tool()], "jira": [tool("jira_search")], "datadog": [tool("datadog_x")]}
    assert surface.stale(tmp_path, both) == ["datadog"]  # a Builtin added
    assert surface.stale(tmp_path / "missing", {"aws": [tool()]}) == ["aws"]


def test_write_removes_the_file_of_a_builtin_that_is_gone(tmp_path: Path) -> None:
    surface.write(tmp_path, {"aws": [tool()], "jira": [tool("jira_search")]})
    (tmp_path / "README.md").write_text("kept: not a surface file")

    surface.write(tmp_path, {"aws": [tool()]})

    assert sorted(p.name for p in tmp_path.iterdir()) == ["README.md", "aws.json"]
