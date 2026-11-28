"""Metadata maintenance: refresh, identify (fix a wrong match), edit and lock, audit."""

from __future__ import annotations

from typing import Any, Literal

from ..client import JellyfinClient, tool_error
from ..paging import ScanStats, iter_items
from ..registry import ToolRegistrar
from ..summarize import split_csv, summarize_item

# Item types Jellyfin can look up on metadata providers (/Items/RemoteSearch/{type}).
IDENTIFIABLE_TYPES = {
    "Movie",
    "Series",
    "MusicAlbum",
    "MusicArtist",
    "MusicVideo",
    "BoxSet",
    "Book",
    "Person",
    "Trailer",
}

# How refresh_item_metadata modes map to Jellyfin's refresh options (same as the web UI).
_REFRESH_MODES = {
    "scan": {"metadataRefreshMode": "Default", "imageRefreshMode": "Default", "replaceAllMetadata": False},
    "missing": {"metadataRefreshMode": "FullRefresh", "imageRefreshMode": "FullRefresh", "replaceAllMetadata": False},
    "replace_all": {"metadataRefreshMode": "FullRefresh", "imageRefreshMode": "FullRefresh", "replaceAllMetadata": True},
}

# Fields fetched before an edit. POST /Items/{id} replaces the item with the posted
# copy, so anything missing from the GET could be wiped; fetch everything editable.
_EDIT_FIELDS = (
    "Genres,Tags,Overview,Studios,Taglines,ProductionLocations,ProviderIds,DateCreated,"
    "SortName,OriginalTitle,Settings,People,CustomRating"
)
# Fields compared before/after an edit to catch anything changed by accident.
_WATCHED_FIELDS = (
    "Name",
    "ForcedSortName",
    "OriginalTitle",
    "Overview",
    "ProductionYear",
    "Genres",
    "Tags",
    "OfficialRating",
    "CommunityRating",
    "ProviderIds",
    "Studios",
)
# Edited fields that Jellyfin can lock against future refreshes (MetadataField enum).
_LOCKABLE = {"Name": "Name", "Overview": "Overview", "Genres": "Genres", "Tags": "Tags", "OfficialRating": "OfficialRating"}

PROBLEM_CHECKS = ("unidentified", "no_overview", "no_poster", "no_genres", "duplicates", "missing_episodes")
_DEFAULT_CHECKS = "unidentified,no_overview,no_poster,no_genres,duplicates"
# Provider IDs used to spot duplicates, most specific first.
_DUPLICATE_KEYS = ("Imdb", "Tmdb", "Tvdb", "MusicBrainzReleaseGroup", "MusicBrainzAlbum", "MusicBrainzArtist")


def _clean_provider_ids(ids: dict | None) -> dict[str, str]:
    return {k: str(v) for k, v in (ids or {}).items() if v not in (None, "")}


def _summarize_match(result: dict) -> dict:
    out: dict[str, Any] = {"name": result.get("Name", "")}
    if year := result.get("ProductionYear"):
        out["year"] = year
    if provider := result.get("SearchProviderName"):
        out["provider"] = provider
    if ids := _clean_provider_ids(result.get("ProviderIds")):
        out["provider_ids"] = ids
    # Album/artist results carry artists as nested search results ({"Name": ...}).
    artists = [a.get("Name", "") for a in result.get("Artists") or [] if isinstance(a, dict)]
    if not artists and isinstance(result.get("AlbumArtist"), dict):
        artists = [result["AlbumArtist"].get("Name", "")]
    if artists := [a for a in artists if a]:
        out["artists"] = artists
    if overview := result.get("Overview"):
        out["overview"] = overview[:200] + "..." if len(overview) > 200 else overview
    return out


