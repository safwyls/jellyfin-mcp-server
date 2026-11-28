"""Phase 2 tools: user data, playlist rename/reorder/instant mix, collections, delete guards."""

import httpx
import pytest

from .conftest import call, call_error, params_of


def use_legacy_server(jf) -> None:
    jf.get("/System/Info").respond(json={"Version": "10.8.13"})


# -- set_user_data -----------------------------------------------------------


async def test_set_user_data_new_routes(jf, mcp_client):
    played = jf.post(path__regex=r"^/UserPlayedItems/i\d$").respond(json={})
    unfav = jf.delete(path__regex=r"^/UserFavoriteItems/i\d$").respond(json={})
    like = jf.post(path__regex=r"^/UserItems/i\d/Rating$").respond(json={})

    data = await call(mcp_client, "set_user_data", item_ids="i1, i2", played=True, favorite=False, rating="like")

    assert data == {"updated_count": 2, "changes": {"played": True, "favorite": False, "rating": "like"}}
    assert played.call_count == unfav.call_count == like.call_count == 2
    assert params_of(played) == {"userId": "u-alice"}
    assert params_of(like) == {"userId": "u-alice", "likes": "true"}


async def test_set_user_data_unplayed_dislike_clear_for_other_user(jf, mcp_client):
    unplayed = jf.delete("/UserPlayedItems/i1").respond(json={})
    await call(mcp_client, "set_user_data", item_ids="i1", played=False, user="bob")
    assert params_of(unplayed) == {"userId": "u-bob"}

    dislike = jf.post("/UserItems/i1/Rating").respond(json={})
    await call(mcp_client, "set_user_data", item_ids="i1", rating="dislike")
    assert params_of(dislike)["likes"] == "false"

    clear = jf.delete("/UserItems/i1/Rating").respond(json={})
    await call(mcp_client, "set_user_data", item_ids="i1", rating="clear")
    assert clear.called


async def test_set_user_data_legacy_routes(jf, mcp_client):
    use_legacy_server(jf)
    played = jf.post("/Users/u-alice/PlayedItems/i1").respond(json={})
    fav = jf.post("/Users/u-alice/FavoriteItems/i1").respond(json={})
    await call(mcp_client, "set_user_data", item_ids="i1", played=True, favorite=True)
    assert played.called and fav.called
    assert params_of(played) == {}


async def test_set_user_data_partial_and_total_failure(jf, mcp_client):
    jf.post("/UserPlayedItems/good").respond(json={})
    jf.post("/UserPlayedItems/bad").respond(404)
    data = await call(mcp_client, "set_user_data", item_ids="good,bad", played=True)
    assert data["updated_count"] == 1
    assert data["failed"][0]["id"] == "bad"
    assert "Not found (404)" in data["failed"][0]["error"]

    message = await call_error(mcp_client, "set_user_data", item_ids="bad", played=True)
    assert message.startswith("No items were updated. First error: Not found (404)")


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        ({"item_ids": "i1"}, "Nothing to change"),
        ({"item_ids": " , ", "played": True}, "item_ids is empty"),
        ({"item_ids": ",".join(f"i{n}" for n in range(201)), "played": True}, "Too many items (201)"),
    ],
)
async def test_set_user_data_validation(jf, mcp_client, args, expected):
    assert expected in await call_error(mcp_client, "set_user_data", **args)


async def test_set_user_data_rejects_unknown_rating(jf, mcp_client):
    result = await mcp_client.call_tool("set_user_data", {"item_ids": "i1", "rating": "love"}, raise_on_error=False)
    assert result.is_error


# -- playlists ---------------------------------------------------------------


async def test_rename_playlist(jf, mcp_client):
    jf.get("/Items/pl1").respond(json={"Id": "pl1", "Name": "Old", "Type": "Playlist"})
    update = jf.post("/Playlists/pl1").respond(204)
    assert await call(mcp_client, "rename_playlist", playlist_id="pl1", name=" New ") == "Playlist pl1 renamed to 'New'."
    assert update.calls[-1].request.content == b'{"Name":"New"}'


