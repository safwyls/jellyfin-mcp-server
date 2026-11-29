"""User mode: personal links from Quick Connect, and every tool call running as the link's user."""

from __future__ import annotations

import contextlib
import json
import logging
import re

import httpx
import httpx2
import pytest
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from fastmcp.server.auth import AccessToken
from mcp.server.auth.middleware.auth_context import auth_context_var
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from starlette.requests import Request
from starlette.testclient import TestClient

from jellyfin_mcp.client import JellyfinClient
from jellyfin_mcp.config import ConfigError
from jellyfin_mcp.connect import STARTS_PER_CLIENT, QuickConnectFlow, client_address
from jellyfin_mcp.links import LinkStore, RedactLinkSecrets, secret_from
from jellyfin_mcp.registry import without_args
from jellyfin_mcp.server import create_server, http_options

from .conftest import call, call_error, make_settings, params_of
from .test_seerr import SEERR_ENV

Q = "http://seerr.test:5055/api/v1"
EMPTY = {"Items": [], "TotalRecordCount": 0}
PUBLIC = "https://mcp.example.com"

USER_TOOLS = {
    "search_media", "get_item_details", "browse_library", "get_recent_items", "get_similar_items",
    "get_continue_watching", "list_genres", "search_people", "find_media_by_quality",
    "list_libraries", "get_library_stats",
    "get_next_up", "get_upcoming_episodes", "get_seasons", "get_episodes",
    "set_user_data",
    "list_playlists", "create_playlist", "get_playlist_items", "modify_playlist", "rename_playlist",
    "move_playlist_item", "get_instant_mix", "delete_playlist",
    "list_sessions", "play_on_device", "control_session", "send_message",
}
USER_SEERR_TOOLS = {"seerr_search", "seerr_list_requests", "seerr_request_status", "seerr_request"}


def user_settings(data_dir, **extra):
    env = {
        "JELLYFIN_MCP_MODE": "user", "MCP_TRANSPORT": "http", "MCP_PUBLIC_URL": PUBLIC,
        "JELLYFIN_MCP_DATA_DIR": str(data_dir), "JELLYFIN_API_KEY": "", "JELLYFIN_USERNAME": "",
    }
    return make_settings(**{**env, **extra})


@pytest.fixture
def store(tmp_path):
    return LinkStore(tmp_path)


@pytest.fixture
def alice(store):
    """(secret, link) for alice. Created before the server, which loads it from disk."""
    return store.create("u-alice", "alice", "jf-token-alice", "dev-alice")


@pytest.fixture
def ujf(jf):
    """The shared Jellyfin mock plus the public info route user mode uses for the version."""
    jf.get("/System/Info/Public").respond(json={"Version": "10.10.3", "ServerName": "test-jf"})
    return jf


@contextlib.contextmanager
def as_link(link):
    """Run MCP calls as if they arrived on this link (what LinkVerifier hands FastMCP)."""
    token = AccessToken(token="t", client_id=f"link-{link.id}", scopes=["user"], claims={"link_id": link.id})
    reset = auth_context_var.set(AuthenticatedUser(token))
    try:
        yield
    finally:
        auth_context_var.reset(reset)


@contextlib.asynccontextmanager
async def client_as(settings, link):
    with as_link(link):
        async with Client(create_server(settings)) as c:
            yield c


def auth_of(route, i=-1) -> str:
    return route.calls[i].request.headers.get("Authorization", "")


# -- configuration -------------------------------------------------------------


def test_user_mode_needs_no_api_key(tmp_path):
    s = user_settings(tmp_path)
    assert s.user_mode and s.jellyfin_api_key == "" and s.public_url == PUBLIC


@pytest.mark.parametrize(("overrides", "message"), [
    ({"MCP_TRANSPORT": "stdio"}, "MCP_TRANSPORT=http"),
    ({"MCP_PUBLIC_URL": ""}, "MCP_PUBLIC_URL"),
    ({"MCP_PUBLIC_URL": "http://mcp.example.com"}, "https://"),
    ({"MCP_AUTH_TOKEN": "s3cret"}, "MCP_AUTH_TOKEN doesn't apply"),
])
def test_user_mode_config_errors(tmp_path, overrides, message):
    with pytest.raises(ConfigError, match=re.escape(message)):
        user_settings(tmp_path, **overrides)


def test_user_mode_allows_plain_http_on_localhost(tmp_path):
    assert user_settings(tmp_path, MCP_PUBLIC_URL="http://localhost:8000").public_url == "http://localhost:8000"


