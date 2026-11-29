"""Tunarr tools. Jellyfin and Tunarr are mocked; Tunarr's responses follow its zod schemas
(ChannelSchema, ChannelLineupSchema, CondensedChannelProgrammingSchema, TerminalProgram)."""

import base64
import datetime as dt
import json
import random

import httpx
import pytest
from fastmcp import Client

from jellyfin_mcp.config import ConfigError, load_settings
from jellyfin_mcp.server import create_server
from jellyfin_mcp.tools.tunarr import pad_lineup, shuffle_keeping_episode_order

from .conftest import call, call_error, make_settings, params_of

T = "http://tunarr.test:8000/api"
TUNARR_ENV = {"TUNARR_URL": "http://tunarr.test:8000"}
NOW_MS = int(dt.datetime.now(dt.UTC).timestamp() * 1000)
MIN = 60_000

SESSION = {"type": "hls", "state": "started", "numConnections": 2, "connections": []}
CARTOONS = {
    "id": "c1", "number": 1, "name": "Cartoons", "groupTitle": "tunarr", "programCount": 2,
    "duration": 60 * MIN, "stealth": False, "onDemand": {"enabled": False}, "sessions": [SESSION],
    "transcodeConfigId": "tc-default", "startTime": NOW_MS - 600 * MIN, "disableFillerOverlay": False,
    "guideMinimumDuration": 30000, "icon": {"path": "", "width": 0, "duration": 0, "position": "bottom-right"},
    "offline": {"mode": "pic", "picture": "", "soundtrack": ""}, "streamMode": "hls", "subtitlesEnabled": False,
    "useEtvNext": False, "streamSelectionProfileId": None,
}
MOVIES = {**CARTOONS, "id": "c5", "number": 5, "name": "Movies", "stealth": True, "sessions": [], "programCount": 0,
          "duration": 0}
# GET /api/channels/{id} adds fillers (which PUT replaces) to the list entry.
CARTOONS_FULL = {**CARTOONS, "fillerCollections": [{"id": "f1", "weight": 1, "cooldownSeconds": 0}],
                 "fallback": [], "transcoding": {}}


def episode(uuid, jf_id, number, title, show="Show", season=1, duration=22 * MIN):
    return {"uuid": uuid, "type": "episode", "title": title, "episodeNumber": number, "sourceType": "jellyfin",
            "externalId": jf_id, "mediaSourceId": "ms-1", "libraryId": "lib-1", "duration": duration,
            "season": {"index": season}, "show": {"title": show}}


EP1 = episode("p-ep1", "aaaa0001", 1, "Pilot")
EP2 = episode("p-ep2", "aaaa0002", 2, "Second")
MOVIE = {"uuid": "p-mov", "type": "movie", "title": "Alien", "year": 1979, "sourceType": "jellyfin",
         "externalId": "bbbb0001", "mediaSourceId": "ms-1", "libraryId": "lib-2", "duration": 117 * MIN}
KNOWN = {p["externalId"]: p for p in (EP1, EP2, MOVIE)}  # Tunarr hasn't imported aaaa0003
# Cartoons (c1) uses this list, as CARTOONS_FULL's fillerCollections says.
FILLER = {"id": "f1", "name": "80s Ads", "contentCount": 1}

JF_ITEMS = {
    "ssss0001": {"Id": "ssss0001", "Type": "Series", "Name": "Show"},
    "bbbb0001": {"Id": "bbbb0001", "Type": "Movie", "Name": "Alien"},
}
JF_EPISODES = [{"Id": f"aaaa000{n}", "Type": "Episode", "Name": name, "SeriesName": "Show",
                "SeriesId": "ssss0001", "ParentIndexNumber": 1, "IndexNumber": n}
               for n, name in ((1, "Pilot"), (2, "Second"), (3, "Third"))]


def body(route, i=-1):
    return json.loads(route.calls[i].request.content)


def lookup(request):
    keys = body_of(request)["externalIds"]
    out = {}
    for key in keys:
        source, server, item = key.split("|")
        if source == "jellyfin" and server == "ms-1" and item in KNOWN:
            # As on a live Tunarr 2026.11.3: the lookup's episodes carry no show or season.
            out[KNOWN[item]["uuid"]] = {k: v for k, v in KNOWN[item].items() if k not in ("show", "season")}
    return httpx.Response(200, json=out)


def body_of(request):
    return json.loads(request.content)


def jellyfin_items(request):
    """GET /Items: the show's episodes by ParentId; for Genres=Comedy, the show and the movie."""
    params = request.url.params
    if params.get("ParentId") == "ssss0001":
        found = JF_EPISODES
    elif "Comedy" in params.get("Genres", "").split("|"):
        wanted = params["IncludeItemTypes"].split(",")
        found = [i for i in (JF_ITEMS["ssss0001"], JF_ITEMS["bbbb0001"]) if i["Type"] in wanted]
    else:
        found = []
    return httpx.Response(200, json={"Items": found, "TotalRecordCount": len(found)})


