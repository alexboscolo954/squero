"""Each Builtin's Tool surface as a committed file (slice 22.1a, ADR 0007).

The Tool surface is what the model sees of an Integration's tools: each one's name,
description and schema. `make surface` writes one file per Builtin under
tests/fixtures/surface/, and a test compares them with the code. So a change the model
sees shows up as a diff, and that diff is the sign to rerun the evals.

The tools are read the way the agent gets them: one fixed Contract (the replay one,
with every Builtin and actions on, so the widest surface), the Hub's list applied.
"""

import asyncio
import json
import tempfile
from pathlib import Path
from typing import Any

from langchain.mcp import MCPAdapter
from langchain_core.utils.function_calling import convert_to_openai_tool

from squero import agent, evals
from squero.config import Settings
from squero.contracts import BUILTINS, Contract

Tools = list[dict[str, Any]]


def contract(runbooks: Path) -> Contract:
    """The one Contract every Tool surface is read from. A tool's schema names the
    Contract's clusters and namespaces, so they are fixed: the replay's."""
    return evals.scenario_contract("shop", True, runbooks, None, list(BUILTINS))


async def read(toolbox: agent.Toolbox) -> dict[str, Tools]:
    """The tools the agent would be given from this Toolbox, by Builtin. A tool keeps
    its mounted name (`aws_describe_alarms`): that is the name the model calls."""
    async with MCPAdapter(toolbox.mcp) as adapter:
        tools = await agent.load_tools(adapter, toolbox.access)
    found: dict[str, Tools] = {name: [] for name in BUILTINS}
    for tool in tools:
        bound = convert_to_openai_tool(tool)["function"]  # what a model is bound to
        owner = next((n for n in BUILTINS if tool.name.startswith(f"{n}_")), None)
        if owner is None:
            raise ValueError(f"{tool.name} is no Builtin's tool: its Tool surface has no file")
        found[owner].append(
            {
                "name": bound["name"],
                "description": bound["description"],
                "inputSchema": bound["parameters"],
            }
        )
    return found


def build() -> dict[str, Tools]:
    """Every Builtin's Tool surface, from the code. Nothing outside is reached."""
    with tempfile.TemporaryDirectory() as runbooks:
        settings = Settings(_env_file=None)  # a tool's schema reads no setting
        toolbox = evals.replay_server(contract(Path(runbooks)), settings, {})
        return asyncio.run(read(toolbox))


def text(tools: Tools) -> str:
    """One Builtin's file. Tools by name; a schema's keys in the code's own order,
    because the model sees that order too."""
    return json.dumps(sorted(tools, key=lambda t: t["name"]), indent=2) + "\n"


def stale(directory: Path, built: dict[str, Tools]) -> list[str]:
    """The Builtins whose file isn't what the code gives, and the files of no Builtin."""
    filed = {p.stem: p.read_text() for p in directory.glob("*.json")}
    return sorted(n for n in set(filed) | set(built) if filed.get(n) != _text(built, n))


def _text(built: dict[str, Tools], name: str) -> str | None:
    return text(built[name]) if name in built else None


def write(directory: Path, built: dict[str, Tools] | None = None) -> None:
    """Write every Builtin's file, and remove the file of a Builtin that is gone."""
    built = build() if built is None else built
    directory.mkdir(parents=True, exist_ok=True)
    for gone in {p.stem for p in directory.glob("*.json")} - set(built):
        (directory / f"{gone}.json").unlink()
    for name, tools in built.items():
        (directory / f"{name}.json").write_text(text(tools))
