"""Artwork tools: list_remote_images and set_item_image."""

import httpx
import pytest

from .conftest import call, call_error, params_of

BOXSET = {"Id": "c1", "Name": "Christmas Movies", "Type": "BoxSet", "ImageTags": {}, "BackdropImageTags": []}
WITH_POSTER = {**BOXSET, "ImageTags": {"Primary": "tag1"}}
URL = "https://example.org/art/christmas.jpg"


# -- set_item_image ----------------------------------------------------------


async def test_set_item_image_downloads_and_confirms(jf, mcp_client):
    get = jf.get("/Items/c1").mock(side_effect=[httpx.Response(200, json=BOXSET),
                                                 httpx.Response(200, json=WITH_POSTER)])
    download = jf.post("/Items/c1/RemoteImages/Download").respond(204)

    data = await call(mcp_client, "set_item_image", item_id="c1", image_url=f"  {URL} ")

    assert params_of(download) == {"type": "Primary", "imageUrl": URL}
    # The item is looked up as the configured user before and after (10.9+ query route).
    assert params_of(get, 0)["userId"] == "u-alice"
    assert get.call_count == 2
    assert data == {"id": "c1", "name": "Christmas Movies", "type": "BoxSet", "image_type": "Primary",
                    "image_url": URL, "replaced_existing": False}


async def test_set_item_image_reports_replacement_and_aliases(jf, mcp_client):
    jf.get("/Items/c1").respond(json={**WITH_POSTER, "ImageTags": {"Primary": "t", "Logo": "l"}})
    download = jf.post("/Items/c1/RemoteImages/Download").respond(204)
    data = await call(mcp_client, "set_item_image", item_id="c1", image_url=URL, image_type="clearlogo")
    assert params_of(download)["type"] == "Logo"
    assert data["replaced_existing"] is True
    assert "warning" not in data


async def test_set_item_image_backdrop_counts(jf, mcp_client):
    jf.get("/Items/c1").mock(side_effect=[
        httpx.Response(200, json={**BOXSET, "BackdropImageTags": ["b0"]}),
        httpx.Response(200, json={**BOXSET, "BackdropImageTags": ["b0", "b1"]}),
    ])
    download = jf.post("/Items/c1/RemoteImages/Download").respond(204)
    data = await call(mcp_client, "set_item_image", item_id="c1", image_url=URL, image_type="backdrop")
    assert params_of(download)["type"] == "Backdrop"
    assert data["backdrop_count"] == 2
    assert "replaced_existing" not in data and "warning" not in data


async def test_set_item_image_warns_when_image_missing_after(jf, mcp_client):
    jf.get("/Items/c1").respond(json=BOXSET)
    jf.post("/Items/c1/RemoteImages/Download").respond(204)
    data = await call(mcp_client, "set_item_image", item_id="c1", image_url=URL)
    assert "doesn't show the new image" in data["warning"]


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        ({"image_url": "ftp://example.org/x.jpg"}, "http:// or https://"),
        ({"image_url": "file:///etc/passwd"}, "http:// or https://"),
        ({"image_url": "christmas.jpg"}, "http:// or https://"),
        ({"image_url": URL, "image_type": "Chapter"}, "Unknown image_type 'Chapter'"),
    ],
)
async def test_set_item_image_validation(jf, mcp_client, args, expected):
    get = jf.get("/Items/c1").respond(json=BOXSET)
    download = jf.post("/Items/c1/RemoteImages/Download").respond(204)
    assert expected in await call_error(mcp_client, "set_item_image", item_id="c1", **args)
    assert not get.called and not download.called


async def test_set_item_image_unknown_item(jf, mcp_client):
    jf.get("/Items/nope").respond(404)
    download = jf.post("/Items/nope/RemoteImages/Download").respond(204)
    assert "Not found (404)" in await call_error(mcp_client, "set_item_image", item_id="nope", image_url=URL)
    assert not download.called


async def test_set_item_image_download_failure_explains(jf, mcp_client):
    jf.get("/Items/c1").respond(json=BOXSET)
    jf.post("/Items/c1/RemoteImages/Download").respond(500, text="HttpRequestException")
    error = await call_error(mcp_client, "set_item_image", item_id="c1", image_url=URL)
    assert "server error (500)" in error
    assert "opens an image file directly" in error


# -- list_remote_images ------------------------------------------------------


async def test_list_remote_images(jf, mcp_client):
    jf.get("/Items/m1").respond(json={"Id": "m1", "Name": "Elf", "Type": "Movie"})
    route = jf.get("/Items/m1/RemoteImages").respond(json={
        "Images": [{"ProviderName": "TheMovieDb", "Url": "https://img/a.jpg", "ThumbnailUrl": "https://img/a_t.jpg",
                    "Width": 1000, "Height": 1500, "Language": "en", "CommunityRating": 5.4, "VoteCount": 3,
                    "Type": "Primary", "RatingType": "Score"},
                   {"ProviderName": "TheMovieDb", "Url": "https://img/b.jpg", "Language": None}],
        "TotalRecordCount": 2,
        "Providers": ["TheMovieDb"],
    })
    data = await call(mcp_client, "list_remote_images", item_id="m1", image_type="poster", provider="TheMovieDb")
    assert params_of(route) == {"type": "Primary", "limit": "20", "includeAllLanguages": "false",
                                "providerName": "TheMovieDb"}
    assert data["item"] == {"id": "m1", "name": "Elf", "type": "Movie"}
    assert data["images"] == [
        {"url": "https://img/a.jpg", "thumbnail_url": "https://img/a_t.jpg", "provider": "TheMovieDb",
         "width": 1000, "height": 1500, "language": "en", "rating": 5.4, "votes": 3},
        {"url": "https://img/b.jpg", "provider": "TheMovieDb"},
    ]
    assert data["total_count"] == 2 and "note" not in data


async def test_list_remote_images_none_found(jf, mcp_client):
    jf.get("/Items/c1").respond(json=BOXSET)
    jf.get("/Items/c1/RemoteImages").respond(json={"Images": [], "TotalRecordCount": 0, "Providers": []})
    data = await call(mcp_client, "list_remote_images", item_id="c1")
    assert data["images"] == [] and "set_item_image" in data["note"]


async def test_list_remote_images_bad_type(jf, mcp_client):
    assert "Unknown image_type" in await call_error(mcp_client, "list_remote_images", item_id="c1", image_type="x")


# -- hints -------------------------------------------------------------------


async def test_image_tool_hints(mcp_client):
    tools = {t.name: t for t in await mcp_client.list_tools()}
    setter = tools["set_item_image"].annotations
    assert (setter.read_only_hint, setter.destructive_hint, setter.idempotent_hint) == (False, True, False)
    assert tools["list_remote_images"].annotations.read_only_hint is True
