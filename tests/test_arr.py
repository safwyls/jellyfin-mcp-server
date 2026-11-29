"""Radarr and Sonarr tools, plus the file tools deferring to them. Jellyfin and both apps are mocked."""

import datetime as dt
import json
import os

import httpx
import pytest
from fastmcp import Client

from jellyfin_mcp.config import ConfigError, load_settings
from jellyfin_mcp.server import create_server

from .conftest import call, call_error, make_settings, params_of
from .test_files import ITEMS, jf_files, library  # noqa: F401  (fixtures reused)

R = "http://radarr.test:7878/api/v3"
S = "http://sonarr.test:8989/api/v3"
ARR_ENV = {
    "RADARR_URL": "http://radarr.test:7878", "RADARR_API_KEY": "rk",
    "SONARR_URL": "http://sonarr.test:8989", "SONARR_API_KEY": "sk",
}
PROFILES = [{"id": 1, "name": "HD-1080p"}, {"id": 4, "name": "Ultra-HD"}]
FOLDERS = [{"id": 1, "path": "/movies", "freeSpace": 2_000_000_000_000, "accessible": True}]
ALIEN = {
    "id": 7, "title": "Alien", "year": 1979, "tmdbId": 348, "imdbId": "tt0078748", "monitored": True,
    "hasFile": True, "qualityProfileId": 1, "path": "/movies/Alien (1979)", "isAvailable": True,
    "movieFile": {"id": 70, "relativePath": "Alien.1979.1080p.mkv", "size": 9_000_000_000,
                  "quality": {"quality": {"name": "Bluray-1080p"}}, "qualityCutoffNotMet": True,
                  "mediaInfo": {"resolution": "1920x1080", "videoCodec": "x264", "audioChannels": 5.1}},
}
MISSING = {"id": 8, "title": "Nope", "year": 2022, "tmdbId": 762504, "monitored": True, "hasFile": False,
           "qualityProfileId": 4, "isAvailable": True}
SHOW = {"id": 3, "title": "Show", "year": 2020, "tvdbId": 999, "monitored": True, "status": "continuing",
        "qualityProfileId": 1, "path": "/tv/Show",
        "statistics": {"episodeFileCount": 1, "episodeCount": 3, "sizeOnDisk": 3_000_000_000},
        "seasons": [{"seasonNumber": 1, "monitored": True, "statistics": {"episodeFileCount": 1, "episodeCount": 3}},
                    {"seasonNumber": 2, "monitored": False, "statistics": {}}]}
