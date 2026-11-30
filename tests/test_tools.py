"""Tool behaviour against a mocked Jellyfin: the requests sent and the shape returned."""

import json

import httpx
import pytest
from fastmcp import Client

from jellyfin_mcp.server import create_server

from .conftest import call, call_error, make_settings, params_of
from .test_summarize import STREAMS_1080_SDR, STREAMS_4K_HDR

EMPTY = {"Items": [], "TotalRecordCount": 0}


async def test_browse_library_filters(jf, mcp_client):
    route = jf.get("/Items").respond(json={"Items": [{"Id": "m1", "Name": "M", "Type": "Movie"}], "TotalRecordCount": 1})
    data = await call(
        mcp_client,
        "browse_library",
        media_type="Movie",
        genres="Sci-Fi, Drama",
        person_ids="p1,p2",
        years="1999",
        played=False,
        favorites_only=True,
        min_community_rating=7.5,
        user="bob",
    )
    p = params_of(route)
    assert p["userId"] == "u-bob"
    assert p["Genres"] == "Sci-Fi|Drama"
    assert p["PersonIds"] == "p1,p2"
    assert p["Years"] == "1999"
    assert p["Filters"] == "IsUnplayed,IsFavorite"
    assert p["MinCommunityRating"] == "7.5"
    assert data == {"total_count": 1, "items": [{"id": "m1", "name": "M", "type": "Movie"}]}


async def test_browse_library_defaults_to_configured_user(jf, mcp_client):
    route = jf.get("/Items").respond(json=EMPTY)
    await call(mcp_client, "browse_library")
    p = params_of(route)
    assert p["userId"] == "u-alice"
    assert "Filters" not in p and "Genres" not in p


async def test_continue_watching(jf, mcp_client):
    route = jf.get("/Items").respond(
        json={"Items": [{"Id": "e1", "Name": "Ep", "Type": "Episode", "UserData": {"PlayedPercentage": 30}}],
              "TotalRecordCount": 1}
    )
    data = await call(mcp_client, "get_continue_watching", media_type="Episode")
    p = params_of(route)
    assert (p["Filters"], p["SortBy"], p["IncludeItemTypes"]) == ("IsResumable", "DatePlayed", "Episode")
    assert data["items"][0]["user_data"] == {"progress_percent": 30}


async def test_next_up_and_upcoming(jf, mcp_client):
    next_up = jf.get("/Shows/NextUp").respond(json=EMPTY)
    upcoming = jf.get("/Shows/Upcoming").respond(json=EMPTY)
    await call(mcp_client, "get_next_up", series_id="s1", limit=5)
    await call(mcp_client, "get_upcoming_episodes")
    p = params_of(next_up)
    assert (p["SeriesId"], p["Limit"], p["userId"]) == ("s1", "5", "u-alice")
    assert params_of(upcoming)["userId"] == "u-alice"


async def test_seasons_and_episodes(jf, mcp_client):
    jf.get("/Shows/s1/Seasons").respond(
        json={"Items": [{"Id": "se0", "Name": "Specials", "Type": "Season", "IndexNumber": 0,
                         "UserData": {"UnplayedItemCount": 3}}]}
    )
    episodes = jf.get("/Shows/s1/Episodes").respond(json=EMPTY)
    seasons = await call(mcp_client, "get_seasons", series_id="s1")
    assert seasons == [{"id": "se0", "name": "Specials", "type": "Season", "season_number": 0,
                        "user_data": {"unplayed_count": 3}}]
    await call(mcp_client, "get_episodes", series_id="s1", season_number=0)
    assert params_of(episodes)["Season"] == "0"
    await call(mcp_client, "get_episodes", series_id="s1", season_id="se0", season_number=2)
    p = params_of(episodes)
    assert p["SeasonId"] == "se0" and "Season" not in p


async def test_item_details_uses_new_route_on_10_9_plus(jf, mcp_client):
    route = jf.get("/Items/m1").respond(
        json={"Id": "m1", "Name": "M", "MediaStreams": STREAMS_1080_SDR, "Genres": ["Drama"]}
    )
    data = await call(mcp_client, "get_item_details", item_id="m1")
    assert params_of(route)["userId"] == "u-alice"
    assert data["genres"] == ["Drama"]
    assert data["media"]["video"] == "1920x1080 h264"


async def test_item_details_uses_legacy_route_on_10_8(jf, mcp_client):
    jf.get("/System/Info").respond(json={"Version": "10.8.13"})
    legacy = jf.get("/Users/u-alice/Items/m1").respond(json={"Id": "m1", "Name": "M"})
    await call(mcp_client, "get_item_details", item_id="m1")
    assert legacy.called


