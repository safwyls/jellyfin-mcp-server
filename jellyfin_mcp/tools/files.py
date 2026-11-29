"""File tools (admin mode only): inspect files, rename to Jellyfin's naming, trash duplicates,
restore from trash, and merge/split versions.

Needs Jellyfin's library folders mounted into this container read-write, at the same paths
Jellyfin uses or mapped with JELLYFIN_MCP_PATH_MAP. Every change is a dry run unless
dry_run=False, stays inside the library folders, never overwrites, and removed files go to a
.jellyfin-mcp-trash folder in the same library so they can be restored.
"""

from __future__ import annotations

import contextlib
import logging
import os
import posixpath
import re
from collections.abc import Iterator
from typing import Any, Literal

import httpx
from fastmcp.exceptions import ToolError

from ..arr import ArrClient
from ..client import JellyfinClient, auth_header, tool_error
from ..config import Settings
from ..files import (
    FileToolError,
    LibraryRoot,
    PathMapper,
    Plan,
    apply_plan,
    check_plan,
    commit_trash,
    companion_files,
    find_root,
    finish_restore,
    is_video,
    list_trash_entries,
    other_videos,
    plan_rename,
    plan_restore,
    plan_trash,
)
from ..registry import ToolRegistrar
from ..summarize import split_csv, summarize_user_data

log = logging.getLogger("jellyfin_mcp")

FILE_TYPES = ("Movie", "Episode")
# Library types that hold Jellyfin's own data (e.g. /config/data/collections), not media files.
NON_MEDIA_LIBRARY_TYPES = {"boxsets", "playlists"}
_ITEM_FIELDS = "Path,MediaSources,ProviderIds"
_MOUNT_HINT = (
    "Mount Jellyfin's media folders into this container read-write at the same paths "
    "Jellyfin uses (or set JELLYFIN_MCP_PATH_MAP), and make sure the container user can write them."
)


@contextlib.contextmanager
def _file_errors() -> Iterator[None]:
    try:
        yield
    except FileToolError as e:
        raise tool_error(str(e)) from e


def suggested_name(item: dict, include_provider_id: bool = False) -> str:
    """Jellyfin's recommended base name: 'Title (Year)' for movies, 'Series S01E02 - Title' for episodes."""
    if item.get("Type") == "Movie":
        name = (item.get("Name") or "").strip()
        year = item.get("ProductionYear")
        base = f"{name} ({year})" if year else name
        if include_provider_id:
            ids = item.get("ProviderIds") or {}
            if ids.get("Imdb"):
                base += f" [imdbid-{ids['Imdb']}]"
            elif ids.get("Tmdb"):
                base += f" [tmdbid-{ids['Tmdb']}]"
        return base
    if item.get("Type") == "Episode":
        series, season, episode = item.get("SeriesName"), item.get("ParentIndexNumber"), item.get("IndexNumber")
        if not series or season is None or episode is None:
            raise tool_error("This episode has no series name, season or episode number; pass new_name explicitly.")
        base = f"{series} S{season:02d}E{episode:02d}"
        if (end := item.get("IndexNumberEnd")) and end != episode:
            base += f"-E{end:02d}"
        title = (item.get("Name") or "").strip()
        if title and not re.fullmatch(r"(?i)episode\s*\d+", title):
            base += f" - {title}"
        return base
    raise tool_error(f"Can't suggest a file name for a {item.get('Type')}.")