@pytest.fixture
def tunarr(jf):
    jf.get(f"{T}/channels").respond(json=[MOVIES, CARTOONS])
    jf.get(f"{T}/channels/c1").respond(json=CARTOONS_FULL)
    jf.get(f"{T}/channels/c5").respond(json={**MOVIES, "fillerCollections": []})
    jf.get(f"{T}/filler-lists").respond(json=[FILLER])
    jf.get(f"{T}/filler-lists/f1/programs").respond(json=[
        {"type": "content", "id": "p-mov", "duration": MOVIE["duration"], "program": MOVIE}])
    jf.get(f"{T}/transcode_configs").respond(json=[
        {"id": "tc-other", "name": "Low", "isDefault": False}, {"id": "tc-default", "name": "Default", "isDefault": True}])
    jf.get(f"{T}/media-sources").respond(json=[
        {"id": "ms-1", "name": "Jellyfin", "type": "jellyfin", "uri": "http://jf.test:8096", "accessToken": "SECRET"},
        {"id": "ms-p", "name": "Plex", "type": "plex", "uri": "http://plex"},
    ])
    jf.lookup = jf.post(f"{T}/programming/batch/lookup").mock(side_effect=lookup)
    jf.programming = jf.get(f"{T}/channels/c1/programming").respond(json={
        "name": "Cartoons", "number": 1, "totalPrograms": 2,
        "lineup": [{"type": "content", "id": "p-ep1", "duration": 22 * MIN},
                   {"type": "flex", "duration": 5 * MIN}],
        "programs": {"p-ep1": {"type": "content", "id": "p-ep1", "duration": 22 * MIN, "program": EP1}},
        "startTimeOffsets": [0, 22 * MIN],
    })
    jf.get("/Items/ssss0001").respond(json=JF_ITEMS["ssss0001"])
    jf.get("/Items/bbbb0001").respond(json=JF_ITEMS["bbbb0001"])
    jf.children = jf.get("/Items").mock(side_effect=jellyfin_items)
    return jf


async def client_for(mode="standard", **extra):
    return Client(create_server(make_settings(JELLYFIN_MCP_MODE=mode, **TUNARR_ENV, **extra)))


@pytest.fixture
async def mcp_tunarr():
    async with await client_for() as c:
        yield c


@pytest.fixture
async def mcp_tunarr_admin():
    async with await client_for("admin") as c:
        yield c


# -- config and registration ------------------------------------------------


def test_tunarr_config():
    base = {"JELLYFIN_URL": "http://jf", "JELLYFIN_API_KEY": "k", "JELLYFIN_USERNAME": "a"}
    s = load_settings({**base, "TUNARR_URL": "http://t:8000/"})
    assert (s.tunarr.url, s.tunarr.username, s.tunarr.status_path) == ("http://t:8000", "", "/api/version")
    assert load_settings(base).tunarr is None
    auth = load_settings({**base, "TUNARR_URL": "http://t", "TUNARR_USERNAME": "u", "TUNARR_PASSWORD": "p"}).tunarr
    assert (auth.username, auth.password) == ("u", "p")
    with pytest.raises(ConfigError, match="set TUNARR_PASSWORD too"):
        load_settings({**base, "TUNARR_URL": "http://t", "TUNARR_USERNAME": "u"})
    with pytest.raises(ConfigError, match="TUNARR_URL isn't"):
        load_settings({**base, "TUNARR_USERNAME": "u", "TUNARR_PASSWORD": "p"})
    with pytest.raises(ConfigError, match="must start with http"):
        load_settings({**base, "TUNARR_URL": "tunarr:8000"})


READ_TOOLS = {"tunarr_list_channels", "tunarr_guide", "tunarr_channel_programming", "tunarr_list_filler_lists"}
WRITE_TOOLS = {"tunarr_create_channel", "tunarr_update_channel", "tunarr_add_to_channel", "tunarr_pad_channel",
               "tunarr_create_filler_list", "tunarr_update_filler_list", "tunarr_set_channel_filler"}


@pytest.mark.parametrize(("mode", "expected"), [
    ("read-only", READ_TOOLS),
    ("standard", READ_TOOLS | WRITE_TOOLS),
])
async def test_tunarr_tools_per_mode(mode, expected):
    async with Client(create_server(make_settings(JELLYFIN_MCP_MODE=mode))) as plain:
        base = {t.name for t in await plain.list_tools()}
    async with await client_for(mode) as c:
        assert {t.name for t in await c.list_tools()} - base == expected


