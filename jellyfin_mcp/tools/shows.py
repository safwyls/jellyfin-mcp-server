"""TV shows: seasons, episodes, next up, upcoming."""

from __future__ import annotations

from typing import Any

from ..client import JellyfinClient
from ..registry import ToolRegistrar
from ..summarize import summarize_items

_FIELDS = "Overview,DateCreated"


def register(tool: ToolRegistrar, jf: JellyfinClient) -> None:
    @tool("read", user_safe=True)
    async def get_next_up(
        series_id: str | None = None,
        limit: int = 20,
        user: str | None = None,
    ) -> dict:
        """The next episode to watch for each show the user is following (or for one show).

        Args:
            series_id: Optional series ID to get only that show's next episode.
            limit: Max results (default 20).
            user: Optional Jellyfin username (defaults to the configured user).
        """
        params: dict[str, Any] = {
            "userId": await jf.user_id(user),
            "Limit": limit,
            "Fields": _FIELDS,
        }
        if series_id:
            params["SeriesId"] = series_id
        data = await jf.get("/Shows/NextUp", params=params)
        return {
            "total_count": data.get("TotalRecordCount", 0),
            "items": summarize_items(data.get("Items", [])),
        }

    @tool("read", user_safe=True)
    async def get_upcoming_episodes(limit: int = 20, user: str | None = None) -> dict:
        """Episodes with a future air date for shows in the library, soonest first.

        Only works when Jellyfin knows about unaired episodes (metadata providers list them).

        Args:
            limit: Max results (default 20).
            user: Optional Jellyfin username (defaults to the configured user).
        """
        data = await jf.get(
            "/Shows/Upcoming",
            params={"userId": await jf.user_id(user), "Limit": limit, "Fields": _FIELDS},
        )
        return {
            "total_count": data.get("TotalRecordCount", 0),
            "items": summarize_items(data.get("Items", [])),
        }

    @tool("read", user_safe=True)
    async def get_seasons(series_id: str, user: str | None = None) -> list[dict]:
        """List the seasons of a series, with season IDs and unwatched-episode counts.

        Args:
            series_id: The series ID (from search_media or browse_library with media_type="Series").
            user: Optional Jellyfin username for watch state (defaults to the configured user).
        """
        data = await jf.get(
            f"/Shows/{series_id}/Seasons",
            params={"userId": await jf.user_id(user), "Fields": "ChildCount"},
        )
        return summarize_items(data.get("Items", []))

    @tool("read", user_safe=True)
    async def get_episodes(
        series_id: str,
        season_number: int | None = None,
        season_id: str | None = None,
        limit: int = 100,
        start_index: int = 0,
        user: str | None = None,
    ) -> dict:
        """List episodes of a series in order, optionally for one season, with watch state.

        Episodes marked "missing" are known to Jellyfin but have no file on disk.

        Args:
            series_id: The series ID.
            season_number: Optional season number (e.g. 1). Use 0 for specials.
            season_id: Optional season ID from get_seasons (alternative to season_number).
            limit: Max results (default 100).
            start_index: Offset for pagination.
            user: Optional Jellyfin username for watch state (defaults to the configured user).
        """
        params: dict[str, Any] = {
            "userId": await jf.user_id(user),
            "Limit": limit,
            "StartIndex": start_index,
            "Fields": _FIELDS,
        }
        if season_id:
            params["SeasonId"] = season_id
        elif season_number is not None:
            params["Season"] = season_number
        data = await jf.get(f"/Shows/{series_id}/Episodes", params=params)
        return {
            "total_count": data.get("TotalRecordCount", 0),
            "items": summarize_items(data.get("Items", [])),
        }