def register(
    tool: ToolRegistrar,
    jf: JellyfinClient,
    radarr: ArrClient | None = None,
    sonarr: ArrClient | None = None,
) -> None:
    mapper = PathMapper(jf.settings.path_map)

    async def arr_owner(item: dict, local: str) -> tuple[str, str] | None:
        """If Radarr/Sonarr tracks this exact file, return (owner description, tool to use instead).

        Renaming or trashing a file behind Radarr's or Sonarr's back leaves them reporting it as
        missing, so the file tools defer to them. Matching is by the file's name, because the
        apps may mount the media at different paths than Jellyfin. Fails closed: if a configured
        app can't be reached, the caller is refused rather than risking it.
        """
        name = os.path.basename(local)

        def same_file(relative_path: str | None) -> bool:
            return bool(relative_path) and posixpath.basename(relative_path.replace("\\", "/")) == name

        try:
            if item.get("Type") == "Movie" and radarr:
                ids = item.get("ProviderIds") or {}
                if ids.get("Tmdb"):
                    movies = await radarr.get("/api/v3/movie", params={"tmdbId": ids["Tmdb"]}) or []
                elif ids.get("Imdb"):
                    movies = [m for m in await radarr.get("/api/v3/movie") or [] if m.get("imdbId") == ids["Imdb"]]
                else:
                    movies = []
                for m in movies:
                    if same_file((m.get("movieFile") or {}).get("relativePath")):
                        return f"Radarr (movie {m['id']}, '{m.get('title')}')", "radarr_rename_movie"
            if item.get("Type") == "Episode" and sonarr and item.get("SeriesId"):
                series_ids = (await jf.get_item(item["SeriesId"], fields="ProviderIds")).get("ProviderIds") or {}
                series = []
                if series_ids.get("Tvdb"):
                    series = await sonarr.get("/api/v3/series", params={"tvdbId": series_ids["Tvdb"]}) or []
                for s in series:
                    files = await sonarr.get("/api/v3/episodefile", params={"seriesId": s["id"]}) or []
                    if any(same_file(f.get("relativePath")) for f in files):
                        return f"Sonarr (series {s['id']}, '{s.get('title')}')", "sonarr_rename_series"
        except ToolError as e:
            raise tool_error(
                f"Couldn't check whether Radarr/Sonarr manages this file ({e}). Refusing to change it; "
                "fix that connection and try again."
            ) from e
        return None

    async def roots() -> list[LibraryRoot]:
        folders = await jf.get("/Library/VirtualFolders") or []
        found = []
        for folder in folders:
            if (folder.get("CollectionType") or "").lower() in NON_MEDIA_LIBRARY_TYPES:
                continue
            for location in folder.get("Locations") or []:
                local = mapper.to_local(location)
                if os.path.isdir(local):
                    found.append(LibraryRoot(folder.get("Name", ""), location, os.path.realpath(local)))
        if not found:
            raise tool_error(f"None of Jellyfin's library folders are visible in this container. {_MOUNT_HINT}")
        return found

    async def file_item(item_id: str, purpose: str) -> tuple[dict, str, LibraryRoot]:
        """Fetch a Movie/Episode backed by exactly one file that is visible and inside a library."""
        item = await jf.get_item(item_id, fields=_ITEM_FIELDS)
        if item.get("Type") not in FILE_TYPES:
            raise tool_error(f"{purpose} works on movies and episodes; {item_id} is a {item.get('Type')}.")
        sources = {s.get("Path") for s in item.get("MediaSources") or [] if s.get("Path")}
        if len(sources) > 1:
            raise tool_error(
                f"'{item.get('Name')}' has {len(sources)} versions merged into one item. "
                "Split them first with manage_versions(action='split'), then handle each file."
            )
        if not item.get("Path"):
            raise tool_error(f"Jellyfin reports no file path for '{item.get('Name')}'.")
        local = mapper.to_local(item["Path"])
        if os.path.isdir(local):
            raise tool_error(f"'{item.get('Name')}' is a disc folder (e.g. VIDEO_TS), which these tools don't handle.")
        if not os.path.isfile(local):
            raise tool_error(f"{local} (Jellyfin path {item['Path']}) isn't visible here. {_MOUNT_HINT}")
        with _file_errors():
            root = find_root(local, await roots())
        return item, local, root

    async def notify(updates: list[tuple[str, str]]) -> str:
        """Tell Jellyfin which paths changed so it updates without a full scan."""
        body = {"Updates": [{"Path": mapper.to_jellyfin(p), "UpdateType": kind} for p, kind in updates]}
        try:
            await jf.post("/Library/Media/Updated", json=body)
            return "Jellyfin was notified and will pick up the change shortly."
        except ToolError as e:
            return f"Couldn't notify Jellyfin ({e}). Run scan_library for this library to pick up the change."

    def moves_out(plan: Plan) -> list[dict]:
        return [{"from": m.src, "to": m.dst} | ({"kind": "folder"} if m.kind == "folder" else {}) for m in plan.moves]

    @tool("admin", read_only=True)
    async def list_item_files(item_id: str) -> dict:
        """Show the files behind an item: its path in Jellyfin and in this container, the folder's
        contents (main video, companion subtitles/nfo/images/extras, other videos), merged versions,
        and the name Jellyfin's naming guide suggests.

        Args:
            item_id: A movie, episode, series or other item ID.
        """
        item = await jf.get_item(item_id, fields=_ITEM_FIELDS)
        result: dict[str, Any] = {"id": item_id, "name": item.get("Name", ""), "type": item.get("Type", "")}
        if not item.get("Path"):
            result["note"] = "Jellyfin reports no file path for this item."
            return result
        local = mapper.to_local(item["Path"])
        result.update(jellyfin_path=item["Path"], local_path=local, visible=os.path.exists(local))
        versions = [s.get("Path") for s in item.get("MediaSources") or [] if s.get("Path")]
        if len(set(versions)) > 1:
            result["versions"] = versions
        if item.get("Type") in FILE_TYPES:
            with contextlib.suppress(ToolError):
                result["suggested_name"] = suggested_name(item)
        if not result["visible"]:
            result["hint"] = _MOUNT_HINT
            return result
        with _file_errors():
            root = find_root(local, await roots())
        result["library"] = root.library
        folder = local if os.path.isdir(local) else os.path.dirname(local)
        main = None if os.path.isdir(local) else os.path.basename(local)
        companions = companion_files(folder, os.path.splitext(main)[0], main) if main else []
        others = other_videos(folder, main, companions) if main else []
        files = []
        for entry in sorted(os.listdir(folder))[:200]:
            path = os.path.join(folder, entry)
            kind = ("main" if entry == main else "companion" if entry in companions
                    else "other_video" if entry in others else "folder" if os.path.isdir(path)
                    else "video" if is_video(entry) else "other")
            files.append({"name": entry, "kind": kind} | ({"size_bytes": os.path.getsize(path)} if os.path.isfile(path) else {}))
        result.update(folder=folder, files=files)
        if others:
            result["note"] = "This folder also holds other videos; a rename moves this movie into its own folder."
        return result

    @tool("admin", destructive=True, idempotent=True)
    async def rename_item_files(
        item_id: str,
        new_name: str | None = None,
        include_provider_id: bool = False,
        dry_run: bool = True,
    ) -> dict:
        """Rename a movie's or episode's file (plus its subtitles, .nfo, images and extras) to a clean
        name — by default Jellyfin's convention from its metadata. A movie's own folder is renamed
        too; a movie sharing a folder with other videos is moved into its own folder.

        DRY RUN BY DEFAULT: returns the planned moves. Call again with dry_run=False to apply.
        Jellyfin may treat renamed files as new items, so watch state and favorites can reset;
        the result includes the old watch state so it can be re-applied with set_user_data.

        Args:
            item_id: Movie or episode ID.
            new_name: Base name without extension, e.g. "Alien (1979)". Defaults to
                      "Title (Year)" for movies and "Series S01E02 - Title" for episodes.
            include_provider_id: For movies, add "[imdbid-…]"/"[tmdbid-…]" so Jellyfin
                                 always identifies it correctly.
            dry_run: True (default) only shows the plan; False renames the files.
        """
        item, local, root = await file_item(item_id, "Renaming")
        if owner := await arr_owner(item, local):
            raise tool_error(
                f"{owner[0]} manages this file. Rename it with {owner[1]} instead, so it keeps tracking the file."
            )
        target = new_name if new_name is not None else suggested_name(item, include_provider_id)
        with _file_errors():
            plan = plan_rename(local, target, item["Type"], root)
            check_plan(plan, root)
        result: dict[str, Any] = {"item": item.get("Name"), "new_name": target, "moves": moves_out(plan)}
        if plan.notes:
            result["notes"] = plan.notes
        if not plan.moves:
            result["note"] = "The files already have this name; nothing to do."
            return result
        if user_data := summarize_user_data(item.get("UserData")):
            result["watch_state_before"] = user_data
        if dry_run:
            result["dry_run"] = True
            result["next"] = "Review the moves, then call again with dry_run=False to apply them."
            return result

        with _file_errors():
            apply_plan(plan)
        folder_moves = [m for m in plan.moves if m.kind == "folder"]
        if folder_moves:
            updates = [(m.src, "Deleted") for m in folder_moves] + [(m.dst, "Created") for m in folder_moves]
        else:
            updates = [(m.src, "Deleted") for m in plan.moves]
            updates += [(d, "Created") for d in plan.make_dirs] or [(m.dst, "Created") for m in plan.moves]
        result["applied"] = True
        result["jellyfin"] = await notify(updates)
        if "watch_state_before" in result:
            result["next"] = "After Jellyfin rescans, re-apply watch_state_before with set_user_data if it reset."
        return result

    @tool("admin", destructive=True)
    async def trash_duplicate(item_id: str, duplicate_of: str, dry_run: bool = True) -> dict:
        """Move a duplicate movie or episode file into the library's trash folder, keeping the other copy.

        Refuses unless the two items really are duplicates (same IMDb/TMDb/TVDb ID, or same
        title and year / same series, season and episode) and the kept copy's file is present.
        Takes the item's companion files (subtitles, .nfo, images) with it, or its whole folder
        if the folder holds no other video. Restore with restore_from_trash.

        DRY RUN BY DEFAULT: returns what would be trashed. Call again with dry_run=False to apply.

        Args:
            item_id: The copy to remove.
            duplicate_of: The copy to keep (must be a duplicate of item_id).
            dry_run: True (default) only shows the plan; False moves the files to the trash.
        """
        if item_id == duplicate_of:
            raise tool_error("item_id and duplicate_of are the same item.")
        item, local, root = await file_item(item_id, "Trashing")
        keep, keep_local, _keep_root = await file_item(duplicate_of, "The kept copy")
        if item["Type"] != keep["Type"]:
            raise tool_error(f"Can't compare a {item['Type']} with a {keep['Type']}.")
        reason = _duplicate_reason(item, keep)
        if not reason:
            raise tool_error(
                f"'{item.get('Name')}' and '{keep.get('Name')}' don't look like duplicates (no shared "
                "provider ID, and different title/year or episode). Refusing to trash it."
            )
        if os.path.normcase(os.path.realpath(local)) == os.path.normcase(os.path.realpath(keep_local)):
            raise tool_error("Both items point at the same file; there is no separate copy to remove.")
        if owner := await arr_owner(item, local):
            raise tool_error(
                f"{owner[0]} tracks this copy as its file, so trashing it would leave it reporting the file "
                "missing. Trash the other copy instead (swap item_id and duplicate_of), or remove it in "
                "Radarr/Sonarr."
            )

        directory, main = os.path.split(local)
        companions = companion_files(directory, os.path.splitext(main)[0], main)
        own_folder = (
            item["Type"] == "Movie"
            and os.path.normcase(os.path.realpath(directory)) != os.path.normcase(root.local_path)
            and not other_videos(directory, main, companions)
            and not _is_inside(keep_local, directory)
        )
        paths = [directory] if own_folder else [os.path.join(directory, f) for f in (main, *companions)]
        info = {
            "item": {"id": item_id, "name": item.get("Name"), "type": item["Type"], "year": item.get("ProductionYear")},
            "kept": {"id": duplicate_of, "name": keep.get("Name"), "path": keep_local},
            "reason": reason,
        }
        with _file_errors():
            trash_id, plan, manifest = plan_trash(paths, root, info)
            check_plan(plan, root)
        result: dict[str, Any] = {
            "duplicate_because": reason,
            "keeping": keep_local,
            "trashing": paths,
            "trash_folder": os.path.dirname(os.path.dirname(plan.moves[0].dst)),
        }
        if dry_run:
            result["dry_run"] = True
            result["next"] = "Review the paths, then call again with dry_run=False to move them to the trash."
            return result
        with _file_errors():
            commit_trash(root, trash_id, plan, manifest)
        result.update(applied=True, trash_id=trash_id, jellyfin=await notify([(p, "Deleted") for p in paths]))
        result["restore"] = f"restore_from_trash(trash_id='{trash_id}') puts it back."
        return result

    @tool("admin", read_only=True)
    async def list_trash() -> list[dict]:
        """List what's in the libraries' .jellyfin-mcp-trash folders, newest first, with sizes.
        Empty a trash folder by hand once you're sure; restore entries with restore_from_trash."""
        with _file_errors():
            entries = list_trash_entries(await roots())
        return [
            {
                "trash_id": e.get("id"),
                "created": e.get("created"),
                "library": e.get("library"),
                "item": e.get("item"),
                "kept": e.get("kept"),
                "files": [x.get("original") for x in e.get("entries", [])],
                "size_bytes": e.get("size_bytes"),
            }
            for e in entries
        ]

    @tool("admin")
    async def restore_from_trash(trash_id: str) -> dict:
        """Move a trashed item's files back to where they were, then tell Jellyfin.

        Args:
            trash_id: ID from list_trash (or from trash_duplicate's result).
        """
        with _file_errors():
            manifest = next((e for e in list_trash_entries(await roots()) if e.get("id") == trash_id), None)
            if manifest is None:
                raise tool_error(f"No trash entry '{trash_id}'. See list_trash.")
            plan = plan_restore(manifest)
            apply_plan(plan)
            finish_restore(manifest)
        originals = [e["original"] for e in manifest["entries"]]
        return {"restored": originals, "jellyfin": await notify([(p, "Created") for p in originals])}

    @tool("admin", idempotent=True)
    async def manage_versions(action: Literal["merge", "split"], item_ids: str) -> str:
        """Merge duplicate movies into one item with several versions (no files change), or split
        a merged item back into separate items. Merging is often the better fix when you want to
        keep both copies, e.g. 1080p and 4K.

        Args:
            action: "merge" (needs 2+ movie IDs) or "split" (one merged item's ID).
            item_ids: Comma-separated item IDs.
        """
        ids = split_csv(item_ids)
        if action == "merge":
            if len(ids) < 2:
                raise tool_error("Merging needs at least two movie IDs.")
            items = [await jf.get_item(i) for i in ids]
            if wrong := [f"{i.get('Name')} ({i.get('Type')})" for i in items if i.get("Type") != "Movie"]:
                raise tool_error(f"Only movies can be merged into versions; not: {', '.join(wrong)}.")
            await jf.post("/Videos/MergeVersions", params={"ids": ",".join(ids)})
            return f"Merged {len(ids)} items into one with {len(ids)} versions: {', '.join(i.get('Name', '') for i in items)}."
        if len(ids) != 1:
            raise tool_error("Splitting takes exactly one merged item's ID.")
        item = await jf.get_item(ids[0])
        await jf.delete(f"/Videos/{ids[0]}/AlternateSources")
        return f"Split '{item.get('Name')}' back into separate items."


