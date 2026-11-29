"""Seerr tools, including following a request through Radarr/Sonarr to Jellyfin. Everything is mocked."""

import json

import httpx
import pytest
from fastmcp import Client

from jellyfin_mcp.config import ConfigError, load_settings
from jellyfin_mcp.server import create_server

from .conftest import call, call_error, make_settings, params_of
from .test_arr import ARR_ENV, R, S, arr  # noqa: F401  (fixture reused)

Q = "http://seerr.test:5055/api/v1"
SEERR_ENV = {"SEERR_URL": "http://seerr.test:5055", "SEERR_API_KEY": "qk"}
USERS = {"pageInfo": {"results": 2}, "results": [
    {"id": 1, "displayName": "Admin", "email": "admin@example.com"},
    {"id": 2, "displayName": "Kid", "username": "kiddo", "email": "kid@example.com"},
]}


def movie_request(status=2, media_status=3, rid=11, tmdb=762504):
    return {"id": rid, "status": status, "type": "movie", "createdAt": "2026-11-20T10:00:00Z",
            "media": {"tmdbId": tmdb, "status": media_status, "mediaType": "movie"},
            "requestedBy": {"id": 2, "displayName": "Kid"}}


def tv_request():
    return {"id": 12, "status": 2, "type": "tv", "createdAt": "2026-11-21T10:00:00Z",
            "media": {"tmdbId": 1399, "tvdbId": 999, "status": 4, "mediaType": "tv"},
            "seasons": [{"seasonNumber": 1}, {"seasonNumber": 2}], "requestedBy": {"username": "kiddo"}}


def body(route, i=-1):
    return json.loads(route.calls[i].request.content)


@pytest.fixture
def seerr_mock(arr):  # noqa: F811
    arr.get(f"{Q}/movie/762504").respond(json={"id": 762504, "title": "Nope", "releaseDate": "2022-07-22"})
    arr.get(f"{Q}/movie/348").respond(json={"id": 348, "title": "Alien", "releaseDate": "1979-05-25"})
    arr.get(f"{Q}/tv/1399").respond(json={"id": 1399, "name": "Show", "firstAirDate": "2020-04-01"})
    arr.get(f"{Q}/user").respond(json=USERS)
    arr.get("/Items").respond(json={"Items": [], "TotalRecordCount": 0})
    return arr


@pytest.fixture
async def mcp_seerr():
    async with Client(create_server(make_settings(**SEERR_ENV, **ARR_ENV))) as c:
        yield c


@pytest.fixture
async def mcp_seerr_only():
    async with Client(create_server(make_settings(**SEERR_ENV))) as c:
        yield c


# -- config and registration ------------------------------------------------


def test_seerr_config():
    base = {"JELLYFIN_URL": "http://jf", "JELLYFIN_API_KEY": "k", "JELLYFIN_USERNAME": "a"}
    s = load_settings({**base, **SEERR_ENV})
    assert (s.seerr.name, s.seerr.status_path) == ("Seerr", "/api/v1/status")
    assert load_settings({**base, **ARR_ENV}).radarr.status_path == "/api/v3/system/status"
    with pytest.raises(ConfigError, match="set SEERR_API_KEY too"):
        load_settings({**base, "SEERR_URL": "http://s"})


@pytest.mark.parametrize(("mode", "extra"), [("read-only", 4), ("standard", 7), ("admin", 7)])
async def test_seerr_tools_per_mode(mode, extra):
    async with Client(create_server(make_settings(JELLYFIN_MCP_MODE=mode))) as plain:
        base = {t.name for t in await plain.list_tools()}
    async with Client(create_server(make_settings(JELLYFIN_MCP_MODE=mode, **SEERR_ENV))) as c:
        added = {t.name for t in await c.list_tools()} - base
    assert len(added) == extra and all(n.startswith("seerr_") for n in added)


# -- routing when Seerr and Radarr/Sonarr are both configured ------------------


async def tools_and_instructions(mode: str, **env):
    # FastMCP 4's client negotiates a sessionless protocol (no initialize result), so the
    # instructions are read from the server object.
    server = create_server(make_settings(JELLYFIN_MCP_MODE=mode, **env))
    async with Client(server) as c:
        tools = {t.name: t for t in await c.list_tools()}
    return tools, server.instructions or ""


@pytest.mark.parametrize("mode", ["read-only", "standard", "admin"])
async def test_direct_adds_are_admin_only_with_seerr(mode):
    with_seerr, _ = await tools_and_instructions(mode, **SEERR_ENV, **ARR_ENV)
    arr_only, _ = await tools_and_instructions(mode, **ARR_ENV)
    for name in ("radarr_add_movie", "sonarr_add_series"):
        assert (name in with_seerr) == (mode == "admin"), (mode, name)
        assert (name in arr_only) == (mode != "read-only"), (mode, name)
    # Everything else from Radarr/Sonarr is unaffected by Seerr being configured.
    assert {"radarr_search_movie", "radarr_update_movie", "sonarr_search"} <= with_seerr.keys() or mode == "read-only"
    assert ("seerr_request" in with_seerr) == (mode != "read-only")