def test_tls_settings():
    with pytest.raises(ConfigError, match="both"):
        make_settings(MCP_TRANSPORT="http", MCP_TLS_CERT="/c.pem")
    with pytest.raises(ConfigError, match="MCP_TRANSPORT=http"):
        make_settings(MCP_TLS_CERT="/c.pem", MCP_TLS_KEY="/k.pem")
    s = make_settings(MCP_TRANSPORT="http", MCP_TLS_CERT="/c.pem", MCP_TLS_KEY="/k.pem")
    assert http_options(s) == {"uvicorn_config": {"ssl_certfile": "/c.pem", "ssl_keyfile": "/k.pem"}}
    assert http_options(make_settings(MCP_TRANSPORT="http")) == {}


def test_other_modes_still_need_api_key():
    with pytest.raises(ConfigError, match="JELLYFIN_API_KEY"):
        make_settings(JELLYFIN_API_KEY="")


# -- link store ----------------------------------------------------------------


def test_link_store_round_trip(tmp_path, store):
    secret, link = store.create("u-alice", "alice", "jf-token", "dev-1")
    assert secret.startswith("jfmcp_") and len(secret) > 40
    assert store.find(secret) == link
    assert store.find(secret + "x") is None
    assert store.find("not-a-link") is None
    # Reloads from disk; the file holds a hash of the secret, never the secret itself.
    reloaded = LinkStore(tmp_path)
    assert reloaded.find(secret) == link
    assert secret not in (tmp_path / "links.json").read_text()
    assert reloaded.revoke(secret) == link
    assert LinkStore(tmp_path).find(secret) is None


def test_link_store_remove_by_id(tmp_path, store):
    secret, link = store.create("u-bob", "Bob", "t", "d")
    assert store.get(link.id) == link
    assert store.remove(link.id) == link
    assert store.remove(link.id) is None
    assert LinkStore(tmp_path).find(secret) is None


@pytest.mark.parametrize("value", [
    "https://mcp.example.com/u/jfmcp_abc/mcp", "/u/jfmcp_abc/mcp", "  jfmcp_abc ",
])
def test_secret_from(value):
    assert secret_from(value) == "jfmcp_abc"


def test_log_filter_hides_link_secrets():
    record = logging.LogRecord("uvicorn.access", logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %d',
                               ("1.2.3.4:5", "POST", "/u/jfmcp_s3cret/mcp", "1.1", 200), None)
    RedactLinkSecrets().filter(record)
    assert "jfmcp_s3cret" not in record.getMessage()
    assert "/u/***/mcp" in record.getMessage()


# -- which tools exist ---------------------------------------------------------


async def test_user_mode_tools(tmp_path):
    async with Client(create_server(user_settings(tmp_path))) as c:
        tools = {t.name: t for t in await c.list_tools()}
    assert set(tools) == USER_TOOLS
    for name, t in tools.items():
        assert "user" not in t.input_schema.get("properties", {}), name
        assert "Optional Jellyfin username" not in (t.description or ""), name


async def test_user_mode_seerr_tools_and_no_arr_tools(tmp_path):
    from .test_arr import ARR_ENV

    server = create_server(user_settings(tmp_path, **SEERR_ENV, **ARR_ENV))
    async with Client(server) as c:
        tools = {t.name: t for t in await c.list_tools()}
    instructions = server.instructions or ""
    assert set(tools) == USER_TOOLS | USER_SEERR_TOOLS
    assert "requested_by" not in tools["seerr_list_requests"].input_schema["properties"]
    assert "radarr_add_movie" not in instructions and "made in the user's name" in instructions


def test_without_args_drops_argument_and_its_docs():
    async def fn(item_id: str, user: str | None = None, limit: int = 5) -> dict:
        """Do a thing.

        Args:
            item_id: The item.
            user: Optional Jellyfin username
                  (defaults to the configured user).
            limit: Max results.
        """

    wrapped = without_args(fn, ("user",))
    assert list(wrapped.__signature__.parameters) == ["item_id", "limit"]
    assert "user" not in wrapped.__doc__ and "configured user" not in wrapped.__doc__
    assert "item_id: The item." in wrapped.__doc__ and "limit: Max results." in wrapped.__doc__
    assert without_args(fn, ("nope",)) is fn


# -- calls run as the link's user ---------------------------------------------