def _is_inside(path: str, directory: str) -> bool:
    p, d = os.path.normcase(os.path.realpath(path)), os.path.normcase(os.path.realpath(directory))
    return p.startswith(d.rstrip(os.sep) + os.sep)


def _norm_title(name: str | None) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (name or "").lower()).strip()


def _duplicate_reason(a: dict, b: dict) -> str | None:
    ids_a = {k: str(v) for k, v in (a.get("ProviderIds") or {}).items() if v and k in ("Imdb", "Tmdb", "Tvdb")}
    ids_b = {k: str(v) for k, v in (b.get("ProviderIds") or {}).items() if v and k in ("Imdb", "Tmdb", "Tvdb")}
    for key in ("Imdb", "Tmdb", "Tvdb"):
        if key in ids_a and ids_a[key] == ids_b.get(key):
            return f"same {key} ID {ids_a[key]}"
    if a.get("Type") == "Movie":
        if _norm_title(a.get("Name")) and _norm_title(a.get("Name")) == _norm_title(b.get("Name")) \
                and a.get("ProductionYear") and a.get("ProductionYear") == b.get("ProductionYear"):
            return f"same title and year ({a.get('Name')}, {a.get('ProductionYear')})"
    elif a.get("Type") == "Episode":
        same_series = (a.get("SeriesId") and a.get("SeriesId") == b.get("SeriesId")) or (
            _norm_title(a.get("SeriesName")) and _norm_title(a.get("SeriesName")) == _norm_title(b.get("SeriesName")))
        if same_series and a.get("ParentIndexNumber") is not None \
                and (a.get("ParentIndexNumber"), a.get("IndexNumber")) == (b.get("ParentIndexNumber"), b.get("IndexNumber")):
            return f"same episode ({a.get('SeriesName')} S{a['ParentIndexNumber']:02d}E{a.get('IndexNumber') or 0:02d})"
    return None


def log_mount_status(settings: Settings) -> None:
    """At startup in admin mode: log which library folders the file tools can see and write. Never raises."""
    try:
        r = httpx.get(
            f"{settings.jellyfin_url}/Library/VirtualFolders",
            headers={"Authorization": auth_header(settings.jellyfin_api_key)},
            timeout=10.0,
            verify=settings.jellyfin_verify_ssl,
        )
        r.raise_for_status()
        folders = r.json()
    except (httpx.HTTPError, ValueError) as e:
        log.warning("File tools: couldn't list library folders (%s).", e)
        return
    mapper = PathMapper(settings.path_map)
    for folder in folders:
        if (folder.get("CollectionType") or "").lower() in NON_MEDIA_LIBRARY_TYPES:
            continue
        for location in folder.get("Locations") or []:
            local = mapper.to_local(location)
            if not os.path.isdir(local):
                state = "NOT MOUNTED"
            elif not os.access(local, os.W_OK):
                state = "read-only (renames and trash will fail)"
            else:
                state = "writable"
            log.info("File tools: %s %s -> %s: %s", folder.get("Name"), location, local, state)