async def test_direct_add_descriptions_point_to_seerr():
    with_seerr, _ = await tools_and_instructions("admin", **SEERR_ENV, **ARR_ENV)
    arr_only, _ = await tools_and_instructions("admin", **ARR_ENV)
    for name in ("radarr_add_movie", "sonarr_add_series"):
        assert "request new titles with seerr_request instead" in with_seerr[name].description
        assert "seerr_request" not in arr_only[name].description
        # The note sits before Args, so parameter descriptions still parse.
        props = with_seerr[name].input_schema["properties"]
        assert "description" in props["quality_profile"], name
    assert "This is the way to add" in with_seerr["seerr_request"].description


@pytest.mark.parametrize(
    ("env", "present", "absent"),
    [
        ({}, [], ["Radarr/Sonarr", "seerr_request"]),
        (ARR_ENV, ["accept Jellyfin item IDs"], ["seerr_request"]),
        (SEERR_ENV, ["seerr_search then seerr_request", "seerr_request_status"], ["do not add titles"]),
        ({**ARR_ENV, **SEERR_ENV}, ["seerr_request", "do not add titles with radarr_add_movie"], []),
    ],
)
async def test_instructions_follow_configured_services(env, present, absent):
    _, instructions = await tools_and_instructions("standard", **env)
    assert instructions.startswith("Tools for one Jellyfin media server.")
    for text in present:
        assert text in instructions
    for text in absent:
        assert text not in instructions


# -- reading -----------------------------------------------------------------


async def test_seerr_search(seerr_mock, mcp_seerr):
    route = seerr_mock.get(f"{Q}/search").respond(json={"results": [
        {"mediaType": "movie", "id": 348, "title": "Alien", "releaseDate": "1979-05-25",
         "mediaInfo": {"status": 5, "requests": [{}]}},
        {"mediaType": "person", "id": 1, "name": "Sigourney Weaver"},
        {"mediaType": "tv", "id": 1399, "name": "Show", "firstAirDate": "2020-04-01"},
    ]})
    data = await call(mcp_seerr, "seerr_search", query="alien")
    assert params_of(route) == {"query": "alien", "page": "1"}
    assert data == [
        {"type": "movie", "tmdb_id": 348, "title": "Alien", "year": 1979, "status": "available", "requests": 1},
        {"type": "tv", "tmdb_id": 1399, "title": "Show", "year": 2020, "status": "not requested"},
    ]


async def test_seerr_list_requests(seerr_mock, mcp_seerr):
    route = seerr_mock.get(f"{Q}/request").respond(json={"pageInfo": {"results": 2}, "results": [
        movie_request(status=1, media_status=2), tv_request()]})
    data = await call(mcp_seerr, "seerr_list_requests", requested_by="kiddo", media_type="all")
    p = params_of(route)
    assert (p["filter"], p["requestedBy"], p["sortDirection"], p["take"]) == ("pending", "2", "desc", "20")
    first, second = data["requests"]
    assert (first["title"], first["year"], first["request_status"], first["media_status"]) == (
        "Nope", 2022, "pending approval", "pending")
    assert (second["title"], second["seasons"], second["requested_by"]) == ("Show", [1, 2], "kiddo")
    assert "No Seerr user 'nobody'" in await call_error(mcp_seerr, "seerr_list_requests", requested_by="nobody")


async def test_request_status_downloading_in_radarr(seerr_mock, mcp_seerr):
    seerr_mock.get(f"{Q}/request/11").respond(json=movie_request())
    seerr_mock.get(f"{R}/queue").respond(json={"records": [
        {"title": "Nope.2022", "size": 100, "sizeleft": 25, "status": "downloading", "movie": {"tmdbId": 762504}},
        {"title": "Other", "size": 10, "sizeleft": 10, "movie": {"tmdbId": 1}},
    ]})
    data = await call(mcp_seerr, "seerr_request_status", request_id=11)
    assert data["radarr"] == {"movie_id": 8, "monitored": True, "has_file": False}
    assert [d["title"] for d in data["downloading"]] == ["Nope.2022"]
    assert data["in_jellyfin"] is False
    assert data["summary"] == "Downloading 75.0%."


async def test_request_status_available_in_jellyfin(seerr_mock, mcp_seerr):
    seerr_mock.get(f"{Q}/request/11").respond(json=movie_request(media_status=5))
    seerr_mock.get(f"{R}/queue").respond(json={"records": []})
    jellyfin = seerr_mock.get("/Items").respond(json={"Items": [
        {"Id": "jf-x", "Name": "Nope", "ProviderIds": {"Tmdb": "1"}},
        {"Id": "jf-nope", "Name": "Nope", "ProviderIds": {"Tmdb": "762504"}}]})
    data = await call(mcp_seerr, "seerr_request_status", request_id=11)
    assert params_of(jellyfin)["SearchTerm"] == "Nope" and params_of(jellyfin)["userId"] == "u-alice"
    assert (data["in_jellyfin"], data["jellyfin_item_id"], data["summary"]) == (True, "jf-nope", "Available in Jellyfin.")