async def test_tunarr_admin_tools_and_hints():
    async with await client_for("admin") as c:
        tools = {t.name: t for t in await c.list_tools() if t.name.startswith("tunarr_")}
    assert set(tools) == READ_TOOLS | WRITE_TOOLS | {"tunarr_delete_channel", "tunarr_delete_filler_list"}
    for name in ("tunarr_delete_channel", "tunarr_delete_filler_list", "tunarr_pad_channel"):
        assert tools[name].annotations.destructive_hint is True, name
        assert tools[name].annotations.read_only_hint is False, name
    assert tools["tunarr_set_channel_filler"].annotations.destructive_hint is False
    assert tools["tunarr_guide"].annotations.read_only_hint is True
    add = tools["tunarr_add_to_channel"].annotations
    assert add.destructive_hint is False and add.idempotent_hint is False


async def test_no_tunarr_tools_in_user_mode(tmp_path):
    settings = make_settings(JELLYFIN_MCP_MODE="user", MCP_TRANSPORT="http", MCP_PUBLIC_URL="https://mcp.example.com",
                             JELLYFIN_MCP_DATA_DIR=str(tmp_path), **TUNARR_ENV)
    server = create_server(settings)
    async with Client(server) as c:
        assert not [t.name for t in await c.list_tools() if t.name.startswith("tunarr_")]
    assert "tunarr" not in (server.instructions or "")


def test_instructions_mention_tunarr_only_when_configured():
    assert "tunarr_add_to_channel" in create_server(make_settings(**TUNARR_ENV)).instructions
    assert "tunarr" not in create_server(make_settings()).instructions


# -- auth and errors -----------------------------------------------------------


async def test_basic_auth_sent_when_configured(tunarr):
    async with await client_for(TUNARR_USERNAME="tv", TUNARR_PASSWORD="pw") as c:
        await call(c, "tunarr_list_channels")
    expected = "Basic " + base64.b64encode(b"tv:pw").decode()
    sent = [call_.request for call_ in tunarr.calls if call_.request.url.host == "tunarr.test"]
    assert sent and all(r.headers["authorization"] == expected for r in sent)


async def test_no_auth_header_without_credentials(tunarr, mcp_tunarr):
    await call(mcp_tunarr, "tunarr_list_channels")
    sent = [c.request for c in tunarr.calls if c.request.url.host == "tunarr.test"]
    assert sent and all("authorization" not in r.headers for r in sent)


async def test_401_explains_the_sign_in(jf, mcp_tunarr):
    jf.get(f"{T}/channels").respond(401, text="Authentication required")
    err = await call_error(mcp_tunarr, "tunarr_list_channels")
    assert "TUNARR_USERNAME" in err and "TUNARR_BASIC_AUTH_USER" in err


async def test_unknown_channel_lists_channels(tunarr, mcp_tunarr):
    err = await call_error(mcp_tunarr, "tunarr_channel_programming", channel="Sports")
    assert "No Tunarr channel 'Sports'" in err and "1 Cartoons" in err and "5 Movies" in err


# -- read tools -----------------------------------------------------------------


async def test_list_channels(tunarr, mcp_tunarr):
    channels = await call(mcp_tunarr, "tunarr_list_channels")
    assert [c["number"] for c in channels] == [1, 5]
    assert channels[0] == {"number": 1, "name": "Cartoons", "id": "c1", "group": "tunarr", "programs": 2,
                           "cycle_hours": 1.0, "viewers": 2}
    assert channels[1]["stealth"] is True and "viewers" not in channels[1]


def guide_program(start, length, program=None, **extra):
    if program is None:
        return {"type": "flex", "start": start, "stop": start + length, "duration": length, "title": "Off air", **extra}
    return {"type": "content", "id": program["uuid"], "start": start, "stop": start + length, "duration": length,
            "program": program, **extra}


async def test_guide_now_and_next_for_every_channel(tunarr, mcp_tunarr):
    tunarr.all_lineups = tunarr.get(f"{T}/channels/all/lineups").respond(json=[
        {"id": "c5", "number": 5, "name": "Movies", "programs": [guide_program(NOW_MS - 10 * MIN, 117 * MIN, MOVIE)]},
        {"id": "c1", "number": 1, "name": "Cartoons", "programs": [
            guide_program(NOW_MS - 40 * MIN, 22 * MIN, EP1),  # already over
            guide_program(NOW_MS - 5 * MIN, 22 * MIN, EP2),
            guide_program(NOW_MS + 17 * MIN, 5 * MIN),
        ]},
    ])
    guide = await call(mcp_tunarr, "tunarr_guide")
    first, second = guide["channels"]
    assert first["number"] == 1
    assert first["now"]["title"] == "Show S01E02 Second" and first["now"]["jellyfin_item_id"] == "aaaa0002"
    assert first["next"] == {"start": first["next"]["start"], "stop": first["next"]["stop"],
                             "type": "flex", "title": "Off air"}
    assert second["now"]["title"] == "Alien (1979)" and "next" not in second
    params = params_of(tunarr.all_lineups)
    assert params["from"].endswith("Z") and params["to"].endswith("Z")


