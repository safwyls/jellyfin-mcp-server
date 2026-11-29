"""Sonarr tools: look up, add, list, inspect, find missing, search, update, rename and delete series.

Registered only when SONARR_URL and SONARR_API_KEY are set. Series can be named by Sonarr
series ID, TVDb ID, or a Jellyfin series/season/episode ID (matched through the series'
TVDb, TMDb or IMDb provider IDs).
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
    summarize_queue_entry,
    summarize_rejections,
    with_note,
)
from ..client import JellyfinClient, tool_error
from ..registry import ToolRegistrar
from ..summarize import split_csv

Monitor = Literal["all", "future", "missing", "existing", "firstSeason", "lastSeason", "latestSeason", "pilot", "recent", "none"]


def _int_list(value: str, what: str) -> list[int]:
    try:
        ids = [int(v) for v in split_csv(value)]
    except ValueError as e:
        raise tool_error(f"{what} must be comma-separated numbers (got '{value}').") from e
    if not ids:
        raise tool_error(f"{what} is empty.")
    return ids


def _sonarr_candidate(c: dict) -> dict:
    out: dict[str, Any] = {"file": c.get("relativePath") or c.get("name") or c.get("path"),
                           "size_gb": round((c.get("size") or 0) / 1e9, 2)}
    if q := file_quality(c):
        out["quality"] = q
    if series := c.get("series"):
        out["matched"] = series.get("title")
    if episodes := c.get("episodes"):
        out["episodes"] = [f"S{e.get('seasonNumber', 0):02d}E{e.get('episodeNumber', 0):02d}" for e in episodes]
    if rejections := summarize_rejections(c):
        out["rejections"] = rejections
    return out


def _seerr_note(enabled: bool):
    """Decorator: add the 'use seerr_request instead' note to a docstring when Seerr is configured."""
    return (lambda fn: with_note(fn, SEERR_ADD_NOTE)) if enabled else (lambda fn: fn)


def summarize_series(s: dict, profiles: dict[int, str] | None = None) -> dict:
    stats = s.get("statistics") or {}
    out: dict[str, Any] = {"id": s.get("id"), "title": s.get("title", ""), "year": s.get("year")}
    if s.get("tvdbId"):
        out["tvdb_id"] = s["tvdbId"]
    out["monitored"] = bool(s.get("monitored"))
    if s.get("status"):
        out["status"] = s["status"]
    if stats:
        out["episodes"] = f"{stats.get('episodeFileCount', 0)}/{stats.get('episodeCount', 0)}"
        if stats.get("sizeOnDisk"):
            out["size_gb"] = round(stats["sizeOnDisk"] / 1e9, 1)
    if profiles and s.get("qualityProfileId") in profiles:
        out["quality_profile"] = profiles[s["qualityProfileId"]]
    if s.get("nextAiring"):
        out["next_airing"] = s["nextAiring"][:10]
    return out


def _summarize_episode(e: dict) -> dict:
    out: dict[str, Any] = {
        "id": e.get("id"),
        "season": e.get("seasonNumber"),
        "episode": e.get("episodeNumber"),
        "title": e.get("title", ""),
    }
    if e.get("airDateUtc"):
        out["air_date"] = e["airDateUtc"][:10]
    if series := e.get("series"):
        out["series"] = series.get("title")
    out["has_file"] = bool(e.get("hasFile"))
    out["monitored"] = bool(e.get("monitored"))
    return out


def _aired(e: dict, now: dt.datetime) -> bool:
    air = e.get("airDateUtc")
    if not air:
        return False
    try:
        return dt.datetime.fromisoformat(air.replace("Z", "+00:00")) <= now
    except ValueError:
        return False


def register(
    tool: ToolRegistrar, jf: JellyfinClient, sonarr: ArrClient, seerr_configured: bool = False
) -> None:
    async def resolve(
        series_id: int | None, jellyfin_item_id: str | None, tvdb_id: int | None
    ) -> tuple[dict, int | None, list[int] | None]:
        """Return (series, season_number, episode_numbers). The last two come from a Jellyfin season/episode."""
        given = [v for v in (series_id, jellyfin_item_id, tvdb_id) if v not in (None, "")]
        if len(given) != 1:
            raise tool_error("Pass exactly one of series_id, jellyfin_item_id or tvdb_id.")
        if series_id:
            return await sonarr.get(f"/api/v3/series/{series_id}"), None, None
        season = episodes = None
        ids: dict = {}
        label = f"TVDb {tvdb_id}"
        if jellyfin_item_id:
            item = await jf.get_item(jellyfin_item_id, fields="ProviderIds")
            kind = item.get("Type")
            if kind == "Episode":
                season = item.get("ParentIndexNumber")
                first = item.get("IndexNumber")
                episodes = list(range(first, (item.get("IndexNumberEnd") or first) + 1)) if first is not None else None
            elif kind == "Season":
                season = item.get("IndexNumber")
            elif kind != "Series":
                raise tool_error(f"{jellyfin_item_id} is a {kind} in Jellyfin, not a series, season or episode.")
            series_item = item if kind == "Series" else await jf.get_item(item["SeriesId"], fields="ProviderIds")
            ids = series_item.get("ProviderIds") or {}
            tvdb_id = ids.get("Tvdb")
            label = f"'{series_item.get('Name')}'"
        if tvdb_id:
            found = await sonarr.get("/api/v3/series", params={"tvdbId": tvdb_id}) or []
        elif ids.get("Tmdb") or ids.get("Imdb"):
            found = [
                s for s in await sonarr.get("/api/v3/series") or []
                if (ids.get("Tmdb") and str(s.get("tmdbId")) == str(ids["Tmdb"]))
                or (ids.get("Imdb") and s.get("imdbId") == ids["Imdb"])
            ]
        else:
            raise tool_error(f"{label} has no TVDb, TMDb or IMDb ID in Jellyfin, so it can't be matched to Sonarr.")
        if not found:
            raise tool_error(f"{label} isn't in Sonarr. Add it with sonarr_add_series.")
        return found[0], season, episodes

    @tool("read")
    async def sonarr_lookup_series(query: str | None = None, tvdb_id: int | None = None, limit: int = 10) -> list[dict]:
        """Search Sonarr's metadata source for series to add (by title, or exact TVDb ID).

        Args:
            query: Series title.
            tvdb_id: Exact TVDb ID instead of a title search.
            limit: Max results (default 10).
        """
        if not tvdb_id and not (query and query.strip()):
            raise tool_error("Pass a title (query) or tvdb_id.")
        term = f"tvdb:{tvdb_id}" if tvdb_id else query.strip()  # type: ignore[union-attr]
        results = await sonarr.get("/api/v3/series/lookup", params={"term": term}) or []
        out = []
        for s in results[:limit]:
            entry = {"title": s.get("title", ""), "year": s.get("year"), "tvdb_id": s.get("tvdbId"),
                     "status": s.get("status"), "network": s.get("network"),
                     "seasons": len([x for x in s.get("seasons") or [] if x.get("seasonNumber")]),
                     "in_sonarr": bool(s.get("id"))}
            if s.get("overview"):
                entry["overview"] = s["overview"][:200] + ("..." if len(s["overview"]) > 200 else "")
            out.append(entry)
        return out

    @tool("read")
    async def sonarr_list_series(
        filter: Literal["all", "continuing", "ended", "monitored", "unmonitored", "incomplete"] = "all",
        search: str | None = None,
        limit: int = 50,
        start_index: int = 0,
    ) -> dict:
        """List series in Sonarr with episode counts (have/total), status and profile.

        Args:
            filter: all, continuing, ended, monitored, unmonitored, or incomplete (fewer files than episodes).
            search: Only titles containing this text.
            limit: Max results (default 50).
            start_index: Offset for pagination.
        """
        series = await sonarr.get("/api/v3/series") or []
        profiles = await sonarr.profile_names()

        def incomplete(s: dict) -> bool:
            st = s.get("statistics") or {}
            return (st.get("episodeFileCount") or 0) < (st.get("episodeCount") or 0)

        checks = {
            "all": lambda s: True,
            "continuing": lambda s: s.get("status") == "continuing",
            "ended": lambda s: s.get("status") == "ended",
            "monitored": lambda s: s.get("monitored"),
            "unmonitored": lambda s: not s.get("monitored"),
            "incomplete": incomplete,
        }
        selected = [s for s in series if checks[filter](s)]
        if search:
            selected = [s for s in selected if search.lower() in (s.get("title") or "").lower()]
        selected.sort(key=lambda s: (s.get("sortTitle") or s.get("title") or "").lower())
        return {"total_count": len(selected),
                "series": [summarize_series(s, profiles) for s in selected[start_index:start_index + limit]]}

    @tool("read")
    async def sonarr_get_series(
        series_id: int | None = None, jellyfin_item_id: str | None = None, tvdb_id: int | None = None
    ) -> dict:
        """Sonarr's view of a series: profile, path, type, and each season's monitoring and episode counts.

        Args:
            series_id: Sonarr series ID.
            jellyfin_item_id: Or a Jellyfin series/season/episode ID.
            tvdb_id: Or a TVDb ID.
        """
        series, _, _ = await resolve(series_id, jellyfin_item_id, tvdb_id)
        out = summarize_series(series, await sonarr.profile_names())
        for key, label in (("path", "path"), ("seriesType", "series_type"), ("network", "network"),
                           ("seasonFolder", "season_folders")):
            if series.get(key) is not None:
                out[label] = series[key]
        out["seasons"] = [
            {"season": s.get("seasonNumber"), "monitored": bool(s.get("monitored")),
             "episodes": f"{(s.get('statistics') or {}).get('episodeFileCount', 0)}/"
                         f"{(s.get('statistics') or {}).get('episodeCount', 0)}"}
            for s in series.get("seasons") or []
        ]
        return out

    @tool("read")
    async def sonarr_missing_episodes(
        series_id: int | None = None,
        jellyfin_item_id: str | None = None,
        tvdb_id: int | None = None,
        limit: int = 50,
    ) -> dict:
        """Monitored episodes that have aired but have no file — for one series, or across Sonarr.

        Args:
            series_id: Sonarr series ID (omit all three for every series).
            jellyfin_item_id: Or a Jellyfin series/season ID (a season limits it to that season).
            tvdb_id: Or a TVDb ID.
            limit: Max episodes (default 50).
        """
        if not any(v not in (None, "") for v in (series_id, jellyfin_item_id, tvdb_id)):
            data = await sonarr.get("/api/v3/wanted/missing", params={
                "page": 1, "pageSize": limit, "monitored": True, "includeSeries": True,
                "sortKey": "airDateUtc", "sortDirection": "descending"}) or {}
            return {"total_count": data.get("totalRecords", 0),
                    "episodes": [_summarize_episode(e) for e in data.get("records", [])]}
        series, season, _ = await resolve(series_id, jellyfin_item_id, tvdb_id)
        params: dict[str, Any] = {"seriesId": series["id"]}
        if season is not None:
            params["seasonNumber"] = season
        episodes = await sonarr.get("/api/v3/episode", params=params) or []
        now = dt.datetime.now(dt.timezone.utc)
        missing = [e for e in episodes if e.get("monitored") and not e.get("hasFile") and _aired(e, now)]
        missing.sort(key=lambda e: (e.get("seasonNumber") or 0, e.get("episodeNumber") or 0))
        return {"series": series.get("title"), "total_count": len(missing),
                "episodes": [_summarize_episode(e) for e in missing[:limit]]}

    @tool("read")
    async def sonarr_activity(include: str = "queue,calendar", days: int = 7) -> dict:
        """What Sonarr is doing: the download queue (progress, ETA, problems) and episodes airing soon.

        Args:
            include: Comma-separated: "queue", "calendar", or both (default).
            days: How many days ahead the calendar looks (default 7).
        """
        sections = split_csv(include) or ["queue", "calendar"]
        result: dict[str, Any] = {}
        if "queue" in sections:
            data = await sonarr.get("/api/v3/queue", params={
                "page": 1, "pageSize": 50, "includeSeries": True, "includeEpisode": True}) or {}
            items = []
            for q in data.get("records", []):
                entry = summarize_queue_entry(q)
                if q.get("series"):
                    entry["series"] = q["series"].get("title")
                if q.get("episode"):
                    entry["episode"] = f"S{q['episode'].get('seasonNumber', 0):02d}E{q['episode'].get('episodeNumber', 0):02d}"
                items.append(entry)
            result["queue"] = {"total_count": data.get("totalRecords", 0), "items": items}
        if "calendar" in sections:
            today = dt.date.today()
            episodes = await sonarr.get("/api/v3/calendar", params={
                "start": today.isoformat(), "end": (today + dt.timedelta(days=days)).isoformat(),
                "includeSeries": True}) or []
            result["calendar"] = [_summarize_episode(e) for e in episodes]
        return result

    @tool("read")
    async def sonarr_options() -> dict:
        """Sonarr's quality profiles, root folders (with free space) and tags — the choices for adding series."""
        return await sonarr.options()

    # With Seerr configured, adding goes through seerr_request; this direct add is admin-only.
    @tool("admin" if seerr_configured else "write")
    @_seerr_note(seerr_configured)
    async def sonarr_add_series(
        tvdb_id: int,
        quality_profile: str | None = None,
        root_folder: str | None = None,
        monitor: Monitor = "all",
        search_missing: bool = True,
        season_folder: bool = True,
        series_type: Literal["standard", "daily", "anime"] = "standard",
    ) -> dict:
        """Add a series to Sonarr so its episodes get downloaded (find tvdb_id with sonarr_lookup_series).

        Args:
            tvdb_id: TVDb ID of the series.
            quality_profile: Profile name or ID (see sonarr_options); optional if there's only one.
            root_folder: Root folder path; optional if there's only one.
            monitor: Which episodes to monitor: all (default), future, missing, existing,
                     firstSeason, lastSeason, latestSeason, pilot, recent, or none.
            search_missing: Search for missing monitored episodes right away (default True).
            season_folder: Put each season in its own folder (default True).
            series_type: standard (default), daily, or anime.
        """
        if await sonarr.get("/api/v3/series", params={"tvdbId": tvdb_id}):
            raise tool_error(f"TVDb {tvdb_id} is already in Sonarr. Use sonarr_get_series or sonarr_update_series.")
        results = await sonarr.get("/api/v3/series/lookup", params={"term": f"tvdb:{tvdb_id}"}) or []
        lookup = next((s for s in results if s.get("tvdbId") == tvdb_id), None)
        if not lookup:
            raise tool_error(f"Sonarr couldn't find TVDb {tvdb_id}.")
        profile = await sonarr.pick_profile(quality_profile)
        folder = await sonarr.pick_root_folder(root_folder)
        body = {k: v for k, v in lookup.items() if k != "id"}
        body.update(
            qualityProfileId=profile["id"],
            rootFolderPath=folder["path"],
            monitored=monitor != "none",
            seasonFolder=season_folder,
            seriesType=series_type,
            addOptions={"monitor": monitor, "searchForMissingEpisodes": search_missing,
                        "searchForCutoffUnmetEpisodes": False},
        )
        added = await sonarr.post("/api/v3/series", json=body)
        return {"added": summarize_series(added or body, {profile["id"]: profile.get("name", "")}),
                "path": (added or {}).get("path"), "monitor": monitor, "searching": search_missing}

    @tool("write")
    async def sonarr_search(
        series_id: int | None = None,
        jellyfin_item_id: str | None = None,
        tvdb_id: int | None = None,
        season_number: int | None = None,
        episode_numbers: str | None = None,
    ) -> dict:
        """Tell Sonarr to search now: a whole series, one season, or specific episodes.

        A Jellyfin episode ID searches just that episode; a Jellyfin season ID, that season.

        Args:
            series_id: Sonarr series ID (or pass jellyfin_item_id / tvdb_id).
            jellyfin_item_id: Jellyfin series, season or episode ID.
            tvdb_id: TVDb ID.
            season_number: Limit to this season.
            episode_numbers: Comma-separated episode numbers within season_number, e.g. "3,4".
        """
        series, season, episodes = await resolve(series_id, jellyfin_item_id, tvdb_id)
        season = season_number if season_number is not None else season
        wanted = [int(n) for n in split_csv(episode_numbers)] if episode_numbers else episodes
        if wanted:
            if season is None:
                raise tool_error("episode_numbers needs season_number.")
            listing = await sonarr.get("/api/v3/episode", params={"seriesId": series["id"], "seasonNumber": season}) or []
            ids = [e["id"] for e in listing if e.get("episodeNumber") in wanted]
            if not ids:
                raise tool_error(f"Sonarr has no S{season:02d} episode(s) {wanted} for {series.get('title')}.")
            job = await sonarr.command("EpisodeSearch", episodeIds=ids)
            return job | {"series": series.get("title"), "season": season, "episodes": wanted}
        if season is not None:
            job = await sonarr.command("SeasonSearch", seriesId=series["id"], seasonNumber=season)
            return job | {"series": series.get("title"), "season": season}
        return await sonarr.command("SeriesSearch", seriesId=series["id"]) | {"series": series.get("title")}

    @tool("write", idempotent=True)
    async def sonarr_update_series(
        series_id: int | None = None,
        jellyfin_item_id: str | None = None,
        tvdb_id: int | None = None,
        quality_profile: str | None = None,
        monitored: bool | None = None,
        monitor_seasons: str | None = None,
        unmonitor_seasons: str | None = None,
    ) -> dict:
        """Change a series' quality profile or monitoring, overall or per season.

        Args:
            series_id: Sonarr series ID (or pass jellyfin_item_id / tvdb_id).
            jellyfin_item_id: Jellyfin series/season/episode ID.
            tvdb_id: TVDb ID.
            quality_profile: New profile name or ID.
            monitored: Monitor the series (True) or stop (False).
            monitor_seasons: Comma-separated season numbers to start monitoring, e.g. "3,4".
            unmonitor_seasons: Comma-separated season numbers to stop monitoring.
        """
        if all(v is None for v in (quality_profile, monitored, monitor_seasons, unmonitor_seasons)):
            raise tool_error("Nothing to change: pass quality_profile, monitored, monitor_seasons or unmonitor_seasons.")
        series, _, _ = await resolve(series_id, jellyfin_item_id, tvdb_id)
        changes: dict[str, Any] = {}
        if quality_profile is not None:
            profile = await sonarr.pick_profile(quality_profile)
            series["qualityProfileId"] = profile["id"]
            changes["quality_profile"] = profile.get("name")
        if monitored is not None:
            series["monitored"] = monitored
            changes["monitored"] = monitored
        on = {int(n) for n in split_csv(monitor_seasons)}
        off = {int(n) for n in split_csv(unmonitor_seasons)}
        if on & off:
            raise tool_error(f"Season(s) {sorted(on & off)} are in both monitor_seasons and unmonitor_seasons.")
        known = {s.get("seasonNumber") for s in series.get("seasons") or []}
        if unknown := sorted((on | off) - known):
            raise tool_error(f"{series.get('title')} has no season(s) {unknown} in Sonarr.")
        for s in series.get("seasons") or []:
            if s.get("seasonNumber") in on:
                s["monitored"] = True
            elif s.get("seasonNumber") in off:
                s["monitored"] = False
        if on:
            changes["monitor_seasons"] = sorted(on)
        if off:
            changes["unmonitor_seasons"] = sorted(off)
        await sonarr.put(f"/api/v3/series/{series['id']}", json=series)
        return {"series": series.get("title"), "id": series["id"], "changed": changes}

    @tool("admin", destructive=True, idempotent=True)
    async def sonarr_rename_series(
        series_id: int | None = None,
        jellyfin_item_id: str | None = None,
        tvdb_id: int | None = None,
        season_number: int | None = None,
        dry_run: bool = True,
    ) -> dict:
        """Rename a series' episode files to Sonarr's naming format, through Sonarr, so Sonarr keeps
        tracking them. Use this instead of rename_item_files for episodes Sonarr manages.

        DRY RUN BY DEFAULT: shows Sonarr's proposed renames. Call again with dry_run=False to apply.

        Args:
            series_id: Sonarr series ID (or pass jellyfin_item_id / tvdb_id).
            jellyfin_item_id: Jellyfin series/season/episode ID (a season limits it to that season).
            tvdb_id: TVDb ID.
            season_number: Limit to this season.
            dry_run: True (default) only previews; False renames.
        """
        series, season, _ = await resolve(series_id, jellyfin_item_id, tvdb_id)
        season = season_number if season_number is not None else season
        params: dict[str, Any] = {"seriesId": series["id"]}
        if season is not None:
            params["seasonNumber"] = season
        proposals = await sonarr.get("/api/v3/rename", params=params) or []
        result: dict[str, Any] = {
            "series": series.get("title"),
            "renames": [{"from": p.get("existingPath"), "to": p.get("newPath")} for p in proposals],
        }
        if not proposals:
            result["note"] = "Already named per Sonarr's naming settings; nothing to do."
            return result
        if dry_run:
            result.update(dry_run=True, next="Call again with dry_run=False to rename through Sonarr.")
            return result
        result["rename"] = await sonarr.command(
            "RenameFiles", seriesId=series["id"], files=[p["episodeFileId"] for p in proposals])
        result["note"] = "Sonarr renames in the background. If Jellyfin doesn't update, run scan_library."
        return result

    @tool("admin", destructive=True, idempotent=True)
    async def sonarr_delete_series(
        series_id: int | None = None,
        jellyfin_item_id: str | None = None,
        tvdb_id: int | None = None,
        delete_files: bool = False,
        add_exclusion: bool = False,
        dry_run: bool = True,
    ) -> dict:
        """Remove a series from Sonarr, optionally deleting its files.

        DRY RUN BY DEFAULT. With delete_files=True, Sonarr deletes the files (into its Recycle
        Bin if one is set under Settings > Media Management; otherwise permanently).

        Args:
            series_id: Sonarr series ID (or pass jellyfin_item_id / tvdb_id).
            jellyfin_item_id: Jellyfin series ID.
            tvdb_id: TVDb ID.
            delete_files: Also delete all its episode files (default False: files stay on disk).
            add_exclusion: Stop import lists from re-adding it (default False).
            dry_run: True (default) only previews; False deletes.
        """
        series, _, _ = await resolve(series_id, jellyfin_item_id, tvdb_id)
        stats = series.get("statistics") or {}
        result: dict[str, Any] = {
            "series": series.get("title"), "id": series["id"], "path": series.get("path"),
            "delete_files": delete_files, "add_exclusion": add_exclusion,
        }
        if delete_files:
            result["episode_files"] = stats.get("episodeFileCount", 0)
            result["size_gb"] = round((stats.get("sizeOnDisk") or 0) / 1e9, 1)
        if dry_run:
            result.update(dry_run=True, next="Call again with dry_run=False to remove it from Sonarr.")
            return result
        await sonarr.delete(f"/api/v3/series/{series['id']}",
                            params={"deleteFiles": delete_files, "addImportListExclusion": add_exclusion})
        result["deleted"] = True
        return result

    @tool("admin", destructive=True)
    async def sonarr_remove_from_queue(
        queue_ids: str,
        remove_from_client: bool = False,
        blocklist: bool = False,
        skip_redownload: bool = False,
        dry_run: bool = True,
    ) -> dict:
        """Remove stuck or unwanted entries from Sonarr's download queue (IDs from sonarr_activity).

        DRY RUN BY DEFAULT: shows the entries and exactly what removing them would do.

        Args:
            queue_ids: Comma-separated queue entry IDs.
            remove_from_client: Also delete the download and its data from the download client
                                (default False: it stays there, e.g. to keep seeding).
            blocklist: Blocklist the release so Sonarr won't grab it again (default False).
            skip_redownload: With blocklist, don't search for a replacement (default False).
            dry_run: True (default) only previews; False removes.
        """
        ids = _int_list(queue_ids, "queue_ids")
        entries = await sonarr.queue_entries_by_id(ids, includeSeries=True, includeEpisode=True)

        def describe(q: dict) -> dict:
            entry = summarize_queue_entry(q)
            if q.get("series"):
                entry["series"] = q["series"].get("title")
            if q.get("episode"):
                entry["episode"] = f"S{q['episode'].get('seasonNumber', 0):02d}E{q['episode'].get('episodeNumber', 0):02d}"
            return entry

        result: dict[str, Any] = {
            "entries": [describe(q) for q in entries],
            "effects": removal_effects(remove_from_client, blocklist, skip_redownload),
        }
        if dry_run:
            result.update(dry_run=True, next="Call again with dry_run=False to remove them.")
            return result
        await sonarr.remove_from_queue(ids, remove_from_client, blocklist, skip_redownload)
        result["removed"] = ids
        return result

    @tool("admin", destructive=True)
    async def sonarr_manual_import(
        queue_id: int | None = None,
        download_id: str | None = None,
        folder: str | None = None,
        series_id: int | None = None,
        jellyfin_item_id: str | None = None,
        season_number: int | None = None,
        files: str | None = None,
        import_mode: Literal["auto", "move", "copy"] = "auto",
        force: bool = False,
        dry_run: bool = True,
    ) -> dict:
        """Manually import a finished download Sonarr couldn't import on its own (state importBlocked
        or importPending in sonarr_activity) — e.g. a season pack matched to the wrong series.

        DRY RUN BY DEFAULT: shows Sonarr's import preview — each file, the series and episodes it
        matched, and any rejections. Files with a permanent rejection (e.g. "not an upgrade", which
        would replace an existing file) are skipped unless force=True. Files Sonarr can't match to
        episodes are skipped; passing series_id (and season_number) makes Sonarr re-match them.

        Args:
            queue_id: Queue entry ID from sonarr_activity (or pass download_id or folder).
            download_id: The download client's ID for the download.
            folder: A folder path as Sonarr sees it.
            series_id: Match the files against this Sonarr series instead of Sonarr's guess.
            jellyfin_item_id: Or a Jellyfin series/season ID (a season also sets season_number).
            season_number: With a series, match against this season.
            files: Only files whose path contains one of these comma-separated fragments.
            import_mode: auto (default: Sonarr decides move or copy/hardlink), move, or copy.
            force: Also import files with permanent rejections (default False).
            dry_run: True (default) only previews; False imports.
        """
        if sum(v not in (None, "") for v in (queue_id, download_id, folder)) != 1:
            raise tool_error("Pass exactly one of queue_id, download_id or folder.")
        params: dict[str, Any] = {"filterExistingFiles": True}
        if folder:
            params["folder"] = folder
        else:
            params["downloadId"] = download_id or await sonarr.download_id_for(queue_id)  # type: ignore[arg-type]
        if series_id or jellyfin_item_id:
            series, season, _ = await resolve(series_id, jellyfin_item_id, None)
            params["seriesId"] = series["id"]
            season = season_number if season_number is not None else season
            if season is not None:
                params["seasonNumber"] = season
        elif season_number is not None:
            raise tool_error("season_number needs series_id or jellyfin_item_id.")
        candidates = filter_candidates(await sonarr.get("/api/v3/manualimport", params=params) or [], files)
        importable, skipped = [], []
        for c in candidates:
            if not (c.get("series") or {}).get("id") or not c.get("episodes"):
                skipped.append(_sonarr_candidate(c) | {
                    "skipped": "not matched to a series and episodes; pass series_id (and season_number)"})
            elif has_permanent_rejection(c) and not force:
                skipped.append(_sonarr_candidate(c) | {"skipped": "permanent rejection; pass force=True to import anyway"})
            else:
                importable.append(c)
        result: dict[str, Any] = {"import": [_sonarr_candidate(c) for c in importable], "skipped": skipped,
                                  "import_mode": import_mode}
        if not candidates:
            result["note"] = "Sonarr found no files to import there (they may already be imported)."
            return result
        if dry_run or not importable:
            if importable:
                result.update(dry_run=True, next="Call again with dry_run=False to import the files listed under 'import'.")
            return result
        result["command"] = await sonarr.command("ManualImport", importMode=import_mode, files=[
            {"path": c["path"], "folderName": c.get("folderName"), "seriesId": c["series"]["id"],
             "episodeIds": [e["id"] for e in c["episodes"]], "quality": c.get("quality"),
             "languages": c.get("languages") or [], "releaseGroup": c.get("releaseGroup"),
             "indexerFlags": c.get("indexerFlags") or 0, "releaseType": c.get("releaseType"),
             "downloadId": c.get("downloadId")}
            for c in importable
        ])
        result["note"] = "Sonarr imports in the background; the queue entry clears when it finishes (see sonarr_activity)."
        return result