PAST, FUTURE = "2020-01-01T00:00:00Z", (dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
EPISODES = [
    {"id": 31, "seasonNumber": 1, "episodeNumber": 1, "title": "One", "hasFile": True, "monitored": True, "airDateUtc": PAST},
    {"id": 32, "seasonNumber": 1, "episodeNumber": 2, "title": "Two", "hasFile": False, "monitored": True, "airDateUtc": PAST},
    {"id": 33, "seasonNumber": 1, "episodeNumber": 3, "title": "Three", "hasFile": False, "monitored": True, "airDateUtc": FUTURE},
]


def body(route, i=-1):
    return json.loads(route.calls[i].request.content)


@pytest.fixture
def arr(jf):
    """Default Radarr/Sonarr responses on the shared respx router."""
    for base in (R, S):
        jf.get(f"{base}/qualityprofile").respond(json=PROFILES)
        jf.get(f"{base}/rootfolder").respond(json=FOLDERS)
        jf.get(f"{base}/tag").respond(json=[])
    jf.get(f"{R}/movie").mock(side_effect=lambda r: httpx.Response(200, json=(
        [m for m in (ALIEN, MISSING) if str(m["tmdbId"]) == r.url.params["tmdbId"]]
        if "tmdbId" in r.url.params else [ALIEN, MISSING])))
    jf.get(f"{R}/movie/7").respond(json=ALIEN)
    jf.get(f"{S}/series").mock(side_effect=lambda r: httpx.Response(200, json=(
        [SHOW] if r.url.params.get("tvdbId") in (None, "999") else [])))
    jf.get(f"{S}/series/3").respond(json=SHOW)
    jf.get(f"{S}/episode").respond(json=EPISODES)
    jf.get("/Items/jf-show").respond(json={"Id": "jf-show", "Type": "Series", "Name": "Show", "ProviderIds": {"Tvdb": "999"}})
    jf.get("/Items/jf-ep").respond(json={"Id": "jf-ep", "Type": "Episode", "Name": "Two", "SeriesId": "jf-show",
                                         "ParentIndexNumber": 1, "IndexNumber": 2})
    jf.get("/Items/jf-alien").respond(json={"Id": "jf-alien", "Type": "Movie", "Name": "Alien",
                                            "ProviderIds": {"Tmdb": "348"}})
    jf.commands = jf.post(f"{R}/command").respond(json={"id": 501, "status": "queued"})
    jf.s_commands = jf.post(f"{S}/command").respond(json={"id": 601, "status": "queued"})
    return jf


async def client_for(mode="standard", **extra):
    return Client(create_server(make_settings(JELLYFIN_MCP_MODE=mode, **ARR_ENV, **extra)))


@pytest.fixture
async def mcp_arr():
    async with await client_for() as c:
        yield c


@pytest.fixture
async def mcp_arr_admin():
    async with await client_for("admin") as c:
        yield c


# -- config and registration ------------------------------------------------


def test_arr_config():
    base = {"JELLYFIN_URL": "http://jf", "JELLYFIN_API_KEY": "k", "JELLYFIN_USERNAME": "a"}
    assert load_settings(base).radarr is None
    s = load_settings({**base, **ARR_ENV, "ARR_VERIFY_SSL": "false"})
    assert (s.radarr.name, s.radarr.url, s.sonarr.api_key, s.sonarr.verify_ssl) == ("Radarr", "http://radarr.test:7878", "sk", False)
    with pytest.raises(ConfigError, match="set RADARR_API_KEY too"):
        load_settings({**base, "RADARR_URL": "http://r"})
    with pytest.raises(ConfigError, match="SONARR_URL must start"):
        load_settings({**base, "SONARR_URL": "sonarr:8989", "SONARR_API_KEY": "x"})


@pytest.mark.parametrize(("mode", "extra_tools"), [("read-only", 11), ("standard", 17), ("admin", 21)])
async def test_arr_tools_registered_per_mode(mode, extra_tools):
    async with Client(create_server(make_settings(JELLYFIN_MCP_MODE=mode))) as plain:
        base = {t.name for t in await plain.list_tools()}
    async with await client_for(mode) as c:
        names = {t.name for t in await c.list_tools()}
    added = names - base
    assert len(added) == extra_tools
    assert all(n.startswith(("radarr_", "sonarr_")) for n in added)
    assert ("radarr_delete_movie" in names) == (mode == "admin")
    assert ("radarr_add_movie" in names) == (mode != "read-only")


# -- Radarr ------------------------------------------------------------------


async def test_radarr_errors_are_readable(arr, mcp_arr):
    arr.get(f"{R}/movie/lookup").respond(401)
    assert "Radarr rejected the API key (401). Check RADARR_API_KEY." in await call_error(
        mcp_arr, "radarr_lookup_movie", query="x")
    arr.post(f"{R}/movie").respond(400, json=[{"propertyName": "RootFolderPath", "errorMessage": "Invalid Path"}])
    arr.get(f"{R}/movie/lookup/tmdb").respond(json={"tmdbId": 1, "title": "New", "year": 2024})
    assert "RootFolderPath: Invalid Path" in await call_error(
        mcp_arr, "radarr_add_movie", tmdb_id=1, quality_profile="HD-1080p")


async def test_radarr_lookup(arr, mcp_arr):
    arr.get(f"{R}/movie/lookup").respond(json=[{"title": "Alien", "year": 1979, "tmdbId": 348, "id": 7},
                                               {"title": "Aliens", "year": 1986, "tmdbId": 679}])
    data = await call(mcp_arr, "radarr_lookup_movie", query="alien")
    assert [(m["title"], m["in_radarr"]) for m in data] == [("Alien", True), ("Aliens", False)]


async def test_radarr_list_filters(arr, mcp_arr):
    missing = await call(mcp_arr, "radarr_list_movies", filter="missing")
    assert [m["title"] for m in missing["movies"]] == ["Nope"]
    assert missing["movies"][0]["quality_profile"] == "Ultra-HD"
    upgrades = await call(mcp_arr, "radarr_list_movies", filter="below_cutoff")
    assert [(m["title"], m["below_cutoff"], m["file_quality"]) for m in upgrades["movies"]] == [
        ("Alien", True, "Bluray-1080p")]
    assert (await call(mcp_arr, "radarr_list_movies", quality_profile="ultra-hd"))["total_count"] == 1


async def test_radarr_get_movie_from_jellyfin_id(arr, mcp_arr):
    data = await call(mcp_arr, "radarr_get_movie", jellyfin_item_id="jf-alien")
    assert data["id"] == 7 and data["quality_profile"] == "HD-1080p"
    assert data["file"]["quality"] == "Bluray-1080p" and data["file"]["resolution"] == "1920x1080"


async def test_radarr_resolution_errors(arr, mcp_arr):
    assert "exactly one" in await call_error(mcp_arr, "radarr_get_movie")
    assert "is a Series in Jellyfin" in await call_error(mcp_arr, "radarr_get_movie", jellyfin_item_id="jf-show")
    assert "isn't in Radarr" in await call_error(mcp_arr, "radarr_get_movie", tmdb_id=1)


async def test_radarr_add_movie(arr, mcp_arr):
    arr.get(f"{R}/movie/lookup/tmdb").respond(json={"tmdbId": 679, "title": "Aliens", "year": 1986, "id": 0})
    add = arr.post(f"{R}/movie").respond(json={"id": 9, "title": "Aliens", "year": 1986, "tmdbId": 679,
                                               "path": "/movies/Aliens (1986)", "monitored": True})
    data = await call(mcp_arr, "radarr_add_movie", tmdb_id=679, quality_profile="Ultra-HD")
    sent = body(add)
    assert (sent["qualityProfileId"], sent["rootFolderPath"], sent["minimumAvailability"]) == (4, "/movies", "released")
    assert sent["addOptions"] == {"searchForMovie": True, "monitor": "movieOnly"} and "id" not in sent
    assert data["path"] == "/movies/Aliens (1986)"
    assert "already in Radarr" in await call_error(mcp_arr, "radarr_add_movie", tmdb_id=348)


async def test_radarr_add_needs_profile_choice(arr, mcp_arr):
    arr.get(f"{R}/movie/lookup/tmdb").respond(json={"tmdbId": 679, "title": "Aliens"})
    message = await call_error(mcp_arr, "radarr_add_movie", tmdb_id=679)
    assert "Choose a quality profile: Radarr has 2 (HD-1080p, Ultra-HD)" in message
    assert "No Radarr quality profile '4K'" in await call_error(mcp_arr, "radarr_add_movie", tmdb_id=679, quality_profile="4K")


async def test_radarr_update_and_search(arr, mcp_arr):
    put = arr.put(f"{R}/movie/7").respond(json=ALIEN)
    data = await call(mcp_arr, "radarr_update_movie", jellyfin_item_id="jf-alien", quality_profile="Ultra-HD", search_now=True)
    assert body(put)["qualityProfileId"] == 4
    assert data["changed"] == {"quality_profile": "Ultra-HD"}
    assert body(arr.commands) == {"name": "MoviesSearch", "movieIds": [7]}
    assert "Nothing to change" in await call_error(mcp_arr, "radarr_update_movie", movie_id=7)
    await call(mcp_arr, "radarr_search_movie", movie_ids="7, 8")
    assert body(arr.commands) == {"name": "MoviesSearch", "movieIds": [7, 8]}


async def test_radarr_rename_and_delete(arr, mcp_arr_admin):
    arr.get(f"{R}/rename").respond(json=[{"movieFileId": 70, "existingPath": "Alien.1979.1080p.mkv",
                                          "newPath": "Alien (1979) Bluray-1080p.mkv"}])
    preview = await call(mcp_arr_admin, "radarr_rename_movie", movie_id=7)
    assert preview["dry_run"] is True and preview["renames"][0]["to"] == "Alien (1979) Bluray-1080p.mkv"
    assert not arr.commands.called
    await call(mcp_arr_admin, "radarr_rename_movie", movie_id=7, dry_run=False)
    assert body(arr.commands) == {"name": "RenameFiles", "movieId": 7, "files": [70]}

    delete = arr.delete(f"{R}/movie/7").respond(204)
    preview = await call(mcp_arr_admin, "radarr_delete_movie", movie_id=7, delete_files=True)
    assert preview["dry_run"] and preview["files_deleted"] == ["Alien.1979.1080p.mkv"] and not delete.called
    await call(mcp_arr_admin, "radarr_delete_movie", movie_id=7, dry_run=False)
    assert params_of(delete) == {"deleteFiles": "false", "addImportExclusion": "false"}


async def test_radarr_activity(arr, mcp_arr):
    arr.get(f"{R}/queue").respond(json={"totalRecords": 1, "records": [{
        "title": "Nope.2022.2160p", "status": "downloading", "size": 100, "sizeleft": 25, "timeleft": "00:10:00",
        "trackedDownloadStatus": "warning", "movie": {"title": "Nope"},
        "statusMessages": [{"messages": ["Stalled"]}]}]})
    arr.get(f"{R}/calendar").respond(json=[{"title": "New One", "year": 2026, "monitored": True,
                                            "digitalRelease": "2026-12-01T00:00:00Z"}])
    data = await call(mcp_arr, "radarr_activity")
    item = data["queue"]["items"][0]
    assert (item["progress_percent"], item["movie"], item["problems"]) == (75.0, "Nope", ["Stalled"])
    assert data["calendar"] == [{"title": "New One", "year": 2026, "monitored": True, "digital": "2026-12-01"}]


# -- Sonarr ------------------------------------------------------------------


async def test_sonarr_search_from_jellyfin_episode_season_series(arr, mcp_arr):
    data = await call(mcp_arr, "sonarr_search", jellyfin_item_id="jf-ep")
    assert body(arr.s_commands) == {"name": "EpisodeSearch", "episodeIds": [32]}
    assert (data["series"], data["season"], data["episodes"]) == ("Show", 1, [2])
    await call(mcp_arr, "sonarr_search", series_id=3, season_number=1)
    assert body(arr.s_commands) == {"name": "SeasonSearch", "seriesId": 3, "seasonNumber": 1}
    await call(mcp_arr, "sonarr_search", jellyfin_item_id="jf-show")
    assert body(arr.s_commands) == {"name": "SeriesSearch", "seriesId": 3}
    assert "needs season_number" in await call_error(mcp_arr, "sonarr_search", series_id=3, episode_numbers="2")


async def test_sonarr_missing_for_series_skips_unaired(arr, mcp_arr):
    data = await call(mcp_arr, "sonarr_missing_episodes", jellyfin_item_id="jf-show")
    assert [e["episode"] for e in data["episodes"]] == [2]  # ep 3 hasn't aired yet


async def test_sonarr_missing_across_library(arr, mcp_arr):
    route = arr.get(f"{S}/wanted/missing").respond(json={"totalRecords": 1, "records": [
        {**EPISODES[1], "series": {"title": "Show"}}]})
    data = await call(mcp_arr, "sonarr_missing_episodes", limit=10)
    assert data["episodes"][0]["series"] == "Show"
    assert params_of(route)["pageSize"] == "10"


async def test_sonarr_add_series(arr, mcp_arr):
    arr.get(f"{S}/series/lookup").respond(json=[{"title": "New Show", "tvdbId": 1234, "seasons": [{"seasonNumber": 1}]}])
    add = arr.post(f"{S}/series").respond(json={"id": 10, "title": "New Show", "tvdbId": 1234, "path": "/tv/New Show"})
    await call(mcp_arr, "sonarr_add_series", tvdb_id=1234, quality_profile="HD-1080p", monitor="future", series_type="anime")
    sent = body(add)
    assert (sent["qualityProfileId"], sent["seriesType"], sent["monitored"]) == (1, "anime", True)
    assert sent["addOptions"] == {"monitor": "future", "searchForMissingEpisodes": True, "searchForCutoffUnmetEpisodes": False}
    assert "already in Sonarr" in await call_error(mcp_arr, "sonarr_add_series", tvdb_id=999)


async def test_sonarr_update_season_monitoring(arr, mcp_arr):
    put = arr.put(f"{S}/series/3").respond(json=SHOW)
    data = await call(mcp_arr, "sonarr_update_series", series_id=3, monitor_seasons="2", unmonitor_seasons="1")
    assert [(s["seasonNumber"], s["monitored"]) for s in body(put)["seasons"]] == [(1, False), (2, True)]
    assert data["changed"] == {"monitor_seasons": [2], "unmonitor_seasons": [1]}
    assert "no season(s) [7]" in await call_error(mcp_arr, "sonarr_update_series", series_id=3, monitor_seasons="7")
    assert "in both" in await call_error(mcp_arr, "sonarr_update_series", series_id=3, monitor_seasons="1", unmonitor_seasons="1")


async def test_sonarr_resolves_by_tmdb_when_no_tvdb(arr, mcp_arr):
    arr.get("/Items/jf-other").respond(json={"Id": "jf-other", "Type": "Series", "Name": "Show",
                                             "ProviderIds": {"Tmdb": "55"}})
    SHOW_TMDB = {**SHOW, "tmdbId": 55}
    arr.get(f"{S}/series").respond(json=[SHOW_TMDB])
    data = await call(mcp_arr, "sonarr_get_series", jellyfin_item_id="jf-other")
    assert data["id"] == 3 and data["seasons"][1] == {"season": 2, "monitored": False, "episodes": "0/0"}


async def test_sonarr_rename_season(arr, mcp_arr_admin):
    route = arr.get(f"{S}/rename").respond(json=[{"episodeFileId": 81, "existingPath": "a.mkv", "newPath": "b.mkv"}])
    await call(mcp_arr_admin, "sonarr_rename_series", jellyfin_item_id="jf-ep", dry_run=False)
    assert params_of(route) == {"seriesId": "3", "seasonNumber": "1"}
    assert body(arr.s_commands) == {"name": "RenameFiles", "seriesId": 3, "files": [81]}


# -- file tools defer to Radarr / Sonarr --------------------------------------


@pytest.fixture
async def files_admin(library):  # noqa: F811
    path_map = ";".join(f"/media/{d}={library / d}" for d in ("movies", "shows", "outside"))
    async with Client(create_server(make_settings(JELLYFIN_MCP_MODE="admin", JELLYFIN_MCP_PATH_MAP=path_map,
                                                  **ARR_ENV))) as c:
        yield c


def radarr_has(jf, relative_path):
    jf.get(f"{R}/movie").respond(json=[{**ALIEN, "movieFile": {**ALIEN["movieFile"], "relativePath": relative_path}}])


async def test_rename_refused_for_radarr_managed_file(jf_files, files_admin, library):  # noqa: F811
    radarr_has(jf_files, "Alien.1979.1080p.mkv")
    message = await call_error(files_admin, "rename_item_files", item_id="alien", dry_run=False)
    assert "Radarr (movie 7, 'Alien') manages this file. Rename it with radarr_rename_movie" in message
    assert (library / "movies" / "Alien.1979.1080p.mkv").exists()


async def test_rename_allowed_when_radarr_tracks_a_different_file(jf_files, files_admin):  # noqa: F811
    radarr_has(jf_files, "Alien (1979)/Alien (1979).mkv")
    data = await call(files_admin, "rename_item_files", item_id="alien")
    assert data["dry_run"] is True


async def test_file_tools_fail_closed_when_radarr_is_down(jf_files, files_admin):  # noqa: F811
    jf_files.get(f"{R}/movie").mock(side_effect=httpx.ConnectError("refused"))
    message = await call_error(files_admin, "rename_item_files", item_id="alien")
    assert "Couldn't check whether Radarr/Sonarr manages this file" in message


async def test_trash_refuses_the_radarr_copy_but_allows_the_other(jf_files, files_admin):  # noqa: F811
    radarr_has(jf_files, "Alien.1979.1080p.mkv")  # Radarr tracks the flat copy ("alien")
    message = await call_error(files_admin, "trash_duplicate", item_id="alien", duplicate_of="dup")
    assert "tracks this copy as its file" in message and "swap item_id and duplicate_of" in message
    data = await call(files_admin, "trash_duplicate", item_id="dup", duplicate_of="alien")
    assert data["dry_run"] is True


async def test_rename_refused_for_sonarr_managed_episode(jf_files, files_admin):  # noqa: F811
    jf_files.get("/Items/s1").respond(json={"Id": "s1", "Type": "Series", "Name": "Show", "ProviderIds": {"Tvdb": "999"}})
    jf_files.get(f"{S}/series").respond(json=[SHOW])
    jf_files.get(f"{S}/episodefile").respond(json=[{"id": 81, "relativePath": "Season 01/show.s01e02.mkv"}])
    message = await call_error(files_admin, "rename_item_files", item_id="ep")
    assert "Sonarr (series 3, 'Show') manages this file. Rename it with sonarr_rename_series" in message
    assert os.path.basename(ITEMS["ep"]["Path"]) == "show.s01e02.mkv"