async def test_guide_for_one_channel(tunarr, mcp_tunarr):
    route = tunarr.get(f"{T}/channels/c1/lineup").respond(json={"id": "c1", "number": 1, "name": "Cartoons", "programs": [
        guide_program(NOW_MS - 5 * MIN, 22 * MIN, EP1),
        {"type": "redirect", "start": NOW_MS + 17 * MIN, "stop": NOW_MS + 47 * MIN, "duration": 30 * MIN,
         "channel": "c5", "channelNumber": 5, "channelName": "Movies"},
    ]})
    guide = await call(mcp_tunarr, "tunarr_guide", channel=1, hours=2)
    assert guide["channel"] == "Cartoons" and guide["hours"] == 2
    assert guide["programs"][0]["on_now"] is True
    assert guide["programs"][0]["start"].endswith("Z")
    assert guide["programs"][1]["title"] == "Redirect to Movies (5)"
    params = params_of(route)
    span = dt.datetime.fromisoformat(params["to"]) - dt.datetime.fromisoformat(params["from"])
    assert span == dt.timedelta(hours=2)


async def test_channel_programming(tunarr, mcp_tunarr):
    out = await call(mcp_tunarr, "tunarr_channel_programming", channel="cartoons", limit=1)
    assert params_of(tunarr.programming) == {"offset": "0", "limit": "1"}
    assert out["total_items"] == 2 and out["cycle_hours"] == 1.0
    assert out["items"][0] == {"index": 0, "duration_min": 22.0, "title": "Show S01E01 Pilot", "type": "episode",
                               "jellyfin_item_id": "aaaa0001", "tunarr_program_id": "p-ep1"}
    assert out["items"][1]["type"] == "flex"
    assert "schedule" not in out


# -- create and edit -------------------------------------------------------------


async def test_create_channel(tunarr, mcp_tunarr):
    route = tunarr.post(f"{T}/channels").mock(side_effect=lambda r: httpx.Response(201, json={
        **body_of(r)["channel"], "programCount": 0, "sessions": []}))
    out = await call(mcp_tunarr, "tunarr_create_channel", name="Saturday Morning", group="Kids")
    sent = body(route)
    assert sent["type"] == "new"
    ch = sent["channel"]
    assert (ch["name"], ch["number"], ch["groupTitle"], ch["transcodeConfigId"]) == ("Saturday Morning", 6, "Kids",
                                                                                    "tc-default")
    assert len(ch["id"]) == 36 and ch["startTime"] % 60_000 == 0 and ch["streamMode"] == "hls"
    assert "programCount" not in ch
    assert out["number"] == 6 and out["transcode_config"] == "Default"


async def test_create_channel_refuses_a_taken_number(tunarr, mcp_tunarr):
    route = tunarr.post(f"{T}/channels")
    err = await call_error(mcp_tunarr, "tunarr_create_channel", name="Dup", number=5)
    assert "number 5 is taken by 'Movies'" in err and not route.called


async def test_create_channel_with_unknown_transcode_config(tunarr, mcp_tunarr):
    err = await call_error(mcp_tunarr, "tunarr_create_channel", name="X", transcode_config="4K")
    assert "No Tunarr transcode config '4K'" in err and "Default" in err


async def test_update_channel_keeps_other_settings(tunarr, mcp_tunarr):
    route = tunarr.put(f"{T}/channels/c1").mock(side_effect=lambda r: httpx.Response(200, json=body_of(r)))
    out = await call(mcp_tunarr, "tunarr_update_channel", channel="1", name="Toons", on_demand=True,
                     transcode_config="low")
    sent = body(route)
    assert sent["name"] == "Toons" and sent["onDemand"] == {"enabled": True} and sent["transcodeConfigId"] == "tc-other"
    # PUT replaces the channel's fillers with the posted list, so they're sent back unchanged.
    assert sent["fillerCollections"] == CARTOONS_FULL["fillerCollections"]
    for dropped in ("programCount", "sessions", "fallback", "transcoding", "startTime"):
        assert dropped not in sent
    assert out["changed"] == {"name": "Toons", "on_demand": True, "transcode_config": "Low"}


