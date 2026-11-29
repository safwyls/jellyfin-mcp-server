"""Library listing, scanning and statistics."""

from __future__ import annotations

import asyncio
from typing import Any

from ..client import JellyfinClient
from ..registry import ToolRegistrar

# Main item type(s) counted for each library type in get_library_stats.
_LIBRARY_ITEM_TYPES: dict[str, list[str]] = {
    "movies": ["Movie"],
    "tvshows": ["Series", "Episode"],
    "music": ["MusicArtist", "MusicAlbum", "Audio"],
    "books": ["Book"],
    "boxsets": ["BoxSet"],
    "musicvideos": ["MusicVideo"],
    "homevideos": ["Video", "Photo"],
    "photos": ["Photo"],
    "playlists": ["Playlist"],
}

_COUNT_FIELDS = {
    "MovieCount": "movies",
    "SeriesCount": "series",
    "EpisodeCount": "episodes",
    "ArtistCount": "artists",
    "AlbumCount": "albums",
    "SongCount": "songs",
    "MusicVideoCount": "music_videos",
    "BookCount": "books",
    "BoxSetCount": "collections",
    "TrailerCount": "trailers",
    "ProgramCount": "programs",
}


async def library_folders(jf: JellyfinClient) -> list[dict]:
    """Libraries as /Library/VirtualFolders shapes them (ItemId, Name, CollectionType, Locations).

    That route needs admin rights, so user mode lists the caller's own library views instead
    (only the libraries they can see, and no folder paths).
    """
    if not jf.user_mode:
        return await jf.get("/Library/VirtualFolders") or []
    user_id = await jf.user_id()
    if await jf.uses_user_query_routes():
        views = await jf.get("/UserViews", params={"userId": user_id})
    else:
        views = await jf.get(f"/Users/{user_id}/Views")
    return [
        {"ItemId": v.get("Id", ""), "Name": v.get("Name", ""), "CollectionType": v.get("CollectionType", "unknown")}
        for v in (views or {}).get("Items", [])
    ]


def register(tool: ToolRegistrar, jf: JellyfinClient) -> None:
    @tool("read", user_safe=True)
    async def list_libraries() -> list[dict]:
        """List all Jellyfin media libraries with their IDs, names, types, and folder paths."""
        folders = await library_folders(jf)
        out = []
        for f in folders:
            entry = {"id": f.get("ItemId", ""), "name": f["Name"], "type": f.get("CollectionType", "unknown")}
            if "Locations" in f:
                entry["locations"] = f["Locations"]
            out.append(entry)
        return out

    @tool("write", idempotent=True)
    async def scan_all_libraries() -> str:
        """Trigger a full rescan of all Jellyfin libraries. Returns immediately; scan runs in background."""
        await jf.post("/Library/Refresh")
        return "Full library scan triggered."

    @tool("write", idempotent=True)
    async def scan_library(library_id: str) -> str:
        """Trigger a recursive rescan of a specific library.

        Args:
            library_id: The library/item ID from list_libraries().
        """
        await jf.post(f"/Items/{library_id}/Refresh", json={"Recursive": True})
        return f"Library scan triggered for {library_id}."

    @tool("read", user_safe=True)
    async def get_library_stats(user: str | None = None) -> dict:
        """Count items on the server: totals by type, plus per-library counts.

        Args:
            user: Optional Jellyfin username to count as (defaults to the configured user).
                  Counts only include libraries that user can see.
        """
        user_id = await jf.user_id(user)
        counts_raw, folders = await asyncio.gather(
            jf.get("/Items/Counts", params={"userId": user_id}),
            library_folders(jf),
        )
        totals = {
            label: counts_raw[key]
            for key, label in _COUNT_FIELDS.items()
            if counts_raw.get(key)
        }

        async def count(library_id: str, item_type: str) -> int:
            data = await jf.items(
                {
                    "userId": user_id,
                    "ParentId": library_id,
                    "IncludeItemTypes": item_type,
                    "Recursive": True,
                    "Limit": 0,
                }
            )
            return data.get("TotalRecordCount", 0)

        async def library_entry(folder: dict) -> dict:
            lib_type = folder.get("CollectionType", "unknown")
            entry: dict[str, Any] = {
                "id": folder.get("ItemId", ""),
                "name": folder["Name"],
                "type": lib_type,
            }
            types = _LIBRARY_ITEM_TYPES.get(lib_type)
            if types and entry["id"]:
                results = await asyncio.gather(*(count(entry["id"], t) for t in types))
                entry["counts"] = dict(zip(types, results))
            return entry

        libraries = await asyncio.gather(*(library_entry(f) for f in folders))
        return {"totals": totals, "libraries": list(libraries)}