async def test_calls_use_the_callers_token_and_id(tmp_path, ujf, alice):
    route = ujf.get("/Shows/NextUp").respond(json=EMPTY)
    async with client_as(user_settings(tmp_path), alice[1]) as c:
        await call(c, "get_next_up")
    assert params_of(route)["userId"] == "u-alice"
    header = auth_of(route)
    assert 'Token="jf-token-alice"' in header and 'DeviceId="dev-alice"' in header
    assert "test-key" not in header


async def test_call_without_a_link_is_refused(tmp_path, ujf):
    route = ujf.get("/Shows/NextUp").respond(json=EMPTY)
    async with Client(create_server(user_settings(tmp_path))) as c:
        err = await call_error(c, "get_next_up")
    assert f"{PUBLIC}/connect" in err
    assert not route.called


async def test_jellyfin_401_removes_the_link(tmp_path, ujf, alice):
    ujf.get("/Shows/NextUp").respond(401)
    async with client_as(user_settings(tmp_path), alice[1]) as c:
        err = await call_error(c, "get_next_up")
    assert "no longer accepts" in err and "/connect" in err
    assert LinkStore(tmp_path).find(alice[0]) is None


async def test_user_id_refuses_other_users(tmp_path, ujf, store, alice):
    jf = JellyfinClient(user_settings(tmp_path), links=store)
    with as_link(alice[1]):
        assert await jf.user_id() == "u-alice"
        assert await jf.user_id("ALICE") == "u-alice"
        with pytest.raises(Exception, match="belongs to alice"):
            await jf.user_id("Bob")


async def test_libraries_come_from_the_users_views(tmp_path, ujf, alice):
    views = ujf.get("/UserViews").respond(json={"Items": [{"Id": "lib1", "Name": "Movies", "CollectionType": "movies"}]})
    admin_route = ujf.get("/Library/VirtualFolders").respond(json=[])
    async with client_as(user_settings(tmp_path), alice[1]) as c:
        result = await call(c, "list_libraries")
    assert result == [{"id": "lib1", "name": "Movies", "type": "movies"}]
    assert params_of(views)["userId"] == "u-alice"
    assert not admin_route.called


async def test_library_stats_in_user_mode(tmp_path, ujf, alice):
    ujf.get("/UserViews").respond(json={"Items": [{"Id": "lib1", "Name": "Movies", "CollectionType": "movies"}]})
    ujf.get("/Items/Counts").respond(json={"MovieCount": 3})
    ujf.get("/Items").respond(json={"Items": [], "TotalRecordCount": 3})
    async with client_as(user_settings(tmp_path), alice[1]) as c:
        result = await call(c, "get_library_stats")
    assert result["totals"] == {"movies": 3}
    assert result["libraries"][0]["counts"] == {"Movie": 3}


async def test_item_details_hide_server_paths(tmp_path, ujf, alice):
    ujf.get("/Items/m1").respond(json={"Id": "m1", "Name": "Alien", "Type": "Movie", "Path": "/movies/Alien.mkv"})
    async with client_as(user_settings(tmp_path), alice[1]) as c:
        result = await call(c, "get_item_details", item_id="m1")
    assert result["name"] == "Alien" and "path" not in result


SESSIONS = [
    {"Id": "s1", "UserId": "u-alice", "UserName": "alice", "Client": "Jellyfin Android TV",
     "DeviceName": "Living Room TV", "SupportsRemoteControl": True},
    {"Id": "s2", "UserId": "u-bob", "UserName": "Bob", "Client": "Jellyfin iOS",
     "DeviceName": "Bob's phone", "SupportsRemoteControl": True},
    {"Id": "s3", "UserId": "u-alice", "UserName": "alice", "Client": "JellyfinMCP",
     "DeviceName": "Jellyfin MCP link", "SupportsRemoteControl": False},
]


async def test_sessions_are_only_the_callers_own(tmp_path, ujf, alice):
    ujf.get("/Sessions").respond(json=SESSIONS)
    play = ujf.post(path__regex=r"^/Sessions/[^/]+/Playing$").respond(204)
    async with client_as(user_settings(tmp_path), alice[1]) as c:
        listed = await call(c, "list_sessions")
        assert [s["id"] for s in listed] == ["s1"]
        err = await call_error(c, "play_on_device", session="Bob's phone", item_ids="m1")
        assert "No active session" in err
        await call(c, "play_on_device", session="Living Room TV", item_ids="m1")
    assert play.calls[-1].request.url.path == "/Sessions/s1/Playing"


# -- Seerr ---------------------------------------------------------------------


