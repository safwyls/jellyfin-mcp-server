"""Queue removal and manual import for Radarr and Sonarr (admin, dry run by default)."""

import json

import pytest

from .conftest import call, call_error, params_of
from .test_arr import R, S, arr, mcp_arr_admin  # noqa: F401  (fixtures reused)

RADARR_QUEUE = {"totalRecords": 2, "records": [
    {"id": 5, "title": "Nope.2022.2160p", "downloadId": "DL5", "status": "completed", "size": 100, "sizeleft": 0,
     "trackedDownloadState": "importBlocked", "trackedDownloadStatus": "warning",
     "outputPath": "/downloads/Nope.2022.2160p", "movie": {"title": "Nope", "tmdbId": 762504},
     "statusMessages": [{"messages": ["Found matching movie via grab history, but release was matched to movie by ID."]}]},
    {"id": 6, "title": "Alien.1979", "downloadId": "DL6", "status": "downloading", "size": 100, "sizeleft": 50,
     "movie": {"title": "Alien"}},
]}
SONARR_QUEUE = {"totalRecords": 1, "records": [
    {"id": 9, "title": "Monster.S01.1080p", "downloadId": "DL9", "status": "completed",
     "trackedDownloadState": "importBlocked", "outputPath": "/downloads/Monster.S01",
     "series": {"title": "Monster"}, "episode": {"seasonNumber": 1, "episodeNumber": 1}},
]}
QUALITY = {"quality": {"name": "WEBDL-1080p"}}
RADARR_CANDIDATES = [
    {"path": "/downloads/Nope.2022.2160p/Nope.mkv", "relativePath": "Nope.mkv", "folderName": "Nope.2022.2160p",
     "size": 20_000_000_000, "quality": {"quality": {"name": "WEBDL-2160p"}}, "languages": [{"id": 1}],
     "downloadId": "DL5", "movie": {"id": 8, "title": "Nope", "year": 2022},
     "rejections": [{"reason": "Unable to verify release", "type": "temporary"}]},
    {"path": "/downloads/Nope.2022.2160p/sample.mkv", "relativePath": "sample.mkv", "size": 50_000_000,
     "quality": QUALITY, "movie": {"id": 8, "title": "Nope", "year": 2022}, "downloadId": "DL5",
     "rejections": [{"reason": "Sample", "type": "permanent"}]},
    {"path": "/downloads/Nope.2022.2160p/extra.mkv", "relativePath": "extra.mkv", "size": 1, "quality": QUALITY},
]


def body(route, i=-1):
    return json.loads(route.calls[i].request.content)


@pytest.fixture
def queues(arr):  # noqa: F811
    arr.get(f"{R}/queue").respond(json=RADARR_QUEUE)
    arr.get(f"{S}/queue").respond(json=SONARR_QUEUE)
    return arr


# -- queue summaries ---------------------------------------------------------


async def test_activity_shows_queue_ids_and_blocked_paths(queues, mcp_arr_admin):
    arr_calendar = queues.get(f"{R}/calendar").respond(json=[])
    data = await call(mcp_arr_admin, "radarr_activity")
    blocked, downloading = data["queue"]["items"]
    assert (blocked["id"], blocked["download_id"], blocked["state"]) == (5, "DL5", "importBlocked")
    assert blocked["output_path"] == "/downloads/Nope.2022.2160p"
    assert "output_path" not in downloading  # only shown for blocked/pending imports
    assert arr_calendar.called


# -- remove from queue -------------------------------------------------------


async def test_radarr_remove_dry_run_then_single(queues, mcp_arr_admin):
    delete = queues.delete(f"{R}/queue/5").respond(204)
    preview = await call(mcp_arr_admin, "radarr_remove_from_queue", queue_ids="5")
    assert preview["dry_run"] is True and preview["entries"][0]["movie"] == "Nope"
    assert preview["effects"] == ["Removes the entry from the queue.", "Leaves the download in the download client."]
    assert not delete.called

    done = await call(mcp_arr_admin, "radarr_remove_from_queue", queue_ids="5", remove_from_client=True,
                      blocklist=True, dry_run=False)
    assert done["removed"] == [5]
    assert params_of(delete) == {"removeFromClient": "true", "blocklist": "true", "skipRedownload": "false",
                                 "changeCategory": "false"}
    assert "Searches for a different release automatically." in done["effects"]


async def test_radarr_remove_bulk_and_errors(queues, mcp_arr_admin):
    bulk = queues.delete(f"{R}/queue/bulk").respond(204)
    await call(mcp_arr_admin, "radarr_remove_from_queue", queue_ids="5, 6", dry_run=False)
    assert body(bulk) == {"ids": [5, 6]} and params_of(bulk)["removeFromClient"] == "false"
    assert "[99] aren't in Radarr's queue" in await call_error(mcp_arr_admin, "radarr_remove_from_queue", queue_ids="5,99")
    assert "comma-separated numbers" in await call_error(mcp_arr_admin, "radarr_remove_from_queue", queue_ids="five")


