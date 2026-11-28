"""Collections (Jellyfin "BoxSets"), e.g. a franchise or a curated set of movies.

Listing uses existing tools: browse_library(media_type="BoxSet") lists collections,
and browse_library(library_id=<collection id>) lists what's in one.
"""

from __future__ import annotations

from ..client import JellyfinClient, tool_error
from ..registry import ToolRegistrar
from ..summarize import split_csv


def register(tool: ToolRegistrar, jf: JellyfinClient) -> None:
    @tool("write")
    async def create_collection(name: str, item_ids: str | None = None) -> dict:
        """Create a collection (BoxSet), optionally with initial items.

        List collections with browse_library(media_type="BoxSet"), and a collection's
        contents with browse_library(library_id=<collection id>).

        Args:
            name: Collection name.
            item_ids: Optional comma-separated item IDs (movies, series, albums...) to add.
        """
        if not name.strip():
            raise tool_error("The collection name is empty.")
        params = {"name": name.strip()}
        if ids := split_csv(item_ids):
            params["ids"] = ",".join(ids)
        data = await jf.post("/Collections", params=params)
        return {"id": (data or {}).get("Id", ""), "name": name.strip()}

    @tool("write", destructive=True)
    async def modify_collection(
        collection_id: str,
        add_item_ids: str | None = None,
        remove_item_ids: str | None = None,
    ) -> str:
        """Add and/or remove items in a collection. Removing only unlinks items; media is untouched.

        Args:
            collection_id: The collection's Jellyfin ID.
            add_item_ids: Comma-separated item IDs to add.
            remove_item_ids: Comma-separated item IDs to remove (the media item IDs).
        """
        messages = []
        if add := split_csv(add_item_ids):
            await jf.post(f"/Collections/{collection_id}/Items", params={"ids": ",".join(add)})
            messages.append(f"Added {len(add)} item(s).")
        if remove := split_csv(remove_item_ids):
            await jf.delete(f"/Collections/{collection_id}/Items", params={"ids": ",".join(remove)})
            messages.append(f"Removed {len(remove)} item(s).")
        return " ".join(messages) or "No changes requested."

    @tool("write", destructive=True, idempotent=True)
    async def delete_collection(collection_id: str) -> str:
        """Delete a collection. Its items stay in the library. Refuses if the ID isn't a collection.

        Args:
            collection_id: The collection's Jellyfin ID.
        """
        # DELETE /Items/{id} deletes any item, including media files, so check first.
        collection = await jf.require_type(collection_id, "BoxSet", "collection")
        await jf.delete(f"/Items/{collection_id}")
        return f"Collection {collection_id} ('{collection.get('Name', '')}') deleted."
