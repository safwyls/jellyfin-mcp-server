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