async def test_sonarr_remove_describes_episode(queues, mcp_arr_admin):
    data = await call(mcp_arr_admin, "sonarr_remove_from_queue", queue_ids="9", skip_redownload=True, blocklist=True)
    entry = data["entries"][0]
    assert (entry["series"], entry["episode"], entry["download_id"]) == ("Monster", "S01E01", "DL9")
    assert "Does not search for a replacement." in data["effects"]


# -- Radarr manual import ----------------------------------------------------


async def test_radarr_manual_import_preview_and_apply(queues, mcp_arr_admin):
    preview_route = queues.get(f"{R}/manualimport").respond(json=RADARR_CANDIDATES)
    preview = await call(mcp_arr_admin, "radarr_manual_import", queue_id=5)
    assert params_of(preview_route) == {"filterExistingFiles": "true", "downloadId": "DL5"}
    assert [c["file"] for c in preview["import"]] == ["Nope.mkv"]
    assert preview["import"][0]["into"] == "Nope (2022)"
    assert preview["import"][0]["rejections"] == ["Unable to verify release (temporary)"]
    reasons = {c["file"]: c["skipped"] for c in preview["skipped"]}
    assert reasons["sample.mkv"].startswith("permanent rejection")
    assert reasons["extra.mkv"].startswith("no movie matched")
    assert preview["dry_run"] is True and not queues.commands.called

    await call(mcp_arr_admin, "radarr_manual_import", queue_id=5, dry_run=False)
    sent = body(queues.commands)
    assert (sent["name"], sent["importMode"]) == ("ManualImport", "auto")
    assert sent["files"] == [{"path": "/downloads/Nope.2022.2160p/Nope.mkv", "folderName": "Nope.2022.2160p",
                              "movieId": 8, "quality": {"quality": {"name": "WEBDL-2160p"}},
                              "languages": [{"id": 1}], "releaseGroup": None, "indexerFlags": 0,
                              "downloadId": "DL5"}]


async def test_radarr_manual_import_force_override_and_filter(queues, mcp_arr_admin):
    route = queues.get(f"{R}/manualimport").respond(json=RADARR_CANDIDATES)
    data = await call(mcp_arr_admin, "radarr_manual_import", download_id="DL5", movie_id=7, force=True,
                      files="mkv", import_mode="copy", dry_run=False)
    assert params_of(route)["movieId"] == "7"
    # With an explicit movie, even the unmatched file is imported into it; force includes the sample.
    assert {c["file"] for c in data["import"]} == {"Nope.mkv", "sample.mkv", "extra.mkv"}
    assert {f["movieId"] for f in body(queues.commands)["files"]} == {7}
    assert body(queues.commands)["importMode"] == "copy"

    only = await call(mcp_arr_admin, "radarr_manual_import", download_id="DL5", files="sample", force=True)
    assert [c["file"] for c in only["import"]] == ["sample.mkv"]


async def test_radarr_manual_import_edge_cases(queues, mcp_arr_admin):
    assert "exactly one of queue_id" in await call_error(mcp_arr_admin, "radarr_manual_import", queue_id=5, folder="/x")
    queues.get(f"{R}/manualimport").respond(json=[])
    data = await call(mcp_arr_admin, "radarr_manual_import", folder="/downloads/done")
    assert "no files to import" in data["note"]
    assert "[42] aren't in Radarr's queue" in await call_error(mcp_arr_admin, "radarr_manual_import", queue_id=42)


# -- Sonarr manual import ----------------------------------------------------

SONARR_CANDIDATES = [
    {"path": "/downloads/Monster.S01/Monster.S01E01.mkv", "relativePath": "Monster.S01E01.mkv", "folderName": "Monster.S01",
     "size": 1_500_000_000, "quality": QUALITY, "languages": [{"id": 1}], "downloadId": "DL9", "releaseType": "seasonPack",
     "series": {"id": 3, "title": "Show"}, "episodes": [{"id": 31, "seasonNumber": 1, "episodeNumber": 1}]},
    {"path": "/downloads/Monster.S01/Monster.S01E02.mkv", "relativePath": "Monster.S01E02.mkv", "size": 1, "quality": QUALITY,
     "series": {"id": 3, "title": "Show"}, "episodes": []},
]


async def test_sonarr_manual_import_season_pack(queues, mcp_arr_admin):
    route = queues.get(f"{S}/manualimport").respond(json=SONARR_CANDIDATES)
    data = await call(mcp_arr_admin, "sonarr_manual_import", queue_id=9, jellyfin_item_id="jf-show",
                      season_number=1, dry_run=False)
    p = params_of(route)
    assert (p["downloadId"], p["seriesId"], p["seasonNumber"]) == ("DL9", "3", "1")
    assert data["import"][0]["episodes"] == ["S01E01"]
    assert data["skipped"][0]["skipped"].startswith("not matched to a series and episodes")
    sent = body(queues.s_commands)
    assert sent["name"] == "ManualImport"
    imported = sent["files"][0]
    assert (imported["episodeIds"], imported["seriesId"], imported["releaseType"]) == ([31], 3, "seasonPack")
    assert len(sent["files"]) == 1


async def test_sonarr_manual_import_needs_series_for_season(queues, mcp_arr_admin):
    assert "season_number needs series_id" in await call_error(
        mcp_arr_admin, "sonarr_manual_import", queue_id=9, season_number=1)
