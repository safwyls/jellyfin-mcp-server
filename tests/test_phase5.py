"""Phase 5 admin tools: logs, plugins, users/devices, restart."""

import httpx
import pytest
from fastmcp import Client

from jellyfin_mcp.server import create_server

from .conftest import call, call_error, make_settings, params_of

LOGS = [
    {"Name": "log_20261127.log", "Size": 2048, "DateModified": "2026-11-27T23:59:00Z"},
    {"Name": "log_20261128.log", "Size": 1024, "DateModified": "2026-11-28T12:00:00Z"},
]
LOG_TEXT = "\n".join(
    [
        "[2026-11-28 10:00:00.000 +00:00] [INF] [1] Main: Jellyfin started",
        "[2026-11-28 10:01:00.000 +00:00] [WRN] [7] Scan: Slow folder /media/Movies",
        "[2026-11-28 10:02:00.000 +00:00] [ERR] [7] Scan: Error scanning /media/Movies/Bad.mkv",
        "System.IO.IOException: Input/output error",
        "   at ProbeAsync()",
        "[2026-11-28 10:03:00.000 +00:00] [INF] [9] Library: Scan complete",
        "[2026-11-28 10:04:00.000 +00:00] [DBG] [9] Http: GET /System/Info",
    ]
)


@pytest.fixture
async def admin_client():
    async with Client(create_server(make_settings(JELLYFIN_MCP_MODE="admin"))) as client:
        yield client


@pytest.fixture
def logs(jf):
    jf.get("/System/Logs").respond(json=LOGS)
    return jf.get("/System/Logs/Log").respond(text=LOG_TEXT)


# -- read_server_log ---------------------------------------------------------


async def test_read_newest_log_tail(logs, admin_client):
    data = await call(admin_client, "read_server_log", lines=2)
    assert params_of(logs) == {"name": "log_20261128.log"}  # newest by DateModified
    assert data["text"].splitlines() == LOG_TEXT.splitlines()[-2:]
    assert data["lines_returned"] == 2
    assert data["truncated"] is True
    assert [f["name"] for f in data["available_logs"]] == ["log_20261128.log", "log_20261127.log"]


async def test_read_log_min_level_keeps_stack_traces(logs, admin_client):
    data = await call(admin_client, "read_server_log", min_level="warning")
    assert data["text"].splitlines() == LOG_TEXT.splitlines()[1:5]
    assert data["truncated"] is False


async def test_read_log_contains_matches_continuation_lines(logs, admin_client):
    data = await call(admin_client, "read_server_log", contains="input/OUTPUT")
    assert data["text"].splitlines() == LOG_TEXT.splitlines()[2:5]


async def test_read_named_log_and_errors(logs, admin_client):
    await call(admin_client, "read_server_log", name="log_20261127.log")
    assert params_of(logs) == {"name": "log_20261127.log"}
    missing = await call_error(admin_client, "read_server_log", name="../../etc/passwd")
    assert "No log named" in missing and "log_20261128.log" in missing
    assert "between 1 and 1000" in await call_error(admin_client, "read_server_log", lines=5000)


async def test_read_log_http_error_is_readable(jf, admin_client):
    jf.get("/System/Logs").respond(json=LOGS)
    jf.get("/System/Logs/Log").respond(404)
    assert "Not found (404) for GET /System/Logs/Log" in await call_error(admin_client, "read_server_log")


# -- list_plugins ------------------------------------------------------------

PLUGINS = [
    {"Name": "OpenSubtitles", "Version": "1.0.0.0", "Status": "Active", "Id": "AAAA1111-2222-3333-4444-555566667777",
     "Description": "Download subtitles", "CanUninstall": True},
    {"Name": "TMDb", "Version": "10.10.3.0", "Status": "Active", "Id": "bbbb", "CanUninstall": False},
]
PACKAGES = [
    {"guid": "aaaa1111222233334444555566667777", "versions": [
        {"version": "1.2.0.0", "targetAbi": "10.9.0.0"},
        {"version": "2.0.0.0", "targetAbi": "10.11.0.0"},  # needs a newer server than 10.10.3
    ]},
    {"guid": "bbbb", "versions": [{"version": "10.10.3.0", "targetAbi": "10.10.3"}]},
]


async def test_list_plugins_with_updates(jf, admin_client):
    jf.get("/Plugins").respond(json=PLUGINS)
    jf.get("/Packages").respond(json=PACKAGES)
    data = await call(admin_client, "list_plugins")
    assert data["update_check"] == "ok"
    assert data["updates_available"] == 1
    subs, tmdb = data["plugins"]
    assert subs["update_available"] == "1.2.0.0"
    assert "update_available" not in tmdb  # 10.10.3 == 10.10.3.0
    assert tmdb["bundled"] is True


async def test_list_plugins_update_check_failure(jf, admin_client):
    jf.get("/Plugins").respond(json=PLUGINS)
    jf.get("/Packages").mock(side_effect=httpx.ConnectError("no internet"))
    data = await call(admin_client, "list_plugins")
    assert data["update_check"].startswith("failed: Can't reach Jellyfin")
    assert len(data["plugins"]) == 2 and data["updates_available"] == 0


async def test_list_plugins_without_update_check(jf, admin_client):
    jf.get("/Plugins").respond(json=PLUGINS)
    packages = jf.get("/Packages").respond(json=PACKAGES)
    data = await call(admin_client, "list_plugins", check_updates=False)
    assert not packages.called and "update_check" not in data


# -- list_users_and_devices --------------------------------------------------


async def test_list_users_and_devices(jf, admin_client):
    jf.get("/Users").respond(json=[{"Name": "alice", "Id": "u-alice", "HasPassword": True,
                                    "Policy": {"IsAdministrator": True, "EnableRemoteAccess": True}}])
    jf.get("/Devices").respond(json={"Items": [{"Name": "Pixel", "Id": "d1", "AppName": "Jellyfin Android",
                                                "AppVersion": "2.6", "LastUserName": "alice"}]})
    data = await call(admin_client, "list_users_and_devices")
    assert data["users"][0] == {"name": "alice", "id": "u-alice", "admin": True, "disabled": False,
                                "remote_access": True, "has_password": True, "last_login": None,
                                "last_activity": None}
    assert data["devices"][0]["app"] == "Jellyfin Android"
    only_devices = await call(admin_client, "list_users_and_devices", include="devices")
    assert list(only_devices) == ["devices"]
    assert "Unknown section(s): plugins" in await call_error(admin_client, "list_users_and_devices", include="plugins")


# -- restart_server ----------------------------------------------------------


async def test_restart_refuses_while_playing(jf, admin_client):
    jf.get("/Sessions").respond(json=[{"UserName": "bob", "DeviceName": "TV", "NowPlayingItem": {"Name": "Alien"}}])
    restart = jf.post("/System/Restart").respond(204)
    message = await call_error(admin_client, "restart_server")
    assert "1 session(s) are playing: bob on TV (Alien)" in message
    assert not restart.called
    await call(admin_client, "restart_server", force=True)
    assert restart.called


async def test_restart_when_idle(jf, admin_client):
    jf.get("/Sessions").respond(json=[{"UserName": "bob", "DeviceName": "TV"}])
    restart = jf.post("/System/Restart").respond(204)
    assert "restarting" in await call(admin_client, "restart_server")
    assert restart.called
