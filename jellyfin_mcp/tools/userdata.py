"""Per-user item data: played state, favorites, likes."""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Literal

from fastmcp.exceptions import ToolError

from ..client import JellyfinClient, tool_error
from ..registry import ToolRegistrar
from ..summarize import split_csv

MAX_ITEMS_PER_CALL = 200
_CONCURRENCY = 8


def register(tool: ToolRegistrar, jf: JellyfinClient) -> None:
    # Reversible per-user state, so not flagged destructive; marking unplayed does
    # reset progress and play count (noted in the docstring).
    @tool("write", idempotent=True, user_safe=True)
    async def set_user_data(
        item_ids: str,
        played: bool | None = None,
        favorite: bool | None = None,
        rating: Literal["like", "dislike", "clear"] | None = None,
        user: str | None = None,
    ) -> dict:
        """Mark items played/unplayed, add/remove favorites, or like/dislike them, for one user.

        Marking a Series or Season played (or unplayed) applies to all its episodes, so
        "mark season 2 watched" is one call with the season ID from get_seasons.
        Marking unplayed also clears resume progress and the play count.

        Args:
            item_ids: Comma-separated item IDs (up to 200).
            played: True to mark played/watched, False to mark unplayed. Omit to leave as is.
            favorite: True to add to favorites, False to remove. Omit to leave as is.
            rating: "like", "dislike", or "clear" to remove a like/dislike. Omit to leave as is.
            user: Optional Jellyfin username (defaults to the configured user).
        """
        ids = split_csv(item_ids)
        if not ids:
            raise tool_error("item_ids is empty; pass one or more comma-separated item IDs.")
        if len(ids) > MAX_ITEMS_PER_CALL:
            raise tool_error(
                f"Too many items ({len(ids)}); pass at most {MAX_ITEMS_PER_CALL} per call, or "
                "use a Season/Series ID to mark all its episodes at once."
            )
        if played is None and favorite is None and rating is None:
            raise tool_error("Nothing to change: set played, favorite and/or rating.")

        user_id = await jf.user_id(user)
        new_routes = await jf.uses_user_query_routes()
        query = {"userId": user_id} if new_routes else {}

        def route(new: str, legacy: str) -> str:
            return new if new_routes else legacy

        async def apply_one(item_id: str) -> None:
            if played is not None:
                path = route(f"/UserPlayedItems/{item_id}", f"/Users/{user_id}/PlayedItems/{item_id}")
                await (jf.post(path, params=query) if played else jf.delete(path, params=query))
            if favorite is not None:
                path = route(f"/UserFavoriteItems/{item_id}", f"/Users/{user_id}/FavoriteItems/{item_id}")
                await (jf.post(path, params=query) if favorite else jf.delete(path, params=query))
            if rating is not None:
                path = route(f"/UserItems/{item_id}/Rating", f"/Users/{user_id}/Items/{item_id}/Rating")
                if rating == "clear":
                    await jf.delete(path, params=query)
                else:
                    await jf.post(path, params={**query, "likes": rating == "like"})

        semaphore = asyncio.Semaphore(_CONCURRENCY)

        async def guarded(item_id: str) -> tuple[str, str | None]:
            async with semaphore:
                try:
                    await apply_one(item_id)
                    return item_id, None
                except ToolError as e:
                    return item_id, str(e)

        outcomes = await asyncio.gather(*(guarded(i) for i in ids))
        updated = [i for i, err in outcomes if err is None]
        failed = [{"id": i, "error": err} for i, err in outcomes if err is not None]
        if not updated:
            # Each failure was already logged by tool_error; don't log a summary twice.
            raise ToolError(
                f"No items were updated. First error: {failed[0]['error']}",
                log_level=logging.DEBUG,
            )

        changes: dict[str, Any] = {}
        if played is not None:
            changes["played"] = played
        if favorite is not None:
            changes["favorite"] = favorite
        if rating is not None:
            changes["rating"] = rating
        result: dict[str, Any] = {"updated_count": len(updated), "changes": changes}
        if failed:
            result["failed"] = failed
        return result
