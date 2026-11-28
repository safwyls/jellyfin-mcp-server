"""Search, browse, item details, discovery, and media-quality queries."""

from __future__ import annotations

from typing import Any

from ..client import JellyfinClient
from ..media_info import QualityFilter, item_streams, summarize_streams
from ..registry import ToolRegistrar
from ..summarize import split_csv, summarize_item, summarize_items

_LIST_FIELDS = "Overview,DateCreated"
_QUALITY_PAGE_SIZE = 200


def _page(data: dict) -> dict:
    return {
        "total_count": data.get("TotalRecordCount", 0),
        "items": summarize_items(data.get("Items", [])),
    }


def register(tool: ToolRegistrar, jf: JellyfinClient) -> None:
    @tool("read")
    async def search_media(
        query: str,
        media_type: str | None = None,
        limit: int = 20,
        start_index: int = 0,
    ) -> dict:
        """Search the Jellyfin library by name/keyword.

        Args:
            query: Search term.
            media_type: Optional filter — one of Audio, MusicAlbum, MusicArtist, Movie, Series, Episode, Book, Playlist.
            limit: Max results to return (default 20).
            start_index: Offset for pagination.
        """
        params: dict[str, Any] = {
            "SearchTerm": query,
            "Limit": limit,
            "StartIndex": start_index,
            "Recursive": True,
            "Fields": _LIST_FIELDS,
        }
        if media_type:
            params["IncludeItemTypes"] = media_type
        return _page(await jf.get("/Items", params=params))

    @tool("read")
    async def get_item_details(item_id: str, user: str | None = None) -> dict:
        """Get detailed information about a specific Jellyfin item (album, track, movie, etc.).

        Includes genres, tags, studios, people, file path, size, video/audio/subtitle
        streams, provider IDs, and the user's watch state.

        Args:
            item_id: The item's Jellyfin ID.
            user: Optional Jellyfin username for watch state (defaults to the configured user).
        """
        user_id = await jf.user_id(user)
        fields = "Overview,DateCreated,Genres,Tags,Studios,People,Path,MediaSources,MediaStreams,ProviderIds"
        if await jf.server_version() >= (10, 9):
            data = await jf.get(f"/Items/{item_id}", params={"userId": user_id, "Fields": fields})
        else:
            data = await jf.get(f"/Users/{user_id}/Items/{item_id}", params={"Fields": fields})
        detail = summarize_item(data)
        if genres := data.get("Genres"):
            detail["genres"] = genres
        if tags := data.get("Tags"):
            detail["tags"] = tags
        if studios := data.get("Studios"):
            detail["studios"] = [s["Name"] for s in studios]
        if people := data.get("People"):
            detail["people"] = [
                {"name": p["Name"], "id": p.get("Id", ""), "role": p.get("Role", ""), "type": p.get("Type", "")}
                for p in people[:20]
            ]
        if path := data.get("Path"):
            detail["path"] = path
        if container := data.get("Container"):
            detail["container"] = container
        if media := data.get("MediaSources"):
            for src in media[:1]:
                detail["bitrate"] = src.get("Bitrate")
                detail["size_bytes"] = src.get("Size")
        if streams := item_streams(data):
            detail["media"] = summarize_streams(streams)
        if prov_ids := data.get("ProviderIds"):
            detail["provider_ids"] = prov_ids
        return detail

    @tool("read")
    async def browse_library(
        library_id: str | None = None,
        media_type: str | None = None,
        artist_ids: str | None = None,
        genres: str | None = None,
        person_ids: str | None = None,
        studio_ids: str | None = None,
        years: str | None = None,
        played: bool | None = None,
        favorites_only: bool = False,
        min_community_rating: float | None = None,
        sort_by: str = "SortName",
        sort_order: str = "Ascending",
        limit: int = 20,
        start_index: int = 0,
        user: str | None = None,
    ) -> dict:
        """Browse items with filters, sorting and pagination. Results include the user's watch state.

        Args:
            library_id: Optional library ID to scope results.
            media_type: Optional type filter (Audio, MusicAlbum, MusicArtist, Movie, Series, Episode, Book).
            artist_ids: Optional comma-separated artist IDs (e.g. albums by a specific artist).
            genres: Optional comma-separated genre names, matching any (see list_genres).
            person_ids: Optional comma-separated person IDs, e.g. an actor or director (see search_people).
            studio_ids: Optional comma-separated studio IDs.
            years: Optional comma-separated production years, e.g. "1994,1995".
            played: True for only watched/played items, False for only unwatched. Omit for both.
            favorites_only: Only the user's favorites.
            min_community_rating: Only items rated at least this (0-10 scale).
            sort_by: Sort field — SortName, DateCreated, DatePlayed, CommunityRating, ProductionYear, PlayCount, Runtime, Random, etc.
            sort_order: Ascending or Descending.
            limit: Max results (default 20).
            start_index: Offset for pagination.
            user: Optional Jellyfin username whose watch state/favorites to use (defaults to the configured user).
        """
        params: dict[str, Any] = {
            "userId": await jf.user_id(user),
            "SortBy": sort_by,
            "SortOrder": sort_order,
            "Limit": limit,
            "StartIndex": start_index,
            "Recursive": True,
            "Fields": _LIST_FIELDS,
        }
        if library_id:
            params["ParentId"] = library_id
        if media_type:
            params["IncludeItemTypes"] = media_type
        if artist_ids:
            params["ArtistIds"] = artist_ids
        if genre_list := split_csv(genres):
            params["Genres"] = "|".join(genre_list)
        if person_ids:
            params["PersonIds"] = ",".join(split_csv(person_ids))
        if studio_ids:
            params["StudioIds"] = ",".join(split_csv(studio_ids))
        if years:
            params["Years"] = ",".join(split_csv(years))
        if min_community_rating is not None:
            params["MinCommunityRating"] = min_community_rating
        filters = []
        if played is True:
            filters.append("IsPlayed")
        elif played is False:
            filters.append("IsUnplayed")
        if favorites_only:
            filters.append("IsFavorite")
        if filters:
            params["Filters"] = ",".join(filters)
        return _page(await jf.get("/Items", params=params))

    @tool("read")
    async def get_recent_items(
        media_type: str | None = None,
        limit: int = 20,
    ) -> dict:
        """Get recently added items, sorted by date added (newest first).

        Args:
            media_type: Optional type filter (Audio, MusicAlbum, Movie, Series, Episode, Book).
            limit: Max results (default 20).
        """
        params: dict[str, Any] = {
            "SortBy": "DateCreated",
            "SortOrder": "Descending",
            "Limit": limit,
            "Recursive": True,
            "Fields": _LIST_FIELDS,
        }
        if media_type:
            params["IncludeItemTypes"] = media_type
        return _page(await jf.get("/Items", params=params))

    @tool("read")
    async def get_similar_items(item_id: str, limit: int = 10) -> list[dict]:
        """Get items similar to a given item (works for albums, movies, series, etc.).

        Args:
            item_id: The item's Jellyfin ID.
            limit: Max results (default 10).
        """
        data = await jf.get(f"/Items/{item_id}/Similar", params={"Limit": limit})
        return summarize_items(data.get("Items", []))

    @tool("read")
    async def get_continue_watching(
        media_type: str | None = None,
        limit: int = 20,
        user: str | None = None,
    ) -> dict:
        """Items the user started but didn't finish, most recently played first, with progress.

        Args:
            media_type: Optional type filter (Movie, Episode, Audio, AudioBook, Book, Video).
            limit: Max results (default 20).
            user: Optional Jellyfin username (defaults to the configured user).
        """
        params: dict[str, Any] = {
            "userId": await jf.user_id(user),
            "Filters": "IsResumable",
            "SortBy": "DatePlayed",
            "SortOrder": "Descending",
            "Recursive": True,
            "Limit": limit,
            "Fields": _LIST_FIELDS,
        }
        if media_type:
            params["IncludeItemTypes"] = media_type
        return _page(await jf.get("/Items", params=params))

    @tool("read")
    async def list_genres(
        library_id: str | None = None,
        media_type: str | None = None,
        search: str | None = None,
        limit: int = 100,
        start_index: int = 0,
    ) -> dict:
        """List genre names (and IDs) on the server, for use with browse_library(genres=...).

        Args:
            library_id: Optional library ID to only list genres used in that library.
            media_type: Optional item type to scope genres (Movie, Series, MusicAlbum, Audio, Book).
            search: Optional text the genre name must contain.
            limit: Max results (default 100).
            start_index: Offset for pagination.
        """
        params: dict[str, Any] = {
            "userId": await jf.user_id(),
            "SortBy": "SortName",
            "Limit": limit,
            "StartIndex": start_index,
        }
        if library_id:
            params["ParentId"] = library_id
        if media_type:
            params["IncludeItemTypes"] = media_type
        if search:
            params["SearchTerm"] = search
        data = await jf.get("/Genres", params=params)
        return {
            "total_count": data.get("TotalRecordCount", 0),
            "genres": [{"id": g["Id"], "name": g.get("Name", "")} for g in data.get("Items", [])],
        }

    @tool("read")
    async def search_people(
        query: str,
        person_type: str | None = None,
        limit: int = 20,
    ) -> list[dict]:
        """Find actors, directors, writers and other people by name, to get IDs for browse_library(person_ids=...).

        Args:
            query: Name or part of a name.
            person_type: Optional role filter — Actor, Director, Writer, Producer, GuestStar, Composer.
            limit: Max results (default 20).
        """
        params: dict[str, Any] = {"searchTerm": query, "limit": limit, "userId": await jf.user_id()}
        if person_type:
            params["personTypes"] = person_type
        data = await jf.get("/Persons", params=params)
        return [{"id": p["Id"], "name": p.get("Name", "")} for p in data.get("Items", [])]

    @tool("read")
    async def find_media_by_quality(
        media_type: str = "Movie",
        library_id: str | None = None,
        min_height: int | None = None,
        max_height: int | None = None,
        video_codec: str | None = None,
        exclude_video_codec: str | None = None,
        hdr: bool | None = None,
        min_audio_channels: int | None = None,
        audio_language: str | None = None,
        has_subtitle_language: str | None = None,
        missing_subtitle_language: str | None = None,
        limit: int = 50,
        max_scan: int = 5000,
    ) -> dict:
        """Find videos by technical quality: resolution, codec, HDR, audio channels/language, subtitles.

        Examples: 4K movies (min_height=2160); non-HEVC 1080p (max_height=1080,
        exclude_video_codec="hevc"); movies without English subtitles
        (missing_subtitle_language="eng"). Languages are three-letter codes as stored in
        the files, e.g. eng, spa, fre, ger, jpn.

        Args:
            media_type: Movie (default), Episode, MusicVideo, or Video.
            library_id: Optional library ID to scope the scan.
            min_height: Minimum video height in pixels (720, 1080, 2160...).
            max_height: Maximum video height in pixels.
            video_codec: Comma-separated codecs to include, e.g. "hevc,av1" (also h264, vc1, mpeg2video).
            exclude_video_codec: Comma-separated codecs to exclude.
            hdr: True for HDR/Dolby Vision only, False for SDR only.
            min_audio_channels: E.g. 6 for 5.1 or better.
            audio_language: Must have an audio track in this language.
            has_subtitle_language: Must have subtitles in this language.
            missing_subtitle_language: Must NOT have subtitles in this language.
            limit: Max matches to return (default 50).
            max_scan: Max items to inspect before stopping (default 5000).
        """
        qf = QualityFilter(
            min_height=min_height,
            max_height=max_height,
            video_codecs=[c.lower() for c in split_csv(video_codec)],
            exclude_video_codecs=[c.lower() for c in split_csv(exclude_video_codec)],
            hdr=hdr,
            min_audio_channels=min_audio_channels,
            audio_language=(audio_language or "").lower() or None,
            has_subtitle_language=(has_subtitle_language or "").lower() or None,
            missing_subtitle_language=(missing_subtitle_language or "").lower() or None,
        )
        base: dict[str, Any] = {
            "IncludeItemTypes": media_type,
            "Recursive": True,
            "SortBy": "SortName",
            "SortOrder": "Ascending",
            "Fields": "MediaStreams",
        }
        if library_id:
            base["ParentId"] = library_id

        matches: list[dict] = []
        fetched = 0  # items fetched from the server (drives paging)
        inspected = 0  # items actually checked against the filter
        total = 0
        done = False
        while not done and fetched < max_scan:
            page_size = min(_QUALITY_PAGE_SIZE, max_scan - fetched)
            data = await jf.get("/Items", params={**base, "StartIndex": fetched, "Limit": page_size})
            items = data.get("Items", [])
            total = data.get("TotalRecordCount", total)
            fetched += len(items)
            for item in items:
                inspected += 1
                streams = item_streams(item)
                if streams and qf.matches(streams):
                    entry = summarize_item(item)
                    entry.update(summarize_streams(streams))
                    matches.append(entry)
                    if len(matches) >= limit:
                        done = True
                        break
            if not items or fetched >= total:
                break

        return {
            "total_items": total,
            "inspected": inspected,
            # False when stopped early by `limit` or `max_scan`: more matches may exist.
            "complete": inspected >= total,
            "match_count": len(matches),
            "items": matches,
        }