async def test_channel_icons(tunarr, mcp_tunarr):
    url = "http://tunarr.test:8000/images/uploads/abc.webp"
    created = tunarr.post(f"{T}/channels").mock(side_effect=lambda r: httpx.Response(201, json=body_of(r)["channel"]))
    await call(mcp_tunarr, "tunarr_create_channel", name="Comedy", icon_url=url)
    assert body(created)["channel"]["icon"] == {**CARTOONS["icon"], "path": url}

    updated = tunarr.put(f"{T}/channels/c1").mock(side_effect=lambda r: httpx.Response(200, json=body_of(r)))
    out = await call(mcp_tunarr, "tunarr_update_channel", channel=1, icon_url=url)
    assert body(updated)["icon"] == {**CARTOONS_FULL["icon"], "path": url} and out["changed"] == {"icon_url": url}
    await call(mcp_tunarr, "tunarr_update_channel", channel=1, icon_url="")
    assert body(updated)["icon"]["path"] == ""
    err = await call_error(mcp_tunarr, "tunarr_update_channel", channel=1, icon_url="C:/icons/a.webp")
    assert "must be an http(s) URL" in err


async def test_update_channel_needs_a_change(tunarr, mcp_tunarr):
    assert "Nothing to change" in await call_error(mcp_tunarr, "tunarr_update_channel", channel=1)


async def test_update_channel_refuses_a_taken_number(tunarr, mcp_tunarr):
    err = await call_error(mcp_tunarr, "tunarr_update_channel", channel=1, number=5)
    assert "taken by 'Movies'" in err


# -- adding Jellyfin media -------------------------------------------------------


async def test_add_show_and_movie(tunarr, mcp_tunarr):
    route = tunarr.post(f"{T}/channels/c1/programming").respond(json={"totalPrograms": 4, "lineup": [], "programs": {},
                                                                      "startTimeOffsets": []})
    out = await call(mcp_tunarr, "tunarr_add_to_channel", channel="Cartoons", jellyfin_item_ids="ssss0001, bbbb0001")

    # The series became its episodes, in season/episode order, without missing ones.
    params = params_of(tunarr.children)
    assert params["ParentId"] == "ssss0001" and params["IncludeItemTypes"] == "Episode"
    assert params["SortBy"].startswith("ParentIndexNumber,IndexNumber") and params["IsMissing"] == "false"
    assert params["userId"] == "u-alice"
    # Each Jellyfin ID is looked up against the Jellyfin media source only.
    keys = body(tunarr.lookup)["externalIds"]
    assert "jellyfin|ms-1|aaaa0001" in keys and all(k.startswith("jellyfin|ms-1|") for k in keys)

    # EP1 is already on the channel; the third episode isn't in Tunarr.
    assert body(route) == {"type": "manual", "append": True, "lineup": [
        {"type": "content", "id": "p-ep2", "duration": 22 * MIN},
        {"type": "content", "id": "p-mov", "duration": 117 * MIN},
    ]}
    assert out["added"] == 2 and out["total_items"] == 4 and out["already_on_channel"] == 1
    assert out["sample"] == ["Show S01E02 Second", "Alien (1979)"]
    assert out["not_in_tunarr"] == [{"jellyfin_item_id": "aaaa0003", "name": "Third"}]
    assert any("Media Sources" in n for n in out["notes"])


async def test_add_dry_run_and_duplicates(tunarr, mcp_tunarr):
    route = tunarr.post(f"{T}/channels/c1/programming")
    out = await call(mcp_tunarr, "tunarr_add_to_channel", channel=1, jellyfin_item_ids="ssss0001",
                     skip_existing=False, dry_run=True)
    assert not route.called
    assert out["dry_run"] is True and out["would_add"] == 2 and out["would_add_hours"] == 0.7
    assert "already_on_channel" not in out


async def test_add_by_genre(tunarr, mcp_tunarr):
    route = tunarr.post(f"{T}/channels/c1/programming").respond(json={"totalPrograms": 4})
    out = await call(mcp_tunarr, "tunarr_add_to_channel", channel=1, genres="Comedy, Drama")
    genre_query = next(c.request.url.params for c in tunarr.children.calls if "Genres" in c.request.url.params)
    assert genre_query["Genres"] == "Comedy|Drama" and genre_query["IncludeItemTypes"] == "Movie,Series"
    assert genre_query["userId"] == "u-alice" and genre_query["Recursive"] == "true"
    # The show became its episodes (EP1 is already on the channel, the third isn't in Tunarr).
    assert [i["id"] for i in body(route)["lineup"]] == ["p-ep2", "p-mov"]
    assert out["added"] == 2 and out["by_type"] == {"episode": 1, "movie": 1}


def test_shuffle_keeps_each_shows_episodes_in_order():
    shows = {"a": [f"a{n}" for n in range(30)], "b": [f"b{n}" for n in range(20)]}
    movies = [f"m{n}" for n in range(10)]
    programs = [{"id": i} for i in shows["a"] + shows["b"] + movies]
    groups = ["A"] * 30 + ["B"] * 20 + movies
    out = [p["id"] for p in shuffle_keeping_episode_order(programs, groups, random.Random(7))]
    assert sorted(out) == sorted(p["id"] for p in programs)
    for show, episodes in shows.items():
        assert [i for i in out if i.startswith(show)] == episodes
    assert out != [p["id"] for p in programs]
    # Long shows spread over the cycle: the first and second halves both have episodes of each.
    assert all(any(i.startswith(s) for i in half) for s in "ab" for half in (out[:30], out[30:]))


