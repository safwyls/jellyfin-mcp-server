"""Shared fixtures: a mocked Jellyfin server and an in-memory MCP client."""

from __future__ import annotations

from typing import Any

import pytest
import respx
from fastmcp import Client

from jellyfin_mcp.config import Settings, load_settings
from jellyfin_mcp.server import create_server

JF_URL = "http://jf.test:8096"
USERS = [{"Name": "alice", "Id": "u-alice"}, {"Name": "Bob", "Id": "u-bob"}]


def make_settings(**overrides: str) -> Settings:
    env = {
        "JELLYFIN_URL": JF_URL,
        "JELLYFIN_API_KEY": "test-key",
        "JELLYFIN_USERNAME": "alice",
        **overrides,
    }
    return load_settings(env)


@pytest.fixture
def jf():
    """respx router standing in for Jellyfin. /Users and /System/Info are pre-mocked."""
    with respx.mock(base_url=JF_URL, assert_all_called=False) as router:
        router.get("/Users").respond(json=USERS)
        router.get("/System/Info").respond(
            json={"Version": "10.10.3", "ServerName": "test-jf", "OperatingSystem": "Linux"}
        )
        yield router


@pytest.fixture
async def mcp_client():
    async with Client(create_server(make_settings())) as client:
        yield client


async def call(client: Client, tool: str, **args: Any) -> Any:
    """Call a tool and return its result as plain JSON-like data."""
    result = await client.call_tool(tool, args)
    if isinstance(result.data, list):
        # The client turns list items into generated objects; compare the raw JSON instead.
        return result.structured_content["result"]
    return result.data


async def call_error(client: Client, tool: str, **args: Any) -> str:
    """Call a tool that should fail and return its error text."""
    result = await client.call_tool(tool, args, raise_on_error=False)
    assert result.is_error, f"{tool} unexpectedly succeeded: {result.data}"
    return " ".join(getattr(c, "text", "") for c in result.content)


def params_of(route: respx.Route, index: int = -1) -> dict[str, str]:
    """Query parameters of a recorded call to ``route``."""
    return dict(route.calls[index].request.url.params)