async def test_rename_playlist_needs_10_9(jf, mcp_client):
    use_legacy_server(jf)
    assert "needs Jellyfin 10.9 or newer (server runs 10.8.13)" in await call_error(
        mcp_client, "rename_playlist", playlist_id="pl1", name="New"
    )


async def test_move_playlist_item(jf, mcp_client):
    move = jf.post("/Playlists/pl1/Items/entry7/Move/0").respond(204)
    await call(mcp_client, "move_playlist_item", playlist_id="pl1", playlist_item_id="entry7", new_index=0)
    assert move.called
    assert "0 or greater" in await call_error(
        mcp_client, "move_playlist_item", playlist_id="pl1", playlist_item_id="entry7", new_index=-1
    )


async def test_instant_mix(jf, mcp_client):
    mix = jf.get("/Items/song1/InstantMix").respond(
        json={"Items": [{"Id": "s2", "Name": "Next", "Type": "Audio"}], "TotalRecordCount": 1}
    )
    data = await call(mcp_client, "get_instant_mix", item_id="song1", limit=25)
    assert params_of(mix) == {"userId": "u-alice", "Limit": "25"}
    assert data["items"] == [{"id": "s2", "name": "Next", "type": "Audio"}]


# -- delete guards -----------------------------------------------------------


@pytest.mark.parametrize(
    ("tool", "arg", "expected_type"),
    [("delete_playlist", "playlist_id", "playlist"), ("delete_collection", "collection_id", "collection")],
)
async def test_delete_refuses_wrong_item_type(jf, mcp_client, tool, arg, expected_type):
    jf.get("/Items/m1").respond(json={"Id": "m1", "Name": "The Matrix", "Type": "Movie"})
    delete = jf.delete("/Items/m1").respond(204)
    message = await call_error(mcp_client, tool, **{arg: "m1"})
    assert f"Refusing: m1 is a Movie ('The Matrix'), not a {expected_type}" in message
    assert not delete.called


async def test_delete_playlist_deletes_a_playlist(jf, mcp_client):
    jf.get("/Items/pl1").respond(json={"Id": "pl1", "Name": "Road trip", "Type": "Playlist"})
    delete = jf.delete("/Items/pl1").respond(204)
    assert await call(mcp_client, "delete_playlist", playlist_id="pl1") == "Playlist pl1 ('Road trip') deleted."
    assert delete.called


async def test_delete_guard_uses_legacy_item_route(jf, mcp_client):
    use_legacy_server(jf)
    jf.get("/Users/u-alice/Items/bs1").respond(json={"Id": "bs1", "Name": "Marvel", "Type": "BoxSet"})
    delete = jf.delete("/Items/bs1").respond(204)
    await call(mcp_client, "delete_collection", collection_id="bs1")
    assert delete.called


# -- collections -------------------------------------------------------------


async def test_create_and_modify_collection(jf, mcp_client):
    create = jf.post("/Collections").respond(json={"Id": "bs9"})
    data = await call(mcp_client, "create_collection", name="Marvel", item_ids="m1, m2")
    assert data == {"id": "bs9", "name": "Marvel"}
    assert params_of(create) == {"name": "Marvel", "ids": "m1,m2"}

    add = jf.post("/Collections/bs9/Items").respond(204)
    remove = jf.delete("/Collections/bs9/Items").respond(204)
    msg = await call(mcp_client, "modify_collection", collection_id="bs9", add_item_ids="m3", remove_item_ids="m1,m2")
    assert msg == "Added 1 item(s). Removed 2 item(s)."
    assert params_of(add) == {"ids": "m3"}
    assert params_of(remove) == {"ids": "m1,m2"}


async def test_create_collection_requires_name(jf, mcp_client):
    route = jf.post("/Collections").mock(side_effect=lambda r: httpx.Response(500))
    assert "name is empty" in await call_error(mcp_client, "create_collection", name="  ")
    assert not route.called