def seerr_user_settings(tmp_path):
    return user_settings(tmp_path, **SEERR_ENV)


async def test_seerr_request_is_made_as_the_caller(tmp_path, ujf, alice):
    lookup = ujf.get(f"{Q}/user/jellyfin/ualice").respond(json={"id": 7, "displayName": "alice"})
    post = ujf.post(f"{Q}/request").respond(json={"id": 50, "status": 1, "type": "movie",
                                                  "media": {"tmdbId": 348, "mediaType": "movie"}})
    title = ujf.get(f"{Q}/movie/348").respond(json={"id": 348, "title": "Alien", "releaseDate": "1979-05-25"})
    async with client_as(seerr_user_settings(tmp_path), alice[1]) as c:
        result = await call(c, "seerr_request", media_type="movie", tmdb_id=348)
    # Sent as alice, so Seerr applies her permissions and approval rules rather than the API key's
    # admin auto-approve. Seerr refuses userId from non-managers, so it's left out.
    request = post.calls[-1].request
    assert request.headers["X-API-User"] == "7"
    assert "userId" not in json.loads(request.content)
    assert title.calls[-1].request.headers["X-API-User"] == "7"
    # Finding alice's Seerr account needs the API key's own user.
    assert "X-API-User" not in lookup.calls[-1].request.headers
    assert result["title"] == "Alien"


async def test_seerr_search_and_requests_are_made_as_the_caller(tmp_path, ujf, alice):
    ujf.get(f"{Q}/user/jellyfin/ualice").respond(json={"id": 7})
    search = ujf.get(f"{Q}/search").respond(json={"results": []})
    requests = ujf.get(f"{Q}/request").respond(json={"pageInfo": {"results": 0}, "results": []})
    async with client_as(seerr_user_settings(tmp_path), alice[1]) as c:
        await call(c, "seerr_search", query="alien")
        await call(c, "seerr_list_requests", filter="all")
    assert search.calls[-1].request.headers["X-API-User"] == "7"
    assert requests.calls[-1].request.headers["X-API-User"] == "7"
    assert params_of(requests)["requestedBy"] == "7"


async def test_seerr_outside_user_mode_uses_the_api_keys_user(tmp_path, jf):
    post = jf.post(f"{Q}/request").respond(json={"id": 50, "status": 2, "type": "movie", "media": {"tmdbId": 348}})
    jf.get(f"{Q}/movie/348").respond(json={"id": 348, "title": "Alien"})
    async with Client(create_server(make_settings(**SEERR_ENV))) as c:
        await call(c, "seerr_request", media_type="movie", tmdb_id=348)
    assert "X-API-User" not in post.calls[-1].request.headers


async def test_seerr_user_found_by_name_on_older_seerr(tmp_path, ujf, alice):
    ujf.get(f"{Q}/user/jellyfin/ualice").respond(404)
    search = ujf.get(f"{Q}/user").respond(json={"results": [
        {"id": 3, "displayName": "alicia", "jellyfinUsername": "alicia"},
        {"id": 9, "displayName": "Alice", "jellyfinUsername": "Alice"},
    ]})
    requests = ujf.get(f"{Q}/request").respond(json={"pageInfo": {"results": 0}, "results": []})
    async with client_as(seerr_user_settings(tmp_path), alice[1]) as c:
        await call(c, "seerr_list_requests", filter="all")
    assert params_of(search)["q"] == "alice"
    assert params_of(requests)["requestedBy"] == "9"


async def test_seerr_without_an_account_explains(tmp_path, ujf, alice):
    ujf.get(f"{Q}/user/jellyfin/ualice").respond(404)
    ujf.get(f"{Q}/user").respond(json={"results": []})
    async with client_as(seerr_user_settings(tmp_path), alice[1]) as c:
        err = await call_error(c, "seerr_request", media_type="movie", tmdb_id=348)
    assert "no Seerr account" in err


async def test_seerr_status_refuses_other_peoples_requests(tmp_path, ujf, alice):
    ujf.get(f"{Q}/user/jellyfin/ualice").respond(json={"id": 7})
    ujf.get(f"{Q}/request/11").respond(json={"id": 11, "status": 2, "type": "movie",
                                             "media": {"tmdbId": 348}, "requestedBy": {"id": 2}})
    ujf.get(f"{Q}/request/12").respond(json={"id": 12, "status": 1, "type": "movie",
                                             "media": {"tmdbId": 348}, "requestedBy": {"id": 7}})
    ujf.get(f"{Q}/movie/348").respond(json={"id": 348, "title": "Alien"})
    ujf.get("/Items").respond(json=EMPTY)
    async with client_as(seerr_user_settings(tmp_path), alice[1]) as c:
        err = await call_error(c, "seerr_request_status", request_id=11)
        assert "isn't one of yours" in err
        mine = await call(c, "seerr_request_status", request_id=12)
    assert mine["summary"] == "Waiting for approval in Seerr."