async def test_add_shuffled_keeps_episode_order(tunarr, mcp_tunarr):
    route = tunarr.post(f"{T}/channels/c1/programming").respond(json={"totalPrograms": 4})
    await call(mcp_tunarr, "tunarr_add_to_channel", channel=1, jellyfin_item_ids="ssss0001,bbbb0001",
               skip_existing=False, shuffle=True)
    ids = [i["id"] for i in body(route)["lineup"]]
    assert sorted(ids) == ["p-ep1", "p-ep2", "p-mov"]
    assert ids.index("p-ep1") < ids.index("p-ep2")


async def test_add_by_genre_and_type(tunarr, mcp_tunarr):
    out = await call(mcp_tunarr, "tunarr_add_to_channel", channel=1, genres="Comedy", media_types="Movie",
                     dry_run=True)
    assert out["would_add"] == 1 and out["sample"] == ["Alien (1979)"]


async def test_add_by_unknown_genre_or_type(tunarr, mcp_tunarr):
    out = await call(mcp_tunarr, "tunarr_add_to_channel", channel=1, genres="Polka", dry_run=True)
    assert out["would_add"] == 0 and any("Polka" in n for n in out["notes"])
    err = await call_error(mcp_tunarr, "tunarr_add_to_channel", channel=1, genres="Comedy", media_types="Book")
    assert "Unknown media type(s) Book" in err
    assert "item IDs, genres" in await call_error(mcp_tunarr, "tunarr_add_to_channel", channel=1)


async def test_add_with_nothing_new_posts_nothing(tunarr, mcp_tunarr):
    tunarr.get("/Items/aaaa0001").respond(json=JF_EPISODES[0])
    route = tunarr.post(f"{T}/channels/c1/programming")
    out = await call(mcp_tunarr, "tunarr_add_to_channel", channel=1, jellyfin_item_ids="aaaa0001")
    assert not route.called
    assert out["added"] == 0 and out["total_items"] == 2 and out["already_on_channel"] == 1
    assert "dry_run" not in out


async def test_add_accepts_dashed_jellyfin_ids(tunarr, mcp_tunarr):
    tunarr.get("/Items/bbbb-0001").respond(json={"Id": "bbbb-0001", "Type": "Movie", "Name": "Alien"})
    out = await call(mcp_tunarr, "tunarr_add_to_channel", channel=1, jellyfin_item_ids="bbbb-0001", dry_run=True)
    assert out["would_add"] == 1 and "jellyfin|ms-1|bbbb0001" in body(tunarr.lookup)["externalIds"]


async def test_add_refuses_slot_scheduled_channels(tunarr, mcp_tunarr):
    tunarr.get(f"{T}/channels/c1/programming").respond(json={
        "totalPrograms": 0, "lineup": [], "programs": {}, "startTimeOffsets": [],
        "schedule": {"type": "time", "slots": [], "period": "day"}})
    route = tunarr.post(f"{T}/channels/c1/programming")
    err = await call_error(mcp_tunarr, "tunarr_add_to_channel", channel=1, jellyfin_item_ids="bbbb0001")
    assert "time slot schedule" in err and not route.called


async def test_add_without_a_jellyfin_source(tunarr, mcp_tunarr):
    tunarr.get(f"{T}/media-sources").respond(json=[{"id": "ms-p", "type": "plex", "name": "Plex"}])
    err = await call_error(mcp_tunarr, "tunarr_add_to_channel", channel=1, jellyfin_item_ids="bbbb0001")
    assert "no Jellyfin media source" in err


async def test_tunarr_validation_error_is_readable(tunarr, mcp_tunarr):
    tunarr.post(f"{T}/channels/c1/programming").respond(400, json="The new lineup is invalid: items.0: bad")
    err = await call_error(mcp_tunarr, "tunarr_add_to_channel", channel=1, jellyfin_item_ids="bbbb0001")
    assert "Tunarr rejected POST /api/channels/c1/programming (400)" in err and "lineup is invalid" in err


# -- delete -----------------------------------------------------------------------


async def test_delete_dry_run_by_default(tunarr, mcp_tunarr_admin):
    route = tunarr.delete(f"{T}/channels/c5")
    out = await call(mcp_tunarr_admin, "tunarr_delete_channel", channel="Movies")
    assert out["dry_run"] is True and out["would_delete"]["number"] == 5 and not route.called


