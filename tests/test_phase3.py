"""Phase 3 tools: metadata refresh, identify, edit/lock, audit, subtitles."""

import json

import httpx
import pytest

from .conftest import call, call_error, params_of

MOVIE = {
    "Id": "m1",
    "Name": "The Matrx",
    "Type": "Movie",
    "ProductionYear": 1999,
    "ProviderIds": {"Imdb": "", "Tmdb": None},
    "Overview": "A hacker learns the truth.",
    "Genres": ["Action"],
    "Tags": ["cyberpunk"],
    "People": [{"Name": "Keanu Reeves", "Type": "Actor"}],
    "LockedFields": ["Overview"],
    "LockData": False,
}


def body_of(route, index: int = -1) -> dict:
    return json.loads(route.calls[index].request.content)


# -- refresh -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        ({}, {"metadataRefreshMode": "FullRefresh", "replaceAllMetadata": "false", "replaceAllImages": "false"}),
        ({"mode": "scan"}, {"metadataRefreshMode": "Default", "imageRefreshMode": "Default"}),
        ({"mode": "replace_all", "replace_images": True}, {"replaceAllMetadata": "true", "replaceAllImages": "true"}),
    ],
)
async def test_refresh_modes(jf, mcp_client, args, expected):
    route = jf.post("/Items/m1/Refresh").respond(204)
    await call(mcp_client, "refresh_item_metadata", item_id="m1", **args)
    assert expected.items() <= params_of(route).items()


# -- identify ----------------------------------------------------------------


async def test_search_metadata_matches(jf, mcp_client):
    jf.get("/Items/m1").respond(json=MOVIE)
    search = jf.post("/Items/RemoteSearch/Movie").respond(
        json=[{"Name": "The Matrix", "ProductionYear": 1999, "SearchProviderName": "TheMovieDb",
               "ProviderIds": {"Tmdb": "603", "Imdb": "tt0133093"}, "Overview": "x" * 300}]
    )
    data = await call(mcp_client, "search_metadata_matches", item_id="m1", name="The Matrix")
    assert body_of(search) == {
        "SearchInfo": {"Name": "The Matrix", "Year": 1999},
        "ItemId": "m1",
        "IncludeDisabledProviders": False,
    }
    assert data["item"] == {"id": "m1", "name": "The Matrx", "type": "Movie", "current_provider_ids": {}}
    match = data["matches"][0]
    assert match["provider_ids"] == {"Tmdb": "603", "Imdb": "tt0133093"}
    assert match["provider"] == "TheMovieDb"
    assert len(match["overview"]) == 203


async def test_search_metadata_matches_album_artists(jf, mcp_client):
    jf.get("/Items/a1").respond(json={"Id": "a1", "Name": "OK Computer", "Type": "MusicAlbum"})
    jf.post("/Items/RemoteSearch/MusicAlbum").respond(
        json=[{"Name": "OK Computer", "AlbumArtist": {"Name": "Radiohead"}, "ProviderIds": {"MusicBrainzAlbum": "x"}}]
    )
    data = await call(mcp_client, "search_metadata_matches", item_id="a1")
    assert data["matches"][0]["artists"] == ["Radiohead"]


async def test_search_metadata_matches_rejects_episodes(jf, mcp_client):
    jf.get("/Items/e1").respond(json={"Id": "e1", "Name": "Pilot", "Type": "Episode"})
    assert "Episode items can't be identified directly" in await call_error(
        mcp_client, "search_metadata_matches", item_id="e1"
    )


async def test_apply_metadata_match(jf, mcp_client):
    jf.get("/Items/m1").respond(json={**MOVIE, "Name": "The Matrix", "ProviderIds": {"Tmdb": "603"}})
    apply = jf.post("/Items/RemoteSearch/Apply/m1").respond(204)
    msg = await call(mcp_client, "apply_metadata_match", item_id="m1", provider_ids={"Tmdb": "603", "Imdb": ""},
                     name="The Matrix", year=1999)
    assert body_of(apply) == {"ProviderIds": {"Tmdb": "603"}, "Name": "The Matrix", "ProductionYear": 1999}
    assert params_of(apply) == {"replaceAllImages": "true"}
    assert "now 'The Matrix' (1999)" in msg
    assert "empty" in await call_error(mcp_client, "apply_metadata_match", item_id="m1", provider_ids={"Tmdb": ""})