# -- /connect and personal links over HTTP --------------------------------------

INITIALIZE = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
    "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}}
MCP_HEADERS = {"Accept": "application/json, text/event-stream"}


@pytest.fixture
def web(tmp_path, ujf):
    app = create_server(user_settings(tmp_path)).http_app(path="/mcp")
    with TestClient(app) as client:
        yield client


def test_personal_link_path_and_bearer_both_work(tmp_path, ujf, alice):
    app = create_server(user_settings(tmp_path)).http_app(path="/mcp")
    secret = alice[0]
    with TestClient(app) as web:
        assert web.post(f"/u/{secret}/mcp", json=INITIALIZE, headers=MCP_HEADERS).status_code == 200
        assert web.post(f"/u/{secret}/mcp/", json=INITIALIZE, headers=MCP_HEADERS).status_code == 200
        assert web.post("/mcp", json=INITIALIZE,
                        headers={**MCP_HEADERS, "Authorization": f"Bearer {secret}"}).status_code == 200
        assert web.post("/mcp", json=INITIALIZE, headers=MCP_HEADERS).status_code == 401
        assert web.post("/u/jfmcp_wrong/mcp", json=INITIALIZE, headers=MCP_HEADERS).status_code == 401
        assert web.get("/health").json() == {"status": "ok"}


def test_connect_page(web):
    r = web.get("/connect")
    assert r.status_code == 200 and "Quick Connect" in r.text
    assert "default-src 'none'" in r.headers["Content-Security-Policy"]
    assert r.headers["Cache-Control"] == "no-store"


def test_quick_connect_flow_creates_a_working_link(tmp_path, ujf, web):
    initiate = ujf.post("/QuickConnect/Initiate").respond(json={"Secret": "qc-secret", "Code": "123456"})
    ujf.get("/QuickConnect/Connect").mock(side_effect=[
        httpx.Response(200, json={"Authenticated": False}),
        httpx.Response(200, json={"Authenticated": True}),
    ])
    authenticate = ujf.post("/Users/AuthenticateWithQuickConnect").respond(
        json={"AccessToken": "jf-new", "User": {"Id": "u-carol", "Name": "carol"}})
    logout = ujf.post("/Sessions/Logout").respond(204)

    started = web.post("/connect/start").json()
    assert started["code"] == "123456"
    device = re.search(r'DeviceId="([^"]+)"', auth_of(initiate)).group(1)
    assert device.startswith("jellyfin-mcp-link-") and "Token=" not in auth_of(initiate)

    assert web.get("/connect/status", params={"id": started["id"]}).json() == {"state": "waiting"}
    done = web.get("/connect/status", params={"id": started["id"]}).json()
    assert done["state"] == "done" and done["user"] == "carol"
    assert done["link"] == f"{PUBLIC}/u/{done['token']}/mcp"
    assert json.loads(authenticate.calls[-1].request.content) == {"Secret": "qc-secret"}
    assert f'DeviceId="{device}"' in auth_of(authenticate)
    # The pending sign-in is used up.
    assert web.get("/connect/status", params={"id": started["id"]}).status_code == 404

    stored = LinkStore(tmp_path).find(done["token"])
    assert (stored.user_id, stored.user_name, stored.token, stored.device_id) == ("u-carol", "carol", "jf-new", device)
    path = done["link"].removeprefix(PUBLIC)
    assert web.post(path, json=INITIALIZE, headers=MCP_HEADERS).status_code == 200

    revoked = web.post("/connect/revoke", json={"link": done["link"]})
    assert revoked.json() == {"revoked": True, "user": "carol"}
    assert 'Token="jf-new"' in auth_of(logout)
    assert web.post(path, json=INITIALIZE, headers=MCP_HEADERS).status_code == 401
    assert web.post("/connect/revoke", json={"link": done["link"]}).status_code == 404


def test_quick_connect_disabled(ujf, web):
    ujf.post("/QuickConnect/Initiate").respond(401, text="Quick connect is disabled")
    r = web.post("/connect/start")
    assert r.status_code == 503 and "Quick Connect is turned off" in r.json()["error"]