async def test_find_media_by_quality_pages_and_filters(jf, mcp_client):
    def page(start: int, n: int, streams):
        return [{"Id": f"m{i}", "Name": f"M{i}", "Type": "Movie", "MediaStreams": streams} for i in range(start, start + n)]

    pages = {
        "0": {"Items": page(0, 200, STREAMS_1080_SDR), "TotalRecordCount": 250},
        "200": {"Items": page(200, 50, STREAMS_4K_HDR), "TotalRecordCount": 250},
    }
    route = jf.get("/Items").mock(
        side_effect=lambda request: httpx.Response(200, json=pages[request.url.params["StartIndex"]])
    )
    data = await call(mcp_client, "find_media_by_quality", min_height=2160, limit=10)
    assert route.call_count == 2
    assert params_of(route, 0)["Fields"] == "MediaStreams"
    assert data["match_count"] == 10
    assert data["complete"] is False  # stopped at the limit
    assert data["items"][0]["video"] == "3840x2160 hevc HDR10"

    data = await call(mcp_client, "find_media_by_quality", missing_subtitle_language="ENG", limit=500)
    assert data["match_count"] == 50
    assert data["complete"] is True
    assert data["inspected"] == 250


async def test_find_media_by_quality_respects_max_scan(jf, mcp_client):
    items = [{"Id": f"m{i}", "Name": "x", "MediaStreams": STREAMS_1080_SDR} for i in range(100)]
    route = jf.get("/Items").respond(json={"Items": items, "TotalRecordCount": 10_000})
    data = await call(mcp_client, "find_media_by_quality", min_height=2160, max_scan=100)
    assert route.call_count == 1
    assert params_of(route)["Limit"] == "100"
    assert data == {"total_items": 10_000, "inspected": 100, "complete": False, "match_count": 0, "items": []}


async def test_library_stats(jf, mcp_client):
    jf.get("/Items/Counts").respond(json={"MovieCount": 12, "SeriesCount": 0, "EpisodeCount": 40})
    jf.get("/Library/VirtualFolders").respond(
        json=[{"Name": "Movies", "ItemId": "lib1", "CollectionType": "movies"},
              {"Name": "Misc", "ItemId": "lib2", "CollectionType": "mixed"}]
    )
    jf.get("/Items").respond(json={"Items": [], "TotalRecordCount": 12})
    data = await call(mcp_client, "get_library_stats")
    assert data["totals"] == {"movies": 12, "episodes": 40}
    assert data["libraries"][0]["counts"] == {"Movie": 12}
    assert "counts" not in data["libraries"][1]


async def test_genres_and_people(jf, mcp_client):
    genres = jf.get("/Genres").respond(json={"Items": [{"Id": "g1", "Name": "Jazz"}], "TotalRecordCount": 1})
    jf.get("/Persons").respond(json={"Items": [{"Id": "p1", "Name": "Keanu Reeves", "Type": "Person"}]})
    data = await call(mcp_client, "list_genres", media_type="MusicAlbum", search="ja")
    assert data == {"total_count": 1, "genres": [{"id": "g1", "name": "Jazz"}]}
    assert params_of(genres)["SearchTerm"] == "ja"
    assert await call(mcp_client, "search_people", query="keanu") == [{"id": "p1", "name": "Keanu Reeves"}]


async def test_server_status_defaults_to_info(jf, mcp_client):
    data = await call(mcp_client, "server_status", include="")
    assert data["info"]["version"] == "10.10.3"


async def test_modify_playlist(jf, mcp_client):
    add = jf.post("/Playlists/pl1/Items").respond(204)
    remove = jf.delete("/Playlists/pl1/Items").respond(204)
    msg = await call(mcp_client, "modify_playlist", playlist_id="pl1", add_item_ids="a, b", remove_item_ids="e1")
    assert msg == "Added 2 item(s). Removed 1 item(s)."
    assert params_of(add) == {"Ids": "a,b", "UserId": "u-alice"}
    assert params_of(remove) == {"EntryIds": "e1"}


# --- Scheduled tasks ----------------------------------------------------------------------

HOUR = 36_000_000_000
GUIDE_TASK = {
    "Id": "guide1", "Name": "Refresh Guide", "State": "Idle",
    "Triggers": [{"Type": "IntervalTrigger", "IntervalTicks": 24 * HOUR}],
    "LastExecutionResult": {"EndTimeUtc": "2026-11-29T23:54:20Z", "Status": "Completed"},
}


