"""Playlist management."""

from __future__ import annotations

import asyncio
from typing import Any

from ..client import JellyfinClient, tool_error
from ..registry import ToolRegistrar
from ..summarize import split_csv, summarize_item, summarize_items


def register(tool: ToolRegistrar, jf: JellyfinClient) -> None:
    @tool("read", user_safe=True)
    async def list_playlists() -> list[dict]:
        """List all playlists on the server."""
        user_id = await jf.user_id()
        data = await jf.items({"IncludeItemTypes": "Playlist", "Recursive": True})
        playlists = summarize_items(data.get("Items", []))

        async def fetch_count(pl: dict) -> None:
            count_data = await jf.get(
                f"/Playlists/{pl['id']}/Items", params={"UserId": user_id, "Limit": 0}
            )
            pl["item_count"] = count_data.get("TotalRecordCount", 0)

        await asyncio.gather(*[fetch_count(pl) for pl in playlists])
        return playlists

    @tool("write", user_safe=True)
    async def create_playlist(
        name: str,
        item_ids: str | None = None,
        media_type: str = "Audio",
    ) -> dict:
        """Create a new playlist, optionally with initial items.

        Args:
            name: Playlist name.
            item_ids: Optional comma-separated item IDs to add initially.
            media_type: Media type for the playlist — Audio, Video, etc. (default Audio).
        """
        body: dict[str, Any] = {
            "Name": name,
            "UserId": await jf.user_id(),
            "MediaType": media_type,
        }
        if ids := split_csv(item_ids):
            body["Ids"] = ids
        data = await jf.post("/Playlists", json=body)
        return {"id": data["Id"], "name": name}

    @tool("read", user_safe=True)
    async def get_playlist_items(
        playlist_id: str,
        limit: int = 50,
        start_index: int = 0,
    ) -> dict:
        """Get items in a playlist. Each item includes a playlist_item_id needed for removal.

        Args:
            playlist_id: The playlist's Jellyfin ID.
            limit: Max results (default 50).
            start_index: Offset for pagination.
        """
        data = await jf.get(
            f"/Playlists/{playlist_id}/Items",
            params={"UserId": await jf.user_id(), "Limit": limit, "StartIndex": start_index},
        )
        items = []
        for item in data.get("Items", []):
            s = summarize_item(item)
            s["playlist_item_id"] = item.get("PlaylistItemId", item["Id"])
            items.append(s)
        return {"total_count": data.get("TotalRecordCount", 0), "items": items}

    @tool("write", destructive=True, user_safe=True)
    async def modify_playlist(
        playlist_id: str,
        add_item_ids: str | None = None,
        remove_item_ids: str | None = None,
    ) -> str:
        """Add and/or remove items from a playlist in a single operation.

        Args:
            playlist_id: The playlist's Jellyfin ID.
            add_item_ids: Comma-separated item IDs to add to the playlist.
            remove_item_ids: Comma-separated playlist-item IDs to remove (use playlist_item_id from get_playlist_items).
        """
        messages = []
        if add := split_csv(add_item_ids):
            await jf.post(
                f"/Playlists/{playlist_id}/Items",
                params={"Ids": ",".join(add), "UserId": await jf.user_id()},
            )
            messages.append(f"Added {len(add)} item(s).")
        if remove := split_csv(remove_item_ids):
            await jf.delete(f"/Playlists/{playlist_id}/Items", params={"EntryIds": ",".join(remove)})
            messages.append(f"Removed {len(remove)} item(s).")
        return " ".join(messages) or "No changes requested."

    @tool("write", idempotent=True, user_safe=True)
    async def rename_playlist(playlist_id: str, name: str) -> str:
        """Rename a playlist. Needs Jellyfin 10.9 or newer.

        Args:
            playlist_id: The playlist's Jellyfin ID.
            name: The new name.
        """
        if not name.strip():
            raise tool_error("The new playlist name is empty.")
        if not await jf.uses_user_query_routes():
            version = ".".join(map(str, await jf.server_version()))
            raise tool_error(f"Renaming playlists needs Jellyfin 10.9 or newer (server runs {version}).")
        await jf.require_type(playlist_id, "Playlist", "playlist")
        await jf.post(f"/Playlists/{playlist_id}", json={"Name": name.strip()})
        return f"Playlist {playlist_id} renamed to '{name.strip()}'."

    @tool("write", idempotent=True, user_safe=True)
    async def move_playlist_item(playlist_id: str, playlist_item_id: str, new_index: int) -> str:
        """Move one entry to a new position in a playlist.

        Args:
            playlist_id: The playlist's Jellyfin ID.
            playlist_item_id: The entry's playlist_item_id from get_playlist_items (not the media item ID).
            new_index: Zero-based target position (0 = first).
        """
        if new_index < 0:
            raise tool_error("new_index must be 0 or greater (0 is the first position).")
        await jf.post(f"/Playlists/{playlist_id}/Items/{playlist_item_id}/Move/{new_index}")
        return f"Moved entry {playlist_item_id} to position {new_index}."

    @tool("read", user_safe=True)
    async def get_instant_mix(item_id: str, limit: int = 50, user: str | None = None) -> dict:
        """Jellyfin's auto-generated mix of similar music for a song, album, artist, genre or playlist.

        Pass the returned IDs to create_playlist(item_ids=...) to save the mix.

        Args:
            item_id: ID of the seed song, album, artist, music genre or playlist.
            limit: Max tracks (default 50).
            user: Optional Jellyfin username (defaults to the configured user).
        """
        data = await jf.get(
            f"/Items/{item_id}/InstantMix",
            params={"userId": await jf.user_id(user), "Limit": limit},
        )
        return {
            "total_count": data.get("TotalRecordCount", 0),
            "items": summarize_items(data.get("Items", [])),
        }

    @tool("write", destructive=True, idempotent=True, user_safe=True)
    async def delete_playlist(playlist_id: str) -> str:
        """Permanently delete a playlist. Refuses if the ID isn't a playlist.

        Args:
            playlist_id: The playlist's Jellyfin ID.
        """
        # DELETE /Items/{id} deletes any item, including media files, so check first.
        playlist = await jf.require_type(playlist_id, "Playlist", "playlist")
        await jf.delete(f"/Items/{playlist_id}")
        return f"Playlist {playlist_id} ('{playlist.get('Name', '')}') deleted."
