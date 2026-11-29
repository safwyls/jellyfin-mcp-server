"""Every item listing must send userId.

Jellyfin 12 answers GET /Items without userId with the wrong set (top-level folders and
collections) and ignores IncludeItemTypes, so a missing userId silently truncates results.
This broke find_metadata_problems and find_media_by_quality on a live 12.4 server.
"""

import pytest

from .conftest import call

EMPTY = {"Items": [], "TotalRecordCount": 0}

LISTING_TOOLS = [
    ("search_media", {"query": "alien"}),
    ("get_recent_items", {}),
    ("get_similar_items", {"item_id": "m1"}),
    ("browse_library", {"media_type": "Movie"}),
    ("get_continue_watching", {}),
    ("find_media_by_quality", {"min_height": 2160}),
    ("find_metadata_problems", {"checks": "unidentified,duplicates,missing_episodes"}),
    ("list_playlists", {}),
    ("get_library_stats", {}),
]


@pytest.fixture
def items_routes(jf):
    """Catch every /Items listing (including /Items/{id}/Similar) and the stats endpoints."""
    jf.get("/Items/Counts").respond(json={"MovieCount": 1})
    jf.get("/Library/VirtualFolders").respond(json=[{"Name": "Movies", "ItemId": "lib1", "CollectionType": "movies"}])
    return jf.get(path__regex=r"^/Items(/[^/]+/Similar)?$").respond(json=EMPTY)


@pytest.mark.parametrize(("tool", "args"), LISTING_TOOLS, ids=[t for t, _ in LISTING_TOOLS])
async def test_item_listings_send_user_id(items_routes, mcp_client, tool, args):
    await call(mcp_client, tool, **args)
    assert items_routes.calls, f"{tool} made no /Items request"
    for c in items_routes.calls:
        params = dict(c.request.url.params)
        assert params.get("userId") == "u-alice", f"{tool}: {c.request.url.path} sent no userId ({params})"


async def test_explicit_user_wins(items_routes, mcp_client):
    await call(mcp_client, "browse_library", user="bob")
    assert dict(items_routes.calls[-1].request.url.params)["userId"] == "u-bob"


# User mode offers every listing tool except the library-wide metadata audit.
USER_MODE_LISTINGS = [t for t in LISTING_TOOLS if t[0] != "find_metadata_problems"]


@pytest.mark.parametrize(("tool", "args"), USER_MODE_LISTINGS, ids=[t for t, _ in USER_MODE_LISTINGS])
async def test_item_listings_send_the_callers_id_in_user_mode(tmp_path, jf, items_routes, tool, args):
    from jellyfin_mcp.links import LinkStore

    from .test_user_mode import client_as, user_settings

    jf.get("/System/Info/Public").respond(json={"Version": "10.10.3"})
    jf.get("/UserViews").respond(json={"Items": [{"Id": "lib1", "Name": "Movies", "CollectionType": "movies"}]})
    _, link = LinkStore(tmp_path).create("u-carol", "carol", "jf-token-carol", "dev-carol")
    async with client_as(user_settings(tmp_path), link) as c:
        await call(c, tool, **args)
    assert items_routes.calls, f"{tool} made no /Items request"
    for c in items_routes.calls:
        params = dict(c.request.url.params)
        assert params.get("userId") == "u-carol", f"{tool}: {c.request.url.path} sent no caller userId ({params})"
        assert 'Token="jf-token-carol"' in c.request.headers["Authorization"]
