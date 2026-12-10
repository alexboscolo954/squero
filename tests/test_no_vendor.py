"""No vendor's MCP server (slice 22.5, ADR 0007): the registry, its Contract block and
its command are gone. A block that names no Builtin is refused, and says what to
write when its vendor has a Builtin now."""

import importlib.util
import re
from pathlib import Path
from typing import Any

import pytest

from squero import agent, cli, contracts, evals
from tests.test_agent import full_contract

ROOT = Path(__file__).parent.parent
BUILTINS = (
    "the builtins are kubernetes, prometheus, runbooks, jira, servicenow, aws, datadog, "
    "grafana, gcp, azure, incidents, sizing"
)
NONE_IS_RUN = "the Hub runs no vendor's MCP server (ADR 0007); " + BUILTINS


def build(block: Any) -> contracts.Contract:
    return contracts.build({"id": "a", "name": "a", "integrations": [block]})


def test_a_name_that_is_no_builtin_is_refused_naming_the_builtins() -> None:
    with pytest.raises(Exception, match=re.escape(f"unknown integration 'splunk': {BUILTINS}")):
        build({"name": "splunk"})
    with pytest.raises(Exception, match=re.escape(f"unknown integration None: {BUILTINS}")):
        build({"tools": ["search"]})


@pytest.mark.parametrize("entry", ["kubernetes", 7, ["runbooks"], None])
def test_an_integration_that_is_no_block_is_refused_as_such(entry: Any) -> None:
    said = re.escape(f"an integration is a block with a `name`, not {entry!r}")
    with pytest.raises(Exception, match=said):
        build(entry)


@pytest.mark.parametrize(
    ("vendor", "says"),
    [
        ("datadog", "datadog is a Builtin.*name the integration `datadog`.*`site`, `token_secret`"),
        ("grafana", "grafana is a Builtin.*name the integration `grafana`.*`url`"),
        ("gcp", "gcp is a Builtin.*name the integration `gcp`.*`project`"),
        ("azure", "azure is a Builtin.*name the integration `azure`.*`tenant`"),
    ],
)
def test_a_vendor_with_a_builtin_says_where_it_went_under_any_name(vendor: str, says: str) -> None:
    old = {"name": "obs", "vendor": vendor, "env": {"SITE": "x"}, "tools": {"search": "read"}}
    with pytest.raises(Exception, match=says) as refused:
        build(old)
    assert "runs no vendor" not in str(refused.value)
    assert "unknown integration" not in str(refused.value)


@pytest.mark.parametrize("vendor", ["splunk", "Grafana", "", None, ["gcp"]])
def test_any_other_vendor_is_refused_because_none_is_run(vendor: Any) -> None:
    with pytest.raises(Exception, match=re.escape(f"vendor {vendor!r}: {NONE_IS_RUN}")):
        build({"name": "logs", "vendor": vendor, "tools": {"search": "read"}})


def test_a_vendor_block_named_like_a_builtin_is_refused_with_the_same_words() -> None:
    """Written as a vendor's, a block is never read as a Builtin's config."""
    for name, said in contracts.MOVED.items():
        with pytest.raises(Exception, match=re.escape(said)):
            build({"name": name, "vendor": name, "tools": {"search": "read"}})
    assert set(contracts.MOVED) == {"datadog", "grafana", "gcp", "azure"}


def test_a_builtins_block_with_a_stray_vendor_field_is_refused_as_that_builtins() -> None:
    """Read by its name first: a Builtin without the field refuses it as any extra one."""
    with pytest.raises(Exception, match=r"integrations\.0\.runbooks\.vendor\s+Extra inputs"):
        build({"name": "runbooks", "vendor": "splunk"})


def test_the_registry_its_snapshots_and_its_fixture_are_gone() -> None:
    assert importlib.util.find_spec("squero.servers.vendors") is None
    assert not (ROOT / "src" / "squero" / "servers" / "snapshots").exists()
    assert not (ROOT / "tests" / "fixtures" / "vendor_server.py").exists()
    for name in ("Vendor", "Probe"):
        assert not hasattr(contracts, name)
    for file in ("Makefile", "Dockerfile", "demo/hub-smoke.sh", ".github/workflows/ci.yaml"):
        assert "integrations snapshot" not in (ROOT / file).read_text(), file


def test_the_integrations_command_is_gone(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as stopped:
        cli.main(["integrations", "snapshot", "grafana"])
    assert stopped.value.code == 2
    assert "invalid choice: 'integrations'" in capsys.readouterr().err


def test_a_scenario_saved_with_a_vendor_cannot_replay_and_says_why(tmp_path: Path) -> None:
    saved = {"name": "obs", "vendor": "grafana", "tools": {"query_loki_logs": "read"}}
    with pytest.raises(Exception, match="grafana is a Builtin"):
        evals.scenario_contract("", False, tmp_path, {}, [saved])
    with pytest.raises(Exception, match=re.escape(f"vendor 'fixture': {NONE_IS_RUN}")):
        evals.scenario_contract("", False, tmp_path, {}, [{**saved, "vendor": "fixture"}])
    with pytest.raises(ValueError, match="can't replay integration 'splunk': it is no builtin"):
        evals.scenario_contract("", False, tmp_path, {}, ["splunk"])
    for name, said in contracts.MOVED.items():  # named like its Builtin too, with tools kept
        old_block = {"name": name, "vendor": name, "tools": ["search"]}
        with pytest.raises(Exception, match=re.escape(said)):
            evals.scenario_contract("", False, tmp_path, {}, [old_block])


def test_every_health_check_calls_a_tool() -> None:
    """No check is "it started and offers its tools" any more: each reads through a tool."""
    checks = agent.probes(full_contract())
    assert checks and all(isinstance(tool, str) and tool for _, tool, _ in checks)
