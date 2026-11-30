"""Mode filtering, tool hints, auth and the health route."""

import pytest
from fastmcp import Client
from starlette.testclient import TestClient

from jellyfin_mcp.server import StaticBearerVerifier, create_server

from .conftest import make_settings

WRITE_TOOLS = {
    "scan_all_libraries",
    "scan_library",
    "create_playlist",
    "modify_playlist",
    "delete_playlist",
    "rename_playlist",
    "move_playlist_item",
    "set_user_data",
    "create_collection",
    "modify_collection",
    "delete_collection",
    "refresh_item_metadata",
    "apply_metadata_match",
    "update_item_metadata",
    "set_item_image",
    "download_subtitle",
    "play_on_device",
    "control_session",
    "send_message",
    "run_scheduled_task",
}
READ_TOOL_COUNT = 25


async def tool_map(mode: str) -> dict:
    async with Client(create_server(make_settings(JELLYFIN_MCP_MODE=mode))) as c:
        return {t.name: t for t in await c.list_tools()}


async def test_standard_mode_has_all_tools():
    tools = await tool_map("standard")
    assert len(tools) == READ_TOOL_COUNT + len(WRITE_TOOLS) == 45
    assert WRITE_TOOLS <= tools.keys()


ADMIN_READ_TOOLS = {"read_server_log", "list_plugins", "list_users_and_devices", "list_item_files", "list_trash"}
ADMIN_DESTRUCTIVE_TOOLS = {"restart_server", "rename_item_files", "trash_duplicate", "set_task_triggers"}
ADMIN_OTHER_TOOLS = {"restore_from_trash", "manage_versions"}
ADMIN_TOOLS = ADMIN_READ_TOOLS | ADMIN_DESTRUCTIVE_TOOLS | ADMIN_OTHER_TOOLS


async def test_admin_tools_only_in_admin_mode():
    standard = await tool_map("standard")
    assert not (ADMIN_TOOLS & standard.keys())
    admin = await tool_map("admin")
    assert ADMIN_TOOLS <= admin.keys()
    assert len(admin) == len(standard) + len(ADMIN_TOOLS) == 56
    # Admin tools that only read are hinted read-only; file changes, restart and schedule
    # replacement are destructive.
    for name in ADMIN_READ_TOOLS:
        assert admin[name].annotations.read_only_hint is True, name
    for name in ADMIN_DESTRUCTIVE_TOOLS:
        hints = admin[name].annotations
        assert (hints.read_only_hint, hints.destructive_hint) == (False, True), name
    for name in ADMIN_OTHER_TOOLS:
        hints = admin[name].annotations
        assert (hints.read_only_hint, hints.destructive_hint) == (False, False), name


async def test_read_only_mode_hides_write_tools():
    tools = await tool_map("read-only")
    assert not (WRITE_TOOLS & tools.keys())
    assert len(tools) == READ_TOOL_COUNT
    assert {"browse_library", "find_metadata_problems", "search_subtitles", "search_metadata_matches",
            "list_remote_images"} <= tools.keys()
    assert all(t.annotations.read_only_hint for t in tools.values())


async def test_annotations():
    tools = await tool_map("standard")
    assert tools["search_media"].annotations.read_only_hint is True
    delete = tools["delete_playlist"].annotations
    assert (delete.read_only_hint, delete.destructive_hint) == (False, True)
    scan = tools["scan_library"].annotations
    assert (scan.destructive_hint, scan.idempotent_hint) == (False, True)
    assert all(t.annotations.open_world_hint is False for t in tools.values())


async def test_annotations_on_the_wire_use_spec_names():
    """Clients receive the MCP spec's camelCase JSON keys, whatever the Python names."""
    tools = await tool_map("standard")
    wire = tools["delete_playlist"].annotations.model_dump(by_alias=True, exclude_none=True)
    assert wire == {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": True, "openWorldHint": False}


async def test_bearer_verifier():
    v = StaticBearerVerifier("s3cret")
    assert await v.verify_token("s3cret") is not None
    assert await v.verify_token("wrong") is None
    assert await v.verify_token("") is None


@pytest.fixture
def http_app():
    settings = make_settings(MCP_TRANSPORT="http", MCP_AUTH_TOKEN="s3cret")
    app = create_server(settings).http_app(path=settings.path)
    with TestClient(app) as client:
        yield client


def test_health_is_open(http_app):
    r = http_app.get("/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer wrong"}])
def test_mcp_endpoint_requires_token(http_app, headers):
    r = http_app.post(
        "/mcp",
        json={},
        headers={"Accept": "application/json, text/event-stream", **headers},
    )
    assert r.status_code == 401


def test_healthcheck_fails_when_nothing_listens(monkeypatch):
    import socket

    from jellyfin_mcp import healthcheck

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        free_port = s.getsockname()[1]
    monkeypatch.setenv("MCP_PORT", str(free_port))
    monkeypatch.delenv("MCP_TLS_CERT", raising=False)
    assert healthcheck.main() == 1


def test_stdio_mode_has_no_auth():
    settings = make_settings(MCP_AUTH_TOKEN="s3cret")  # transport defaults to stdio
    assert create_server(settings).auth is None