async def test_delete_refuses_while_watched_unless_forced(tunarr, mcp_tunarr_admin):
    route = tunarr.delete(f"{T}/channels/c1").respond(200)
    err = await call_error(mcp_tunarr_admin, "tunarr_delete_channel", channel=1, dry_run=False)
    assert "2 viewer(s)" in err and not route.called
    out = await call(mcp_tunarr_admin, "tunarr_delete_channel", channel=1, dry_run=False, force=True)
    assert route.called and out["deleted"]["name"] == "Cartoons"


async def test_media_source_tokens_never_reach_the_model(tunarr, mcp_tunarr):
    out = await call(mcp_tunarr, "tunarr_add_to_channel", channel=1, jellyfin_item_ids="bbbb0001", dry_run=True)
    assert "SECRET" not in json.dumps(out)


# -- breaks (padding) -------------------------------------------------------------


HALF_HOUR = 30 * MIN


def content(uuid, minutes):
    return {"type": "content", "id": uuid, "duration": minutes * MIN}


def test_pad_lineup_starts_programs_on_the_clock():
    start = 1000 * HALF_HOUR + 12 * MIN  # 12 minutes past a half hour
    lineup = [content("a", 22), content("b", 117), {"type": "flex", "duration": 5 * MIN}, content("c", 20)]
    padded, stats = pad_lineup(lineup, start, 30, 30_000)
    assert [(i["type"], i.get("id"), i["duration"] // MIN) for i in padded] == [
        ("content", "a", 22), ("flex", None, 26), ("content", "b", 117), ("flex", None, 3),
        ("content", "c", 20), ("flex", None, 10)]
    assert stats["breaks"] == 3 and stats["removed_flex"] == 1 and stats["average_break_min"] == 13.0
    assert stats["cycle_hours"] == 3.3
    # Padding again changes nothing.
    assert pad_lineup(padded, start, 30, 30_000)[0] == padded


def test_pad_lineup_leaves_out_short_breaks():
    start = 1000 * HALF_HOUR + 12 * MIN
    padded, stats = pad_lineup([content("a", 22), content("b", 117), content("c", 20)], start, 30, 5 * MIN)
    # The 3-minute break after b is too short; c starts 3 minutes late, then the clock is caught up.
    assert [i["duration"] // MIN for i in padded] == [22, 26, 117, 20, 13]
    assert stats["breaks"] == 2


async def test_pad_channel(tunarr, mcp_tunarr):
    route = tunarr.post(f"{T}/channels/c1/programming").respond(json={"totalPrograms": 2})
    dry = await call(mcp_tunarr, "tunarr_pad_channel", channel=1, minutes=15, min_break_seconds=0)
    assert dry["dry_run"] is True and not route.called and dry["removed_flex"] == 1
    assert "note" not in dry  # Cartoons has a filler list

    out = await call(mcp_tunarr, "tunarr_pad_channel", channel=1, minutes=15, min_break_seconds=0, dry_run=False)
    sent = body(route)
    assert sent["type"] == "manual" and sent["append"] is False
    assert sent["lineup"][0] == {"type": "content", "id": "p-ep1", "duration": 22 * MIN}
    assert all(i["type"] == "content" or i["duration"] > 0 for i in sent["lineup"])
    end = CARTOONS["startTime"] + sum(i["duration"] for i in sent["lineup"])
    assert end % (15 * MIN) == 0
    assert out["total_items"] == 2


async def test_pad_channel_without_filler_explains_the_offline_screen(tunarr, mcp_tunarr):
    tunarr.get(f"{T}/channels/c1").respond(json={**CARTOONS_FULL, "fillerCollections": []})
    out = await call(mcp_tunarr, "tunarr_pad_channel", channel=1)
    assert "offline screen" in out["note"] and "tunarr_set_channel_filler" in out["note"]


async def test_pad_channel_refuses_slot_schedules(tunarr, mcp_tunarr):
    tunarr.get(f"{T}/channels/c1/programming").respond(json={
        "totalPrograms": 1, "lineup": [content("a", 22)], "programs": {}, "startTimeOffsets": [0],
        "schedule": {"type": "random", "slots": []}})
    assert "random slot schedule" in await call_error(mcp_tunarr, "tunarr_pad_channel", channel=1, dry_run=False)


# -- filler lists -----------------------------------------------------------------


async def test_list_filler_lists(tunarr, mcp_tunarr):
    out = await call(mcp_tunarr, "tunarr_list_filler_lists")
    assert out["filler_lists"] == [{"id": "f1", "name": "80s Ads", "items": 1, "channels": [
        {"number": 1, "channel": "Cartoons", "weight": 1, "cooldown_minutes": 0.0}]}]
    one = await call(mcp_tunarr, "tunarr_list_filler_lists", filler_list="80s ads")
    assert one["total_items"] == 1 and one["items"][0]["title"] == "Alien (1979)"
    assert "No Tunarr filler list 'Promos'" in await call_error(mcp_tunarr, "tunarr_list_filler_lists",
                                                                  filler_list="Promos")


async def test_create_filler_list(tunarr, mcp_tunarr):
    route = tunarr.post(f"{T}/filler-lists").respond(201, json={"id": "f2"})
    out = await call(mcp_tunarr, "tunarr_create_filler_list", name="Station IDs",
                     jellyfin_item_ids="ssss0001,bbbb0001,bbbb0001")
    sent = body(route)
    assert sent["name"] == "Station IDs"
    # Tunarr validates whole programs, so each entry carries the program the lookup returned.
    assert [(p["type"], p["id"], p["program"]["uuid"]) for p in sent["programs"]] == [
        ("content", "p-ep1", "p-ep1"), ("content", "p-ep2", "p-ep2"), ("content", "p-mov", "p-mov")]
    assert out["id"] == "f2" and out["items"] == 3 and out["by_type"] == {"episode": 2, "movie": 1}
    assert out["not_in_tunarr"] == [{"jellyfin_item_id": "aaaa0003", "name": "Third"}]


async def test_create_filler_list_refusals(tunarr, mcp_tunarr):
    assert "exists" in await call_error(mcp_tunarr, "tunarr_create_filler_list", name="80s ads",
                                        jellyfin_item_ids="bbbb0001")
    tunarr.get("/Items/aaaa0003").respond(json=JF_EPISODES[2])
    err = await call_error(mcp_tunarr, "tunarr_create_filler_list", name="New", jellyfin_item_ids="aaaa0003")
    assert "none of those items are in Tunarr" in err


async def test_update_filler_list(tunarr, mcp_tunarr):
    route = tunarr.put(f"{T}/filler-lists/f1").respond(json={"id": "f1", "name": "Ads", "contentCount": 2})
    out = await call(mcp_tunarr, "tunarr_update_filler_list", filler_list="80s Ads", name="Ads",
                     add_jellyfin_item_ids="ssss0001", remove_jellyfin_item_ids="bbbb0001")
    sent = body(route)
    assert sent["name"] == "Ads" and [p["id"] for p in sent["programs"]] == ["p-ep1", "p-ep2"]
    assert (out["added"], out["removed"], out["total_items"]) == (2, 1, 2)
    assert out["removed_sample"] == ["Alien (1979)"]


async def test_update_filler_list_refusals(tunarr, mcp_tunarr):
    route = tunarr.put(f"{T}/filler-lists/f1")
    assert "Nothing to change" in await call_error(mcp_tunarr, "tunarr_update_filler_list", filler_list="f1",
                                                   add_jellyfin_item_ids="bbbb0001")
    assert "leave the list empty" in await call_error(mcp_tunarr, "tunarr_update_filler_list", filler_list="f1",
                                                      remove_jellyfin_item_ids="bbbb0001")
    assert not route.called


async def test_delete_filler_list(tunarr, mcp_tunarr_admin):
    route = tunarr.delete(f"{T}/filler-lists/f1").respond(200)
    dry = await call(mcp_tunarr_admin, "tunarr_delete_filler_list", filler_list="80s ads")
    assert dry["would_delete"]["used_by_channels"] == [1] and not route.called
    out = await call(mcp_tunarr_admin, "tunarr_delete_filler_list", filler_list="80s ads", dry_run=False)
    assert route.called and out["deleted"]["name"] == "80s Ads"


async def test_attach_filler_to_all_channels(tunarr, mcp_tunarr):
    route = tunarr.post(f"{T}/channels/bulk/fillers").respond(json={"added": 1, "updated": 1})
    out = await call(mcp_tunarr, "tunarr_set_channel_filler", channels="all", filler_list="80s ads",
                     weight=2, cooldown_minutes=10)
    assert body(route) == {"channelIds": ["c1", "c5"], "mode": "add",
                           "fillers": [{"fillerShowId": "f1", "weight": 2, "cooldownSeconds": 600}]}
    assert out["attached_to"] == ["1 Cartoons", "5 Movies"] and "tunarr_pad_channel" in out["note"]
    assert "No Tunarr channel 'Sports'" in await call_error(mcp_tunarr, "tunarr_set_channel_filler",
                                                            channels="1,Sports", filler_list="f1")


async def test_detach_filler(tunarr, mcp_tunarr):
    c1 = tunarr.put(f"{T}/channels/c1").respond(json=CARTOONS)
    c5 = tunarr.put(f"{T}/channels/c5").respond(json=MOVIES)
    out = await call(mcp_tunarr, "tunarr_set_channel_filler", channels="1, Movies", filler_list="f1", remove=True)
    assert out["detached_from"] == ["1 Cartoons"] and not c5.called
    sent = body(c1)
    assert sent["fillerCollections"] == [] and sent["name"] == "Cartoons"
    for dropped in ("programCount", "sessions", "startTime"):
        assert dropped not in sent
