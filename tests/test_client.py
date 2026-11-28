"""Error mapping and user lookup."""

import logging

import httpx
import pytest

from jellyfin_mcp.client import parse_version

from .conftest import call_error


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (401, "rejected the API key"),
        (403, "lacks permission"),
        (404, "Not found (404)"),
        (400, "Jellyfin rejected GET /Library/VirtualFolders (400). bad field"),
        (500, "Jellyfin server error (500)"),
    ],
)
async def test_http_errors_become_readable(jf, mcp_client, status, expected):
    jf.get("/Library/VirtualFolders").respond(status, text="bad field")
    assert expected in await call_error(mcp_client, "list_libraries")


async def test_connection_error(jf, mcp_client):
    jf.get("/Library/VirtualFolders").mock(side_effect=httpx.ConnectError("refused"))
    message = await call_error(mcp_client, "list_libraries")
    assert "Can't reach Jellyfin at http://jf.test:8096" in message


async def test_timeout(jf, mcp_client):
    jf.get("/Library/VirtualFolders").mock(side_effect=httpx.ReadTimeout("slow"))
    assert "didn't respond in time" in await call_error(mcp_client, "list_libraries")


async def test_non_json_response(jf, mcp_client):
    jf.get("/Library/VirtualFolders").respond(200, text="<html>login</html>")
    assert "non-JSON" in await call_error(mcp_client, "list_libraries")


async def test_unknown_user_lists_available(jf, mcp_client):
    message = await call_error(mcp_client, "get_continue_watching", user="carol")
    assert "'carol' not found" in message
    assert "alice, Bob" in message


async def test_users_are_cached(jf, mcp_client):
    jf.get("/Items").respond(json={"Items": [], "TotalRecordCount": 0})
    await mcp_client.call_tool("get_continue_watching", {})
    await mcp_client.call_tool("get_continue_watching", {"user": "bob"})
    await mcp_client.call_tool("get_continue_watching", {"user": "bob"})
    assert jf.routes[0].call_count == 1  # /Users fetched once


async def test_tool_errors_are_logged_once_with_their_reason(jf, mcp_client, caplog):
    jf.get("/Library/VirtualFolders").respond(404)
    with caplog.at_level(logging.INFO):
        await call_error(mcp_client, "list_libraries")
    ours = [r for r in caplog.records if r.name == "jellyfin_mcp" and r.levelno >= logging.WARNING]
    assert len(ours) == 1
    assert "Tool failed: Not found (404) for GET /Library/VirtualFolders" in ours[0].getMessage()
    # FastMCP's own line (which has no reason in it) is demoted below INFO.
    assert not [r for r in caplog.records if r.name.startswith("fastmcp") and r.levelno >= logging.INFO
                and "list_libraries" in r.getMessage()]
    assert all(r.exc_info is None for r in caplog.records)


def test_parse_version():
    assert parse_version("10.10.3") == (10, 10, 3)
    assert parse_version("10.9.0-rc1") == (10, 9, 0)
    assert parse_version(None) == (0,)
