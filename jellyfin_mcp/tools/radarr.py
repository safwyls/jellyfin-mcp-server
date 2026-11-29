"""Radarr tools: look up, add, list, inspect, search, re-profile, rename and delete movies.

Registered only when RADARR_URL and RADARR_API_KEY are set. Movies can be named by Radarr
movie ID, TMDb ID, or a Jellyfin item ID (matched through its TMDb/IMDb provider IDs).
"""

from __future__ import annotations

import datetime as dt
from typing import Any, Literal

from ..arr import (
    SEERR_ADD_NOTE,
    ArrClient,
    file_quality,
    filter_candidates,
    has_permanent_rejection,
    removal_effects,
    summarize_media_info,
    summarize_queue_entry,
    summarize_rejections,
    with_note,
)
from ..client import JellyfinClient, tool_error
from ..registry import ToolRegistrar
from ..summarize import split_csv

Availability = Literal["announced", "inCinemas", "released"]


def _int_list(value: str, what: str) -> list[int]:
    try:
        ids = [int(v) for v in split_csv(value)]
    except ValueError as e:
        raise tool_error(f"{what} must be comma-separated numbers (got '{value}').") from e
    if not ids:
        raise tool_error(f"{what} is empty.")
    return ids


def _radarr_candidate(c: dict) -> dict:
    out: dict[str, Any] = {"file": c.get("relativePath") or c.get("name") or c.get("path"),
                           "size_gb": round((c.get("size") or 0) / 1e9, 2)}
    if q := file_quality(c):
        out["quality"] = q
    if movie := c.get("movie"):
        out["matched"] = f"{movie.get('title')} ({movie.get('year')})"
    if rejections := summarize_rejections(c):
        out["rejections"] = rejections
    return out


def _seerr_note(enabled: bool):
    """Decorator: add the 'use seerr_request instead' note to a docstring when Seerr is configured."""
    return (lambda fn: with_note(fn, SEERR_ADD_NOTE)) if enabled else (lambda fn: fn)


def summarize_movie(m: dict, profiles: dict[int, str] | None = None) -> dict:
    out: dict[str, Any] = {"id": m.get("id"), "title": m.get("title", ""), "year": m.get("year")}
    if m.get("tmdbId"):
        out["tmdb_id"] = m["tmdbId"]
    if m.get("imdbId"):
        out["imdb_id"] = m["imdbId"]
    out["monitored"] = bool(m.get("monitored"))
    out["has_file"] = bool(m.get("hasFile"))
    if profiles and m.get("qualityProfileId") in profiles:
        out["quality_profile"] = profiles[m["qualityProfileId"]]
    if file := m.get("movieFile"):
        if q := file_quality(file):
            out["file_quality"] = q
        if file.get("size"):
            out["size_gb"] = round(file["size"] / 1e9, 2)
        if file.get("qualityCutoffNotMet"):
            out["below_cutoff"] = True
    if m.get("status"):
        out["status"] = m["status"]
    if not m.get("hasFile") and m.get("isAvailable") is not None:
        out["released"] = bool(m["isAvailable"])
    return out


def _summarize_lookup(m: dict) -> dict:
    out: dict[str, Any] = {"title": m.get("title", ""), "year": m.get("year"), "tmdb_id": m.get("tmdbId")}
    if m.get("imdbId"):
        out["imdb_id"] = m["imdbId"]
    if m.get("overview"):
        out["overview"] = m["overview"][:200] + ("..." if len(m["overview"]) > 200 else "")
    if m.get("status"):
        out["status"] = m["status"]
    out["in_radarr"] = bool(m.get("id"))
    return out


