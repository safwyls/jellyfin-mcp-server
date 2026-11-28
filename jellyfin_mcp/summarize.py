"""Trim Jellyfin item JSON down to the fields an LLM actually needs."""

from __future__ import annotations

from typing import Any

TICKS_PER_SECOND = 10_000_000


def summarize_item(item: dict) -> dict:
    """Extract only the LLM-relevant fields from a Jellyfin item."""
    summary: dict[str, Any] = {"id": item["Id"], "name": item.get("Name", "")}

    if t := item.get("Type"):
        summary["type"] = t
    if y := item.get("ProductionYear"):
        summary["year"] = y
    if artists := item.get("Artists"):
        summary["artists"] = artists
    elif artist := item.get("AlbumArtist"):
        summary["artist"] = artist
    if album := item.get("Album"):
        summary["album"] = album
    if series := item.get("SeriesName"):
        summary["series"] = series
    if series_id := item.get("SeriesId"):
        summary["series_id"] = series_id
    item_type = item.get("Type")
    # Season 0 is "Specials", so keep 0 for episodes and seasons.
    sn = item.get("ParentIndexNumber")
    if sn is not None and (sn or item_type == "Episode"):
        summary["season"] = sn
    idx = item.get("IndexNumber")
    if idx is not None:
        if item_type == "Season":
            summary["season_number"] = idx
        elif idx and item_type == "Audio":
            summary["track"] = idx
        elif idx:
            summary["episode"] = idx
    if ticks := item.get("RunTimeTicks"):
        summary["duration_seconds"] = round(ticks / TICKS_PER_SECOND)
    if rating := item.get("CommunityRating"):
        summary["community_rating"] = round(rating, 1)
    if official := item.get("OfficialRating"):
        summary["official_rating"] = official
    if premiere := item.get("PremiereDate"):
        if item.get("Type") == "Episode":
            summary["air_date"] = premiere[:10]
    if overview := item.get("Overview"):
        summary["overview"] = overview[:300] + "..." if len(overview) > 300 else overview
    if da := item.get("DateCreated"):
        summary["date_added"] = da
    if (count := item.get("ChildCount")) and item.get("Type") != "Playlist":
        summary["child_count"] = count
    if item.get("LocationType") == "Virtual":
        # Known to metadata providers but no file on disk (e.g. a missing episode).
        summary["missing"] = True
    if ud := summarize_user_data(item.get("UserData")):
        summary["user_data"] = ud

    return summary


def summarize_user_data(user_data: dict | None) -> dict:
    """Per-user watch state. Only non-default values are kept, to save tokens."""
    if not user_data:
        return {}
    out: dict[str, Any] = {}
    if user_data.get("Played"):
        out["played"] = True
    if (plays := user_data.get("PlayCount")) and plays > 1:
        out["play_count"] = plays
    if user_data.get("IsFavorite"):
        out["favorite"] = True
    if pct := user_data.get("PlayedPercentage"):
        out["progress_percent"] = round(pct, 1)
    if (unplayed := user_data.get("UnplayedItemCount")) is not None and unplayed > 0:
        out["unplayed_count"] = unplayed
    if last := user_data.get("LastPlayedDate"):
        out["last_played"] = last
    return out


def summarize_items(items: list[dict]) -> list[dict]:
    return [summarize_item(i) for i in items]


def split_csv(value: str | None) -> list[str]:
    """'a, b,,c' -> ['a', 'b', 'c']."""
    if not value:
        return []
    return [part.strip() for part in value.split(",") if part.strip()]