# -- edit --------------------------------------------------------------------


async def test_update_item_metadata_round_trip_and_locks(jf, mcp_client):
    after = {**MOVIE, "Name": "The Matrix", "Genres": ["Action", "Sci-Fi"],
             "LockedFields": ["Overview", "Name", "Genres"]}
    get = jf.get("/Items/m1").mock(side_effect=[httpx.Response(200, json=MOVIE), httpx.Response(200, json=after)])
    post = jf.post("/Items/m1").respond(204)

    data = await call(mcp_client, "update_item_metadata", item_id="m1", name="The Matrix", genres="Action, Sci-Fi")

    sent = body_of(post)
    assert sent["Name"] == "The Matrix"
    assert sent["Genres"] == ["Action", "Sci-Fi"]
    # Untouched fields are sent back unchanged, so nothing is wiped.
    assert sent["Tags"] == ["cyberpunk"]
    assert sent["Overview"] == MOVIE["Overview"]
    assert sent["People"] == MOVIE["People"]
    assert sent["LockedFields"] == ["Overview", "Name", "Genres"]
    assert "Settings" in params_of(get, 0)["Fields"]
    assert data["updated"] == {"Name": "The Matrix", "Genres": ["Action", "Sci-Fi"]}
    assert "unexpected_changes" not in data


async def test_update_item_metadata_reports_unexpected_changes(jf, mcp_client):
    lost_tags = {**MOVIE, "Overview": "New plot", "Tags": []}
    jf.get("/Items/m1").mock(side_effect=[httpx.Response(200, json=MOVIE), httpx.Response(200, json=lost_tags)])
    jf.post("/Items/m1").respond(204)
    data = await call(mcp_client, "update_item_metadata", item_id="m1", overview="New plot", lock_edited_fields=False)
    assert data["unexpected_changes"] == {"Tags": {"before": ["cyberpunk"], "after": []}}
    assert "warning" in data


async def test_update_item_metadata_lock_item_only(jf, mcp_client):
    jf.get("/Items/m1").respond(json=MOVIE)
    post = jf.post("/Items/m1").respond(204)
    await call(mcp_client, "update_item_metadata", item_id="m1", lock_item=True)
    assert body_of(post)["LockData"] is True
    assert body_of(post)["LockedFields"] == ["Overview"]


@pytest.mark.parametrize(
    ("args", "expected"),
    [({}, "Nothing to change"), ({"name": "  "}, "name can't be empty"), ({"community_rating": 11}, "between 0 and 10")],
)
async def test_update_item_metadata_validation(jf, mcp_client, args, expected):
    jf.get("/Items/m1").respond(json=MOVIE)
    post = jf.post("/Items/m1").respond(204)
    assert expected in await call_error(mcp_client, "update_item_metadata", item_id="m1", **args)
    assert not post.called


# -- audit -------------------------------------------------------------------