def register(tool: ToolRegistrar, jf: JellyfinClient) -> None:
    # "replace_all" overwrites existing metadata, so the tool is flagged destructive.
    @tool("write", destructive=True, idempotent=True)
    async def refresh_item_metadata(
        item_id: str,
        mode: Literal["scan", "missing", "replace_all"] = "missing",
        replace_images: bool = False,
    ) -> str:
        """Refresh metadata for one item (movie, series, album, ...) or a whole folder/library.

        Runs in the background on the server; check results with get_item_details later.

        Args:
            item_id: The item, series, season, album or library ID.
            mode: "scan" looks for new/changed files only; "missing" (default) fills in
                  missing metadata and images from providers; "replace_all" re-downloads
                  everything and overwrites existing values (except locked fields).
            replace_images: Also replace existing images (posters, backdrops).
        """
        params = {**_REFRESH_MODES[mode], "replaceAllImages": replace_images}
        await jf.post(f"/Items/{item_id}/Refresh", params=params)
        return f"Metadata refresh ({mode}{', replacing images' if replace_images else ''}) started for {item_id}."

    @tool("read")
    async def search_metadata_matches(
        item_id: str,
        name: str | None = None,
        year: int | None = None,
        provider_ids: dict[str, str] | None = None,
    ) -> dict:
        """Search metadata providers (TMDB, TVDB, MusicBrainz...) for what an item really is.

        Use when an item is misidentified or unidentified, then pass the right result's
        provider_ids to apply_metadata_match. Works for movies, series, albums, artists,
        music videos, collections, books and people (identify episodes via their series).

        Args:
            item_id: The item to identify.
            name: Title to search for (defaults to the item's current name).
            year: Release year to narrow results (defaults to the item's year).
            provider_ids: Optional known IDs, e.g. {"Imdb": "tt0133093"} or {"Tmdb": "603"}.
        """
        item = await jf.get_item(item_id, fields="ProviderIds")
        item_type = item.get("Type", "")
        if item_type not in IDENTIFIABLE_TYPES:
            raise tool_error(
                f"{item_type or 'This item'} items can't be identified directly. "
                f"Identify the parent series or album instead. Supported: {', '.join(sorted(IDENTIFIABLE_TYPES))}."
            )
        search_info: dict[str, Any] = {"Name": name or item.get("Name", "")}
        if year or item.get("ProductionYear"):
            search_info["Year"] = year or item.get("ProductionYear")
        if provider_ids:
            search_info["ProviderIds"] = provider_ids
        results = await jf.post(
            f"/Items/RemoteSearch/{item_type}",
            json={"SearchInfo": search_info, "ItemId": item_id, "IncludeDisabledProviders": False},
            timeout=60.0,
        )
        return {
            "item": {
                "id": item_id,
                "name": item.get("Name", ""),
                "type": item_type,
                "current_provider_ids": _clean_provider_ids(item.get("ProviderIds")),
            },
            "matches": [_summarize_match(r) for r in results or []],
        }

    @tool("write", destructive=True, idempotent=True)
    async def apply_metadata_match(
        item_id: str,
        provider_ids: dict[str, str],
        name: str | None = None,
        year: int | None = None,
        replace_images: bool = True,
    ) -> str:
        """Re-identify an item as a specific provider match and replace its metadata.

        Overwrites the item's metadata (and by default its images) with the match's.
        Get provider_ids from search_metadata_matches. Can take a while for a series.

        Args:
            item_id: The item to fix.
            provider_ids: The chosen match's IDs, e.g. {"Tmdb": "603", "Imdb": "tt0133093"}.
            name: The match's name (optional, helps the server log what was applied).
            year: The match's year (optional).
            replace_images: Replace posters/backdrops with the new match's (default True).
        """
        ids = _clean_provider_ids(provider_ids)
        if not ids:
            raise tool_error("provider_ids is empty; pass at least one, e.g. {\"Tmdb\": \"603\"}.")
        result: dict[str, Any] = {"ProviderIds": ids}
        if name:
            result["Name"] = name
        if year:
            result["ProductionYear"] = year
        await jf.post(
            f"/Items/RemoteSearch/Apply/{item_id}",
            json=result,
            params={"replaceAllImages": replace_images},
            timeout=180.0,
        )
        updated = await jf.get_item(item_id, fields="ProviderIds")
        return (
            f"Applied match to {item_id}; it is now '{updated.get('Name', '')}' "
            f"({updated.get('ProductionYear', 'no year')}) with IDs {_clean_provider_ids(updated.get('ProviderIds'))}."
        )

    @tool("write", destructive=True, idempotent=True)
    async def update_item_metadata(
        item_id: str,
        name: str | None = None,
        sort_name: str | None = None,
        original_title: str | None = None,
        overview: str | None = None,
        year: int | None = None,
        genres: str | None = None,
        tags: str | None = None,
        official_rating: str | None = None,
        community_rating: float | None = None,
        lock_edited_fields: bool = True,
        lock_item: bool | None = None,
    ) -> dict:
        """Edit an item's metadata fields. Only the arguments you pass are changed.

        By default, edited fields that Jellyfin can lock (name, overview, genres, tags,
        official rating) are locked so a later metadata refresh won't overwrite them.

        Args:
            item_id: The item to edit.
            name: New title.
            sort_name: Name used for sorting (e.g. "Matrix, The").
            original_title: Original-language title.
            overview: New description/plot.
            year: Production year.
            genres: Comma-separated genres; REPLACES the current list ("" clears it).
            tags: Comma-separated tags; REPLACES the current list ("" clears it).
            official_rating: Age rating, e.g. "PG-13", "TV-MA".
            community_rating: Rating on a 0-10 scale.
            lock_edited_fields: Lock the edited fields against refreshes (default True).
            lock_item: True to lock ALL metadata for this item (no refresh changes it), False to unlock.
        """
        item = await jf.get_item(item_id, fields=_EDIT_FIELDS)
        before = {k: item.get(k) for k in _WATCHED_FIELDS}

        edits: dict[str, Any] = {}
        if name is not None:
            if not name.strip():
                raise tool_error("name can't be empty.")
            edits["Name"] = name.strip()
        if sort_name is not None:
            edits["ForcedSortName"] = sort_name.strip() or None
        if original_title is not None:
            edits["OriginalTitle"] = original_title.strip() or None
        if overview is not None:
            edits["Overview"] = overview
        if year is not None:
            edits["ProductionYear"] = year
        if genres is not None:
            edits["Genres"] = split_csv(genres)
        if tags is not None:
            edits["Tags"] = split_csv(tags)
        if official_rating is not None:
            edits["OfficialRating"] = official_rating.strip() or None
        if community_rating is not None:
            if not 0 <= community_rating <= 10:
                raise tool_error("community_rating must be between 0 and 10.")
            edits["CommunityRating"] = community_rating
        if not edits and lock_item is None:
            raise tool_error("Nothing to change: pass at least one field to edit.")

        item.update(edits)
        locked = list(item.get("LockedFields") or [])
        if lock_edited_fields:
            for key in edits:
                if (field := _LOCKABLE.get(key)) and field not in locked:
                    locked.append(field)
        item["LockedFields"] = locked
        if lock_item is not None:
            item["LockData"] = lock_item

        await jf.post(f"/Items/{item_id}", json=item)

        after_item = await jf.get_item(item_id, fields=_EDIT_FIELDS)
        after = {k: after_item.get(k) for k in _WATCHED_FIELDS}
        # Anything that changed but wasn't asked for means the round trip lost data.
        unexpected = {
            k: {"before": before[k], "after": after[k]}
            for k in _WATCHED_FIELDS
            if k not in edits and before[k] != after[k]
        }
        result: dict[str, Any] = {
            "id": item_id,
            "name": after_item.get("Name", ""),
            "updated": {k: after.get(k) for k in edits},
            "locked_fields": after_item.get("LockedFields") or [],
            "item_locked": bool(after_item.get("LockData")),
        }
        if unexpected:
            result["unexpected_changes"] = unexpected
            result["warning"] = (
                "Fields you didn't edit changed during the update; review them and fix "
                "with update_item_metadata if needed."
            )
        return result

    @tool("read")
    async def find_metadata_problems(
        media_type: str = "Movie",
        library_id: str | None = None,
        checks: str = _DEFAULT_CHECKS,
        limit: int = 50,
        max_scan: int = 5000,
    ) -> dict:
        """Audit a library for metadata problems: unidentified items, missing overview,
        poster or genres, duplicates, and (for shows) missing episodes.

        Args:
            media_type: Item type to audit — Movie (default), Series, MusicAlbum, MusicArtist, Book.
            library_id: Optional library ID to scope the audit.
            checks: Comma-separated checks: unidentified (no provider IDs), no_overview,
                    no_poster, no_genres, duplicates (same provider ID or same name+year),
                    missing_episodes (episodes Jellyfin knows of but has no file for;
                    needs the server to track missing episodes). Default: all but missing_episodes.
            limit: Max problem items (and max duplicate groups) to return (default 50).
            max_scan: Max items to inspect (default 5000).
        """
        wanted = split_csv(checks) or split_csv(_DEFAULT_CHECKS)
        if unknown := [c for c in wanted if c not in PROBLEM_CHECKS]:
            raise tool_error(f"Unknown check(s): {', '.join(unknown)}. Valid: {', '.join(PROBLEM_CHECKS)}.")

        result: dict[str, Any] = {}
        item_checks = [c for c in wanted if c not in ("duplicates", "missing_episodes")]
        if item_checks or "duplicates" in wanted:
            params: dict[str, Any] = {
                "IncludeItemTypes": media_type,
                "Recursive": True,
                "SortBy": "SortName",
                "SortOrder": "Ascending",
                "Fields": "ProviderIds,Overview,Genres,Path",
            }
            if library_id:
                params["ParentId"] = library_id
            stats = ScanStats()
            counts = dict.fromkeys(item_checks, 0)
            problems: list[dict] = []
            groups: dict[str, list[dict]] = {}

            async for item in iter_items(jf, params, max_scan, stats):
                found = []
                provider_ids = _clean_provider_ids(item.get("ProviderIds"))
                if "unidentified" in item_checks and not provider_ids:
                    found.append("unidentified")
                if "no_overview" in item_checks and not (item.get("Overview") or "").strip():
                    found.append("no_overview")
                if "no_poster" in item_checks and "Primary" not in (item.get("ImageTags") or {}):
                    found.append("no_poster")
                if "no_genres" in item_checks and not item.get("Genres"):
                    found.append("no_genres")
                for check in found:
                    counts[check] += 1
                if found and len(problems) < limit:
                    entry = summarize_item(item)
                    entry.pop("overview", None)
                    entry["problems"] = found
                    problems.append(entry)

                if "duplicates" in wanted:
                    key = next(
                        (f"{k}:{provider_ids[k]}" for k in _DUPLICATE_KEYS if k in provider_ids),
                        None,
                    ) or f"name:{(item.get('Name') or '').strip().lower()}|{item.get('ProductionYear') or ''}"
                    groups.setdefault(key, []).append(
                        {"id": item["Id"], "name": item.get("Name", ""), "year": item.get("ProductionYear"),
                         "path": item.get("Path")}
                    )

            result.update(
                total_items=stats.total,
                inspected=stats.inspected,
                complete=stats.complete,
            )
            if item_checks:
                result["counts"] = counts
                result["items"] = problems
            if "duplicates" in wanted:
                dupes = [{"key": k, "items": v} for k, v in groups.items() if len(v) > 1]
                result["duplicate_group_count"] = len(dupes)
                result["duplicates"] = dupes[:limit]

        if "missing_episodes" in wanted:
            params = {
                "IncludeItemTypes": "Episode",
                "IsMissing": True,
                "Recursive": True,
                "SortBy": "SeriesSortName,ParentIndexNumber,IndexNumber",
                "Limit": limit,
                "Fields": "DateCreated",
            }
            if library_id:
                params["ParentId"] = library_id
            data = await jf.get("/Items", params=params)
            result["missing_episodes"] = {
                "total_count": data.get("TotalRecordCount", 0),
                "items": [summarize_item(i) for i in data.get("Items", [])],
            }
        return result