def register(
    tool: ToolRegistrar, jf: JellyfinClient, radarr: ArrClient, seerr_configured: bool = False
) -> None:
    async def resolve_movie(movie_id: int | None, jellyfin_item_id: str | None, tmdb_id: int | None) -> dict:
        given = [v for v in (movie_id, jellyfin_item_id, tmdb_id) if v not in (None, "")]
        if len(given) != 1:
            raise tool_error("Pass exactly one of movie_id, jellyfin_item_id or tmdb_id.")
        if movie_id:
            return await radarr.get(f"/api/v3/movie/{movie_id}")
        label = f"TMDb {tmdb_id}"
        imdb = None
        if jellyfin_item_id:
            item = await jf.get_item(jellyfin_item_id, fields="ProviderIds")
            if item.get("Type") != "Movie":
                raise tool_error(f"{jellyfin_item_id} is a {item.get('Type')} in Jellyfin, not a movie.")
            ids = item.get("ProviderIds") or {}
            tmdb_id, imdb = ids.get("Tmdb"), ids.get("Imdb")
            label = f"'{item.get('Name')}'"
            if not tmdb_id and not imdb:
                raise tool_error(f"{label} has no TMDb or IMDb ID in Jellyfin, so it can't be matched to Radarr.")
        if tmdb_id:
            found = await radarr.get("/api/v3/movie", params={"tmdbId": tmdb_id}) or []
        else:
            found = [m for m in await radarr.get("/api/v3/movie") or [] if m.get("imdbId") == imdb]
        if not found:
            raise tool_error(f"{label} isn't in Radarr. Add it with radarr_add_movie.")
        return found[0]

    @tool("read")
    async def radarr_lookup_movie(query: str | None = None, tmdb_id: int | None = None, limit: int = 10) -> list[dict]:
        """Search Radarr's metadata source for movies to add (by title, or exact TMDb ID).

        Args:
            query: Title, optionally with year, e.g. "Alien 1979".
            tmdb_id: Exact TMDb ID instead of a title search.
            limit: Max results (default 10).
        """
        if tmdb_id:
            return [_summarize_lookup(await radarr.get("/api/v3/movie/lookup/tmdb", params={"tmdbId": tmdb_id}))]
        if not query or not query.strip():
            raise tool_error("Pass a title (query) or tmdb_id.")
        results = await radarr.get("/api/v3/movie/lookup", params={"term": query.strip()}) or []
        return [_summarize_lookup(m) for m in results[:limit]]

    @tool("read")
    async def radarr_list_movies(
        filter: Literal["all", "missing", "downloaded", "monitored", "unmonitored", "below_cutoff"] = "all",
        search: str | None = None,
        quality_profile: str | None = None,
        limit: int = 50,
        start_index: int = 0,
    ) -> dict:
        """List movies in Radarr with their monitoring, file and quality state.

        Args:
            filter: all; missing (monitored, released, no file); downloaded; monitored;
                    unmonitored; below_cutoff (has a file under its profile's cutoff — upgrade candidates).
            search: Only titles containing this text.
            quality_profile: Only movies using this quality profile (name or ID).
            limit: Max results (default 50).
            start_index: Offset for pagination.
        """
        movies = await radarr.get("/api/v3/movie") or []
        profiles = await radarr.profile_names()
        checks = {
            "all": lambda m: True,
            "missing": lambda m: m.get("monitored") and not m.get("hasFile") and m.get("isAvailable"),
            "downloaded": lambda m: m.get("hasFile"),
            "monitored": lambda m: m.get("monitored"),
            "unmonitored": lambda m: not m.get("monitored"),
            "below_cutoff": lambda m: (m.get("movieFile") or {}).get("qualityCutoffNotMet"),
        }
        selected = [m for m in movies if checks[filter](m)]
        if search:
            needle = search.lower()
            selected = [m for m in selected if needle in (m.get("title") or "").lower()]
        if quality_profile:
            profile = await radarr.pick_profile(quality_profile)
            selected = [m for m in selected if m.get("qualityProfileId") == profile["id"]]
        selected.sort(key=lambda m: (m.get("sortTitle") or m.get("title") or "").lower())
        page = selected[start_index:start_index + limit]
        return {"total_count": len(selected), "movies": [summarize_movie(m, profiles) for m in page]}

    @tool("read")
    async def radarr_get_movie(
        movie_id: int | None = None, jellyfin_item_id: str | None = None, tmdb_id: int | None = None
    ) -> dict:
        """Radarr's view of one movie: monitoring, profile, path, file quality and media info.

        Args:
            movie_id: Radarr movie ID.
            jellyfin_item_id: Or a Jellyfin movie ID (matched by TMDb/IMDb ID).
            tmdb_id: Or a TMDb ID.
        """
        movie = await resolve_movie(movie_id, jellyfin_item_id, tmdb_id)
        out = summarize_movie(movie, await radarr.profile_names())
        for key, label in (("path", "path"), ("minimumAvailability", "minimum_availability"),
                           ("added", "added"), ("inCinemas", "in_cinemas"),
                           ("digitalRelease", "digital_release"), ("physicalRelease", "physical_release")):
            if movie.get(key):
                out[label] = movie[key]
        if file := movie.get("movieFile"):
            out["file"] = {
                "relative_path": file.get("relativePath"),
                "quality": file_quality(file),
                "size_gb": round((file.get("size") or 0) / 1e9, 2),
                **({"release_group": file["releaseGroup"]} if file.get("releaseGroup") else {}),
                **summarize_media_info(file),
            }
        return out

    @tool("read")
    async def radarr_activity(include: str = "queue,calendar", days: int = 14) -> dict:
        """What Radarr is doing: the download queue (progress, ETA, problems) and upcoming releases.

        Args:
            include: Comma-separated: "queue", "calendar", or both (default).
            days: How many days ahead the calendar looks (default 14).
        """
        sections = split_csv(include) or ["queue", "calendar"]
        result: dict[str, Any] = {}
        if "queue" in sections:
            data = await radarr.get("/api/v3/queue", params={"page": 1, "pageSize": 50, "includeMovie": True}) or {}
            result["queue"] = {
                "total_count": data.get("totalRecords", 0),
                "items": [summarize_queue_entry(q) | ({"movie": q["movie"].get("title")} if q.get("movie") else {})
                          for q in data.get("records", [])],
            }
        if "calendar" in sections:
            today = dt.date.today()
            movies = await radarr.get("/api/v3/calendar", params={
                "start": today.isoformat(), "end": (today + dt.timedelta(days=days)).isoformat()}) or []
            result["calendar"] = [
                {"title": m.get("title"), "year": m.get("year"), "monitored": bool(m.get("monitored")),
                 **{label: m[key][:10] for key, label in (("inCinemas", "in_cinemas"), ("digitalRelease", "digital"),
                                                          ("physicalRelease", "physical")) if m.get(key)}}
                for m in movies
            ]
        return result

    @tool("read")
    async def radarr_options() -> dict:
        """Radarr's quality profiles, root folders (with free space) and tags — the choices for adding movies."""
        return await radarr.options()

    # With Seerr configured, adding goes through seerr_request; this direct add is admin-only.
    @tool("admin" if seerr_configured else "write")
    @_seerr_note(seerr_configured)
    async def radarr_add_movie(
        tmdb_id: int,
        quality_profile: str | None = None,
        root_folder: str | None = None,
        monitored: bool = True,
        search_now: bool = True,
        minimum_availability: Availability = "released",
    ) -> dict:
        """Add a movie to Radarr so it gets downloaded (find tmdb_id with radarr_lookup_movie).

        Args:
            tmdb_id: TMDb ID of the movie.
            quality_profile: Profile name or ID (see radarr_options); optional if there's only one.
            root_folder: Root folder path (see radarr_options); optional if there's only one.
            monitored: Monitor the movie (default True).
            search_now: Start searching for it immediately (default True).
            minimum_availability: When it counts as available: announced, inCinemas, or released (default).
        """
        if await radarr.get("/api/v3/movie", params={"tmdbId": tmdb_id}):
            raise tool_error(f"TMDb {tmdb_id} is already in Radarr. Use radarr_get_movie or radarr_update_movie.")
        lookup = await radarr.get("/api/v3/movie/lookup/tmdb", params={"tmdbId": tmdb_id})
        if not lookup or not lookup.get("tmdbId"):
            raise tool_error(f"Radarr couldn't find TMDb {tmdb_id}.")
        profile = await radarr.pick_profile(quality_profile)
        folder = await radarr.pick_root_folder(root_folder)
        body = {k: v for k, v in lookup.items() if k != "id"}
        body.update(
            qualityProfileId=profile["id"],
            rootFolderPath=folder["path"],
            monitored=monitored,
            minimumAvailability=minimum_availability,
            addOptions={"searchForMovie": search_now, "monitor": "movieOnly" if monitored else "none"},
        )
        added = await radarr.post("/api/v3/movie", json=body)
        return {
            "added": summarize_movie(added or body, {profile["id"]: profile.get("name", "")}),
            "path": (added or {}).get("path"),
            "searching": search_now,
        }

    @tool("write")
    async def radarr_search_movie(
        movie_ids: str | None = None, jellyfin_item_id: str | None = None, tmdb_id: int | None = None
    ) -> dict:
        """Tell Radarr to search for releases now (for a missing movie, or an upgrade after a profile change).

        Args:
            movie_ids: Comma-separated Radarr movie IDs.
            jellyfin_item_id: Or one Jellyfin movie ID.
            tmdb_id: Or one TMDb ID.
        """
        if movie_ids:
            if jellyfin_item_id or tmdb_id:
                raise tool_error("Pass movie_ids, or one jellyfin_item_id/tmdb_id, not both.")
            ids = [int(i) for i in split_csv(movie_ids)]
        else:
            ids = [(await resolve_movie(None, jellyfin_item_id, tmdb_id))["id"]]
        return await radarr.command("MoviesSearch", movieIds=ids) | {"movie_ids": ids}

    @tool("write", idempotent=True)
    async def radarr_update_movie(
        movie_id: int | None = None,
        jellyfin_item_id: str | None = None,
        tmdb_id: int | None = None,
        quality_profile: str | None = None,
        monitored: bool | None = None,
        minimum_availability: Availability | None = None,
        search_now: bool = False,
    ) -> dict:
        """Change a movie's quality profile, monitoring or availability — e.g. move it to a 4K
        profile and set search_now=True to grab the upgrade.

        Args:
            movie_id: Radarr movie ID (or pass jellyfin_item_id / tmdb_id).
            jellyfin_item_id: Jellyfin movie ID.
            tmdb_id: TMDb ID.
            quality_profile: New profile name or ID.
            monitored: Monitor (True) or stop monitoring (False).
            minimum_availability: announced, inCinemas, or released.
            search_now: Search for a release after saving (default False).
        """
        if quality_profile is None and monitored is None and minimum_availability is None:
            raise tool_error("Nothing to change: pass quality_profile, monitored or minimum_availability.")
        movie = await resolve_movie(movie_id, jellyfin_item_id, tmdb_id)
        changes: dict[str, Any] = {}
        if quality_profile is not None:
            profile = await radarr.pick_profile(quality_profile)
            movie["qualityProfileId"] = profile["id"]
            changes["quality_profile"] = profile.get("name")
        if monitored is not None:
            movie["monitored"] = monitored
            changes["monitored"] = monitored
        if minimum_availability is not None:
            movie["minimumAvailability"] = minimum_availability
            changes["minimum_availability"] = minimum_availability
        await radarr.put(f"/api/v3/movie/{movie['id']}", json=movie)
        result: dict[str, Any] = {"movie": movie.get("title"), "id": movie["id"], "changed": changes}
        if search_now:
            result["search"] = await radarr.command("MoviesSearch", movieIds=[movie["id"]])
        return result

    @tool("admin", destructive=True, idempotent=True)
    async def radarr_rename_movie(
        movie_id: int | None = None,
        jellyfin_item_id: str | None = None,
        tmdb_id: int | None = None,
        dry_run: bool = True,
    ) -> dict:
        """Rename a movie's files to Radarr's naming format, through Radarr, so Radarr keeps
        tracking them. Use this instead of rename_item_files for movies Radarr manages.

        DRY RUN BY DEFAULT: shows Radarr's proposed renames. Call again with dry_run=False to apply.

        Args:
            movie_id: Radarr movie ID (or pass jellyfin_item_id / tmdb_id).
            jellyfin_item_id: Jellyfin movie ID.
            tmdb_id: TMDb ID.
            dry_run: True (default) only previews; False renames.
        """
        movie = await resolve_movie(movie_id, jellyfin_item_id, tmdb_id)
        proposals = await radarr.get("/api/v3/rename", params={"movieId": movie["id"]}) or []
        result: dict[str, Any] = {
            "movie": movie.get("title"),
            "renames": [{"from": p.get("existingPath"), "to": p.get("newPath")} for p in proposals],
        }
        if not proposals:
            result["note"] = "Already named per Radarr's naming settings; nothing to do."
            return result
        if dry_run:
            result.update(dry_run=True, next="Call again with dry_run=False to rename through Radarr.")
            return result
        result["rename"] = await radarr.command(
            "RenameFiles", movieId=movie["id"], files=[p["movieFileId"] for p in proposals])
        result["note"] = "Radarr renames in the background. If Jellyfin doesn't update, run scan_library."
        return result

    @tool("admin", destructive=True, idempotent=True)
    async def radarr_delete_movie(
        movie_id: int | None = None,
        jellyfin_item_id: str | None = None,
        tmdb_id: int | None = None,
        delete_files: bool = False,
        add_exclusion: bool = False,
        dry_run: bool = True,
    ) -> dict:
        """Remove a movie from Radarr, optionally deleting its files.

        DRY RUN BY DEFAULT. With delete_files=True, Radarr deletes the files (into its Recycle
        Bin if one is set under Settings > Media Management; otherwise permanently).

        Args:
            movie_id: Radarr movie ID (or pass jellyfin_item_id / tmdb_id).
            jellyfin_item_id: Jellyfin movie ID.
            tmdb_id: TMDb ID.
            delete_files: Also delete the movie's files (default False: files stay on disk).
            add_exclusion: Stop import lists from re-adding it (default False).
            dry_run: True (default) only previews; False deletes.
        """
        movie = await resolve_movie(movie_id, jellyfin_item_id, tmdb_id)
        file = movie.get("movieFile") or {}
        result: dict[str, Any] = {
            "movie": movie.get("title"), "year": movie.get("year"), "id": movie["id"],
            "path": movie.get("path"), "delete_files": delete_files, "add_exclusion": add_exclusion,
        }
        if delete_files and file:
            result["files_deleted"] = [file.get("relativePath")]
            result["size_gb"] = round((file.get("size") or 0) / 1e9, 2)
        if dry_run:
            result.update(dry_run=True, next="Call again with dry_run=False to remove it from Radarr.")
            return result
        await radarr.delete(f"/api/v3/movie/{movie['id']}",
                            params={"deleteFiles": delete_files, "addImportExclusion": add_exclusion})
        result["deleted"] = True
        if delete_files:
            result["note"] = "Run scan_library in Jellyfin if the movie still shows there."
        return result

    @tool("admin", destructive=True)
    async def radarr_remove_from_queue(
        queue_ids: str,
        remove_from_client: bool = False,
        blocklist: bool = False,
        skip_redownload: bool = False,
        dry_run: bool = True,
    ) -> dict:
        """Remove stuck or unwanted entries from Radarr's download queue (IDs from radarr_activity).

        DRY RUN BY DEFAULT: shows the entries and exactly what removing them would do.

        Args:
            queue_ids: Comma-separated queue entry IDs.
            remove_from_client: Also delete the download and its data from the download client
                                (default False: it stays there, e.g. to keep seeding).
            blocklist: Blocklist the release so Radarr won't grab it again (default False).
            skip_redownload: With blocklist, don't search for a replacement (default False).
            dry_run: True (default) only previews; False removes.
        """
        ids = _int_list(queue_ids, "queue_ids")
        entries = await radarr.queue_entries_by_id(ids, includeMovie=True)
        result: dict[str, Any] = {
            "entries": [summarize_queue_entry(q) | ({"movie": q["movie"].get("title")} if q.get("movie") else {})
                        for q in entries],
            "effects": removal_effects(remove_from_client, blocklist, skip_redownload),
        }
        if dry_run:
            result.update(dry_run=True, next="Call again with dry_run=False to remove them.")
            return result
        await radarr.remove_from_queue(ids, remove_from_client, blocklist, skip_redownload)
        result["removed"] = ids
        return result

    @tool("admin", destructive=True)
    async def radarr_manual_import(
        queue_id: int | None = None,
        download_id: str | None = None,
        folder: str | None = None,
        movie_id: int | None = None,
        jellyfin_item_id: str | None = None,
        files: str | None = None,
        import_mode: Literal["auto", "move", "copy"] = "auto",
        force: bool = False,
        dry_run: bool = True,
    ) -> dict:
        """Manually import a finished download Radarr couldn't import on its own (state importBlocked
        or importPending in radarr_activity) — e.g. a file matched to the wrong movie or not at all.

        DRY RUN BY DEFAULT: shows Radarr's import preview — each file, the movie it matched, and
        any rejections. Files with a permanent rejection (e.g. "not an upgrade", which would replace
        the existing file) are skipped unless force=True.

        Args:
            queue_id: Queue entry ID from radarr_activity (or pass download_id or folder).
            download_id: The download client's ID for the download.
            folder: A folder path as Radarr sees it.
            movie_id: Import into this Radarr movie instead of what Radarr matched.
            jellyfin_item_id: Or a Jellyfin movie ID to import into.
            files: Only files whose path contains one of these comma-separated fragments.
            import_mode: auto (default: Radarr decides move or copy/hardlink), move, or copy.
            force: Also import files with permanent rejections (default False).
            dry_run: True (default) only previews; False imports.
        """
        if sum(v not in (None, "") for v in (queue_id, download_id, folder)) != 1:
            raise tool_error("Pass exactly one of queue_id, download_id or folder.")
        target = None
        if movie_id or jellyfin_item_id:
            target = await resolve_movie(movie_id, jellyfin_item_id, None)
        params: dict[str, Any] = {"filterExistingFiles": True}
        if folder:
            params["folder"] = folder
        else:
            params["downloadId"] = download_id or await radarr.download_id_for(queue_id)  # type: ignore[arg-type]
        if target:
            params["movieId"] = target["id"]
        candidates = filter_candidates(await radarr.get("/api/v3/manualimport", params=params) or [], files)
        importable, skipped = [], []
        for c in candidates:
            movie = target or c.get("movie")
            if not movie or not movie.get("id"):
                skipped.append(_radarr_candidate(c) | {"skipped": "no movie matched; pass movie_id or jellyfin_item_id"})
            elif has_permanent_rejection(c) and not force:
                skipped.append(_radarr_candidate(c) | {"skipped": "permanent rejection; pass force=True to import anyway"})
            else:
                importable.append((c, movie))
        result: dict[str, Any] = {
            "import": [_radarr_candidate(c) | {"into": f"{m.get('title')} ({m.get('year')})"} for c, m in importable],
            "skipped": skipped,
            "import_mode": import_mode,
        }
        if not candidates:
            result["note"] = "Radarr found no files to import there (they may already be imported)."
            return result
        if dry_run or not importable:
            if importable:
                result.update(dry_run=True, next="Call again with dry_run=False to import the files listed under 'import'.")
            return result
        result["command"] = await radarr.command("ManualImport", importMode=import_mode, files=[
            {"path": c["path"], "folderName": c.get("folderName"), "movieId": m["id"],
             "quality": c.get("quality"), "languages": c.get("languages") or [],
             "releaseGroup": c.get("releaseGroup"), "indexerFlags": c.get("indexerFlags") or 0,
             "downloadId": c.get("downloadId")}
            for c, m in importable
        ])
        result["note"] = "Radarr imports in the background; the queue entry clears when it finishes (see radarr_activity)."
        return result