async def test_request_status_tv_through_sonarr(seerr_mock, mcp_seerr):
    seerr_mock.get(f"{Q}/request/12").respond(json=tv_request())
    seerr_mock.get(f"{S}/queue").respond(json={"records": [
        {"title": "Show.S01E02", "size": 50, "sizeleft": 0, "series": {"tvdbId": 999},
         "statusMessages": [{"messages": ["Waiting to import"]}]}]})
    data = await call(mcp_seerr, "seerr_request_status", request_id=12)
    assert data["sonarr"] == {"series_id": 3, "episodes": "1/3"}
    assert data["summary"] == "Downloading 100.0% (problem: Waiting to import)."


async def test_request_status_pending_and_without_arr(seerr_mock, mcp_seerr_only):
    seerr_mock.get(f"{Q}/request/11").respond(json=movie_request(status=1, media_status=2))
    data = await call(mcp_seerr_only, "seerr_request_status", request_id=11)
    assert data["summary"] == "Waiting for approval in Seerr."
    assert "radarr" not in data and "downloading" not in data


async def test_request_status_survives_radarr_outage(seerr_mock, mcp_seerr):
    seerr_mock.get(f"{Q}/request/11").respond(json=movie_request())
    seerr_mock.get(f"{R}/movie").mock(side_effect=httpx.ConnectError("refused"))
    data = await call(mcp_seerr, "seerr_request_status", request_id=11)
    assert "Can't reach Radarr" in data["notes"][0]
    assert data["summary"].startswith("Approved; not downloading yet")


async def test_seerr_list_issues(seerr_mock, mcp_seerr):
    seerr_mock.get(f"{Q}/issue").respond(json={"pageInfo": {"results": 1}, "results": [
        {"id": 5, "issueType": 3, "status": 1, "media": {"tmdbId": 348, "mediaType": "movie"},
         "createdBy": {"displayName": "Kid"}, "createdAt": "2026-11-25T00:00:00Z",
         "comments": [{"message": "No English subs"}, {"message": "Still broken"}]}]})
    data = await call(mcp_seerr, "seerr_list_issues")
    assert data["issues"] == [{"id": 5, "title": "Alien", "year": 1979, "issue_type": "subtitles", "status": "open",
                               "reported_by": "Kid", "reported_at": "2026-11-25", "comments": 2,
                               "latest_comment": "Still broken"}]


# -- changing ----------------------------------------------------------------


async def test_seerr_request_movie_and_tv(seerr_mock, mcp_seerr):
    create = seerr_mock.post(f"{Q}/request").respond(json=movie_request(status=1, media_status=2))
    data = await call(mcp_seerr, "seerr_request", media_type="movie", tmdb_id=762504, user="kid@example.com")
    assert body(create) == {"mediaType": "movie", "mediaId": 762504, "is4k": False, "userId": 2}
    assert data["request_status"] == "pending approval"

    create.respond(json=tv_request())
    await call(mcp_seerr, "seerr_request", media_type="tv", tmdb_id=1399, seasons="1, 2", is_4k=True)
    assert body(create) == {"mediaType": "tv", "mediaId": 1399, "is4k": True, "seasons": [1, 2]}
    await call(mcp_seerr, "seerr_request", media_type="tv", tmdb_id=1399)
    assert body(create)["seasons"] == "all"
    assert "seasons must be 'all'" in await call_error(mcp_seerr, "seerr_request", media_type="tv", tmdb_id=1, seasons="one")


async def test_seerr_request_conflict_is_readable(seerr_mock, mcp_seerr):
    seerr_mock.post(f"{Q}/request").respond(409, json={"message": "Request for this media already exists."})
    message = await call_error(mcp_seerr, "seerr_request", media_type="movie", tmdb_id=348)
    assert "Seerr rejected POST /api/v1/request (409). Request for this media already exists." in message


async def test_seerr_decide_request(seerr_mock, mcp_seerr):
    approve = seerr_mock.post(f"{Q}/request/11/approve").respond(json=movie_request(status=2))
    data = await call(mcp_seerr, "seerr_decide_request", request_id=11, action="approve")
    assert approve.called and data["request_status"] == "approved"


async def test_seerr_update_issue(seerr_mock, mcp_seerr):
    comment = seerr_mock.post(f"{Q}/issue/5/comment").respond(json={})
    resolve = seerr_mock.post(f"{Q}/issue/5/resolved").respond(json={"id": 5, "status": 2})
    data = await call(mcp_seerr, "seerr_update_issue", issue_id=5, action="resolve", message="Added English subs")
    assert body(comment) == {"message": "Added English subs"} and resolve.called
    assert data == {"issue_id": 5, "commented": True, "status": "resolved"}
    assert "needs a message" in await call_error(mcp_seerr, "seerr_update_issue", issue_id=5, action="comment")