def test_one_address_keeps_at_most_three_waiting_codes(ujf, web):
    ujf.post("/QuickConnect/Initiate").respond(json={"Secret": "s", "Code": "1"})
    ujf.get("/QuickConnect/Connect").respond(json={"Authenticated": False})
    ids = [web.post("/connect/start").json()["id"] for _ in range(4)]
    # The fourth code replaced the oldest, so one address can't fill every sign-in slot.
    assert web.get("/connect/status", params={"id": ids[0]}).json()["state"] == "expired"
    for pending_id in ids[1:]:
        assert web.get("/connect/status", params={"id": pending_id}).json() == {"state": "waiting"}


async def test_new_codes_are_limited_per_address(tmp_path, ujf):
    initiate = ujf.post("/QuickConnect/Initiate").respond(json={"Secret": "s", "Code": "1"})
    flow = QuickConnectFlow(user_settings(tmp_path), LinkStore(tmp_path))
    for _ in range(STARTS_PER_CLIENT):
        assert (await flow.start("203.0.113.5"))[0] == 200
    status, body = await flow.start("203.0.113.5")
    assert status == 429 and "this address" in body["error"]
    assert initiate.call_count == STARTS_PER_CLIENT  # refused before asking Jellyfin
    # Other people aren't affected.
    assert (await flow.start("198.51.100.7"))[0] == 200


def test_client_address_header_from_the_proxy(tmp_path, ujf):
    """Behind Cloudflare, limits follow CF-Connecting-IP, which Cloudflare overwrites; a faked
    X-Forwarded-For changes nothing."""
    ujf.post("/QuickConnect/Initiate").respond(json={"Secret": "s", "Code": "1"})
    settings = user_settings(tmp_path, MCP_CLIENT_IP_HEADER="CF-Connecting-IP")
    assert settings.client_ip_header == "CF-Connecting-IP"
    app = create_server(settings).http_app(path="/mcp")
    with TestClient(app) as web:
        for i in range(STARTS_PER_CLIENT):
            headers = {"CF-Connecting-IP": "203.0.113.5", "X-Forwarded-For": f"10.0.0.{i}"}
            assert web.post("/connect/start", headers=headers).status_code == 200
        assert web.post("/connect/start", headers={"CF-Connecting-IP": "203.0.113.5"}).status_code == 429
        assert web.post("/connect/start", headers={"CF-Connecting-IP": "198.51.100.7"}).status_code == 200


def test_client_address_falls_back_to_the_connection():
    request = Request({"type": "http", "headers": [], "client": ("192.0.2.1", 5000)})
    assert client_address(request) == "192.0.2.1"
    assert client_address(request, "CF-Connecting-IP") == "192.0.2.1"  # header missing
    with_header = Request({"type": "http", "headers": [(b"x-real-ip", b"198.51.100.7, 10.0.0.1")],
                           "client": ("192.0.2.1", 5000)})
    assert client_address(with_header, "X-Real-IP") == "198.51.100.7"


def test_unknown_or_expired_sign_in(ujf, web):
    assert web.get("/connect/status", params={"id": "nope"}).json()["state"] == "expired"
    ujf.post("/QuickConnect/Initiate").respond(json={"Secret": "s", "Code": "1"})
    ujf.get("/QuickConnect/Connect").respond(404)
    started = web.post("/connect/start").json()
    assert web.get("/connect/status", params={"id": started["id"]}).status_code == 404


async def test_tool_call_over_http_runs_as_the_link_user(tmp_path, ujf, alice):
    """End to end: MCP client -> /u/<secret>/mcp -> tool -> Jellyfin with alice's token."""
    route = ujf.get("/Shows/NextUp").respond(json=EMPTY)
    app = create_server(user_settings(tmp_path)).http_app(path="/mcp", stateless_http=True, json_response=True)

    def factory(headers=None, timeout=None, auth=None, **kwargs):
        return httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), headers=headers,
                                  timeout=timeout or 30.0, auth=auth, **kwargs)

    async with app.router.lifespan_context(app):
        transport = StreamableHttpTransport(f"http://mcp.test/u/{alice[0]}/mcp", httpx_client_factory=factory)
        async with Client(transport) as c:
            await call(c, "get_next_up")
    assert params_of(route)["userId"] == "u-alice"
    assert 'Token="jf-token-alice"' in auth_of(route)