@pytest.fixture
async def admin_client():
    async with Client(create_server(make_settings(JELLYFIN_MCP_MODE="admin"))) as client:
        yield client


async def test_list_scheduled_tasks_shows_triggers(jf, mcp_client):
    weekly = {"Type": "WeeklyTrigger", "DayOfWeek": "Sunday", "TimeOfDayTicks": 2 * HOUR + HOUR // 2,
              "MaxRuntimeTicks": HOUR}
    jf.get("/ScheduledTasks").respond(json=[
        GUIDE_TASK,
        {"Id": "t2", "Name": "Other", "State": "Idle", "Triggers": [weekly, {"Type": "StartupTrigger"}]},
        {"Id": "t3", "Name": "Manual", "State": "Idle", "Triggers": []},
    ])
    data = await call(mcp_client, "list_scheduled_tasks")
    assert data[0]["triggers"] == ["every 24h"]
    assert data[0]["last_result"] == "Completed"
    assert data[1]["triggers"] == ["weekly on Sunday at 02:30 (max runtime 1h)", "at startup"]
    assert data[2]["triggers"] == []


async def test_set_task_triggers_replaces_schedule(jf, admin_client):
    new = [{"Type": "IntervalTrigger", "IntervalTicks": 6 * HOUR},
           {"Type": "DailyTrigger", "TimeOfDayTicks": 3 * HOUR + HOUR // 4}]
    jf.get("/ScheduledTasks/guide1").mock(side_effect=[
        httpx.Response(200, json=GUIDE_TASK),
        httpx.Response(200, json={**GUIDE_TASK, "Triggers": new}),
    ])
    post = jf.post("/ScheduledTasks/guide1/Triggers").respond(204)
    data = await call(admin_client, "set_task_triggers", task_id="guide1", triggers=[
        {"type": "interval", "every_hours": 6},
        {"type": "daily", "time": "03:15"},
    ])
    assert json.loads(post.calls[0].request.content) == new
    assert data == {"id": "guide1", "name": "Refresh Guide", "before": ["every 24h"],
                    "after": ["every 6h", "daily at 03:15"]}


async def test_set_task_triggers_weekly_startup_and_empty(jf, admin_client):
    jf.get("/ScheduledTasks/guide1").respond(json=GUIDE_TASK)
    post = jf.post("/ScheduledTasks/guide1/Triggers").respond(204)
    await call(admin_client, "set_task_triggers", task_id="guide1", triggers=[
        {"type": "weekly", "day": "Friday", "time": "23:00", "max_runtime_hours": 1.5},
        {"type": "startup"},
        {"type": "interval", "every_hours": 0.5},
    ])
    assert json.loads(post.calls[0].request.content) == [
        {"Type": "WeeklyTrigger", "TimeOfDayTicks": 23 * HOUR, "DayOfWeek": "Friday",
         "MaxRuntimeTicks": 3 * HOUR // 2},
        {"Type": "StartupTrigger"},
        {"Type": "IntervalTrigger", "IntervalTicks": HOUR // 2},
    ]
    await call(admin_client, "set_task_triggers", task_id="guide1", triggers=[])
    assert json.loads(post.calls[1].request.content) == []


@pytest.mark.parametrize(
    ("trigger", "message"),
    [
        ({"type": "interval"}, "every_hours of at least 0.25"),
        ({"type": "interval", "every_hours": 0.1}, "every_hours of at least 0.25"),
        ({"type": "daily", "time": "25:00"}, 'time as "HH:MM"'),
        ({"type": "daily"}, 'time as "HH:MM"'),
        ({"type": "weekly", "time": "03:00"}, "needs day"),
        ({"type": "startup", "time": "03:00"}, "doesn't take time"),
        ({"type": "interval", "every_hours": 6, "day": "Monday"}, "doesn't take day"),
        ({"type": "startup", "max_runtime_hours": 0}, "more than 0"),
    ],
)
async def test_set_task_triggers_rejects_bad_triggers(jf, admin_client, trigger, message):
    post = jf.post("/ScheduledTasks/guide1/Triggers").respond(204)
    error = await call_error(admin_client, "set_task_triggers", task_id="guide1", triggers=[trigger])
    assert message in error
    assert not post.called


async def test_set_task_triggers_is_admin_only(mcp_client):
    assert "set_task_triggers" not in {t.name for t in await mcp_client.list_tools()}