async def test_find_metadata_problems(jf, mcp_client):
    items = [
        {"Id": "a", "Name": "Alien", "ProductionYear": 1979, "ProviderIds": {"Imdb": "tt1"}, "Overview": "x",
         "Genres": ["Horror"], "ImageTags": {"Primary": "t"}, "Path": "/m/Alien.mkv"},
        {"Id": "b", "Name": "Alien", "ProductionYear": 1979, "ProviderIds": {"Imdb": "tt1"}, "Overview": "x",
         "Genres": ["Horror"], "ImageTags": {"Primary": "t"}, "Path": "/m/Alien (copy).mkv"},
        {"Id": "c", "Name": "Home Video", "ProviderIds": {}, "Overview": "", "Genres": [], "ImageTags": {}},
        {"Id": "d", "Name": "home video ", "ProviderIds": {}, "Overview": "y", "Genres": ["Family"],
         "ImageTags": {"Primary": "t"}},
    ]
    route = jf.get("/Items").respond(json={"Items": items, "TotalRecordCount": 4})
    data = await call(mcp_client, "find_metadata_problems")
    assert params_of(route)["Fields"] == "ProviderIds,Overview,Genres,Path"
    assert data["counts"] == {"unidentified": 2, "no_overview": 1, "no_poster": 1, "no_genres": 1}
    assert [(i["id"], i["problems"]) for i in data["items"]] == [
        ("c", ["unidentified", "no_overview", "no_poster", "no_genres"]),
        ("d", ["unidentified"]),
    ]
    assert data["duplicate_group_count"] == 2
    keys = {g["key"]: [i["id"] for i in g["items"]] for g in data["duplicates"]}
    assert keys == {"Imdb:tt1": ["a", "b"], "name:home video|": ["c", "d"]}
    assert data["complete"] is True


async def test_find_metadata_problems_missing_episodes_only(jf, mcp_client):
    route = jf.get("/Items").respond(
        json={"Items": [{"Id": "e9", "Name": "Ep 9", "Type": "Episode", "LocationType": "Virtual"}], "TotalRecordCount": 1}
    )
    data = await call(mcp_client, "find_metadata_problems", checks="missing_episodes", library_id="tv")
    p = params_of(route)
    assert (p["IsMissing"], p["IncludeItemTypes"], p["ParentId"]) == ("true", "Episode", "tv")
    assert route.call_count == 1  # no item scan when only missing_episodes is asked for
    assert data == {"missing_episodes": {"total_count": 1, "items": [
        {"id": "e9", "name": "Ep 9", "type": "Episode", "missing": True}]}}


async def test_find_metadata_problems_unknown_check(jf, mcp_client):
    assert "Unknown check(s): typos" in await call_error(mcp_client, "find_metadata_problems", checks="typos")


# -- subtitles ---------------------------------------------------------------


async def test_search_subtitles_sorted_and_summarized(jf, mcp_client):
    route = jf.get("/Items/e1/RemoteSearch/Subtitles/eng").respond(
        json=[
            {"Id": "low", "Name": "a", "CommunityRating": 5, "DownloadCount": 10},
            {"Id": "hash", "Name": "b", "IsHashMatch": True, "CommunityRating": 1, "ProviderName": "Open Subtitles",
             "ThreeLetterISOLanguageName": "eng", "Format": "srt", "HearingImpaired": True},
            {"Id": "high", "Name": "c", "CommunityRating": 9, "DownloadCount": 5},
        ]
    )
    data = await call(mcp_client, "search_subtitles", item_id="e1", language="ENG")
    assert params_of(route) == {"isPerfectMatch": "false"}
    assert [s["id"] for s in data["subtitles"]] == ["hash", "high", "low"]
    assert data["subtitles"][0] == {"id": "hash", "name": "b", "provider": "Open Subtitles", "language": "eng",
                                    "format": "srt", "rating": 1, "exact_file_match": True, "hearing_impaired": True}


async def test_search_subtitles_empty_and_bad_language(jf, mcp_client):
    jf.get("/Items/e1/RemoteSearch/Subtitles/spa").respond(json=[])
    data = await call(mcp_client, "search_subtitles", item_id="e1", language="spa")
    assert data["total_count"] == 0 and "plugin" in data["note"]
    assert "three-letter code" in await call_error(mcp_client, "search_subtitles", item_id="e1", language="en")


async def test_download_subtitle(jf, mcp_client):
    route = jf.post("/Items/e1/RemoteSearch/Subtitles/sub-42").respond(204)
    await call(mcp_client, "download_subtitle", item_id="e1", subtitle_id="sub-42")
    assert route.called
