"""Tunarr tools: live-TV channels built from Jellyfin media. What's on, each channel's
programming, creating, editing, filling and deleting channels, and filler lists (commercials,
bumpers) played in breaks.

Registered only when TUNARR_URL is set. Tunarr refers to Jellyfin media by Jellyfin item ID,
so the tools take Jellyfin IDs (from search_media, browse_library...) and look up Tunarr's
own program IDs with POST /api/programming/batch/lookup.

None of these tools is offered in user mode. Tunarr has no users or permissions of its own:
its guide covers every channel, including stealth ones, and titles from libraries a given
Jellyfin user may not be allowed to open, and Live TV access is a separate Jellyfin
permission. Every call also uses the server's one Tunarr sign-in.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import random
import uuid
from collections import Counter
from typing import Any, Literal

from ..client import JellyfinClient, tool_error
from ..paging import ScanStats, iter_items
from ..registry import ToolRegistrar
from ..summarize import split_csv
from ..tunarr import TunarrClient, plain_id

# Jellyfin item types that are one playable program in Tunarr. Anything else (series,
# seasons, collections, playlists, albums, folders) is expanded into these.
_PLAYABLE = {"Movie", "Episode", "Video", "MusicVideo", "Audio"}
# What a genre pulls in by default; shows are then expanded into their episodes.
_GENRE_TYPES = ("Movie", "Series")
_GENRE_TYPE_CHOICES = {"Movie", "Series", "Episode", "MusicVideo", "Video"}
_MAX_ITEMS = 10000
# What a new channel starts with; the same defaults Tunarr's own "New channel" page uses.
_NEW_CHANNEL = {
    "duration": 0,
    "icon": {"duration": 0, "path": "", "position": "bottom-right", "width": 0},
    "guideMinimumDuration": 30000,
    "fillerRepeatCooldown": 30000,
    "stealth": False,
    "disableFillerOverlay": False,
    "offline": {"mode": "pic", "picture": "", "soundtrack": ""},
    "onDemand": {"enabled": False},
    "streamMode": "hls",
    "subtitlesEnabled": False,
    "useEtvNext": False,
    "streamSelectionProfileId": None,
}
# GET /api/channels/{id} fields that PUT doesn't take (or, for startTime, that Tunarr keeps
# when omitted, so an edit never shifts the schedule).
_NOT_SAVEABLE = ("fallback", "programCount", "transcoding", "sessions", "startTime", "programs")


def shuffle_keeping_episode_order(programs: list[dict], groups: list[str],
                                  rng: random.Random | None = None) -> list[dict]:
    """Mix titles randomly while each show's episodes stay in order.

    Each pick takes the next item of a show (or a movie), chosen with weight equal to how many
    items it has left, so a long show is spread over the whole cycle instead of bunching.
    """
    rng = rng or random.Random()
    queues: dict[str, list[dict]] = {}
    for program, group in zip(programs, groups, strict=True):
        queues.setdefault(group, []).append(program)
    for queue in queues.values():
        queue.reverse()  # pop() from the end takes them in their original order
    keys = list(queues)
    out: list[dict] = []
    while keys:
        key = rng.choices(keys, weights=[len(queues[k]) for k in keys])[0]
        out.append(queues[key].pop())
        if not queues[key]:
            keys.remove(key)
    return out


def refuse_slot_schedule(channel: dict, programming: dict, doing: str) -> None:
    """Manual lineup edits replace what a time/random slot schedule generates, so refuse them."""
    if schedule := programming.get("schedule"):
        raise tool_error(
            f"Channel {channel.get('number')} ({channel.get('name')}) is programmed by a "
            f"{schedule.get('type', 'slot')} slot schedule, which Tunarr regenerates. {doing} would replace that "
            "with a fixed lineup, so change its slots in Tunarr's web UI instead."
        )


def report_missing(out: dict, missing: list[dict], notes: list[str]) -> dict:
    """Add the Jellyfin items Tunarr hasn't imported, and any notes, to a tool result."""
    if missing:
        out["not_in_tunarr"] = missing[:20]
        out["not_in_tunarr_count"] = len(missing)
        notes.append("Tunarr hasn't imported the items in not_in_tunarr. Check that their library is enabled "
                     "for this Jellyfin server under Settings → Media Sources in Tunarr, and scanned.")
    if notes:
        out["notes"] = notes
    return out


def pad_lineup(lineup: list[dict], start_ms: float, minutes: int,
               min_break_ms: float) -> tuple[list[dict], dict]:
    """The lineup with a flex break after each item, so the next one starts on the clock.

    Existing flex items are dropped first, so padding twice gives the same lineup. Items run from
    ``start_ms`` (the channel's start time), and breaks shorter than ``min_break_ms`` are left out.
    """
    step = minutes * 60_000
    kept = [i for i in lineup if i.get("type") != "flex"]
    out: list[dict] = []
    t = start_ms
    breaks = 0
    added = 0.0
    for item in kept:
        out.append(item)
        t += item.get("duration") or 0
        gap = round(-t % step)
        if gap >= min_break_ms:
            out.append({"type": "flex", "duration": gap})
            t += gap
            breaks += 1
            added += gap
    return out, {"breaks": breaks, "break_hours": _hours(added),
                 "removed_flex": len(lineup) - len(kept),
                 "average_break_min": round(added / breaks / 60_000, 1) if breaks else 0,
                 "cycle_hours": _hours(t - start_ms)}


def _icon(current: dict, url: str) -> dict:
    """The channel icon with a new image URL; "" clears it (Tunarr then shows its default)."""
    url = url.strip()
    if url and not url.startswith(("http://", "https://")):
        raise tool_error(f"icon_url must be an http(s) URL (got '{url}'). Upload the image to Tunarr first.")
    return {**current, "path": url}


def _iso(ms: Any) -> str | None:
    if not isinstance(ms, (int, float)):
        return None
    return dt.datetime.fromtimestamp(ms / 1000, dt.UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _query_time(moment: dt.datetime) -> str:
    """Tunarr's guide routes want ISO 8601 in UTC with a Z."""
    return moment.astimezone(dt.UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _minutes(ms: Any) -> float:
    return round((ms or 0) / 60000, 1)


def _hours(ms: Any) -> float:
    return round((ms or 0) / 3_600_000, 1)


def program_title(p: dict) -> str:
    """'Show S01E02 Title' for episodes, 'Title (1979)' for movies, the plain title otherwise."""
    title = p.get("title") or ""
    if p.get("type") == "episode":
        show = (p.get("show") or {}).get("title")
        season = (p.get("season") or {}).get("index")
        episode = p.get("episodeNumber")
        code = ""
        if isinstance(season, int) and isinstance(episode, int):
            code = f"S{season:02d}E{episode:02d}"
        return " ".join(part for part in (show, code, title) if part)
    if p.get("type") == "movie" and p.get("year"):
        return f"{title} ({p['year']})"
    if p.get("type") == "track" and p.get("artist"):
        return f"{(p.get('artist') or {}).get('title', '')} - {title}".strip(" -")
    return title


def _with_jellyfin_parents(program: dict, item: dict) -> dict:
    """Tunarr's batch lookup leaves out an episode's show and season; take them from Jellyfin."""
    if program.get("type") != "episode" or program.get("show") or item.get("Type") != "Episode":
        return program
    return {**program, "show": {"title": item.get("SeriesName")},
            "season": {"index": item.get("ParentIndexNumber")},
            "episodeNumber": program["episodeNumber"] if program.get("episodeNumber") is not None
            else item.get("IndexNumber")}


def summarize_program(p: dict) -> dict:
    out: dict[str, Any] = {"title": program_title(p), "type": p.get("type")}
    if p.get("sourceType") == "jellyfin" and p.get("externalId"):
        out["jellyfin_item_id"] = p["externalId"]
    if p.get("uuid"):
        out["tunarr_program_id"] = p["uuid"]
    return out


def summarize_channel(c: dict) -> dict:
    sessions = c.get("sessions") or []
    out: dict[str, Any] = {
        "number": c.get("number"),
        "name": c.get("name", ""),
        "id": c.get("id"),
        "group": c.get("groupTitle", ""),
        "programs": c.get("programCount"),
        "cycle_hours": _hours(c.get("duration")),
    }
    if c.get("stealth"):
        out["stealth"] = True
    if (c.get("onDemand") or {}).get("enabled"):
        out["on_demand"] = True
    if viewers := sum(s.get("numConnections") or 0 for s in sessions):
        out["viewers"] = viewers
    return out


def _guide_entry(g: dict) -> dict:
    """One guide program: start/stop plus what airs."""
    kind = g.get("type")
    out: dict[str, Any] = {"start": _iso(g.get("start")), "stop": _iso(g.get("stop"))}
    if kind == "content":
        out.update(summarize_program(g.get("program") or {}))
    elif kind == "custom":
        out.update(summarize_program(((g.get("program") or {}).get("program")) or {}))
    elif kind == "redirect":
        out.update(type="redirect", title=f"Redirect to {g.get('channelName', '')} ({g.get('channelNumber')})")
    else:
        out.update(type=kind or "flex", title=g.get("title") or "Flex")
    return out


def _lineup_entry(item: dict, programs: dict) -> dict:
    """One item of a channel's programming (its repeating cycle)."""
    kind = item.get("type")
    out: dict[str, Any] = {"duration_min": _minutes(item.get("duration"))}
    if kind in ("content", "custom", "filler"):
        known = programs.get(item.get("id")) or {}
        out.update(summarize_program(known.get("program") or known) if known else
                   {"type": kind, "tunarr_program_id": item.get("id")})
        if kind != "content":
            out["slot"] = kind  # custom show or filler entry
    elif kind == "redirect":
        out.update(type="redirect", title=f"Redirect to {item.get('channelName', '')} ({item.get('channelNumber')})")
    else:
        out.update(type="flex", title="Flex (filler or offline screen)")
    return out


def register(tool: ToolRegistrar, jf: JellyfinClient, tunarr: TunarrClient) -> None:
    async def pick_transcode_config(wanted: str | None) -> dict:
        configs = await tunarr.get("/api/transcode_configs") or []
        if not configs:
            raise tool_error("Tunarr has no transcode configs. Create one under Settings → FFmpeg in Tunarr.")
        if wanted is None or not wanted.strip():
            return next((c for c in configs if c.get("isDefault")), configs[0])
        needle = wanted.strip().lower()
        match = next((c for c in configs if needle in (str(c.get("id", "")).lower(), str(c.get("name", "")).lower())), None)
        if match is None:
            raise tool_error(f"No Tunarr transcode config '{wanted}'. Available: "
                             f"{', '.join(c.get('name', '') for c in configs)}.")
        return match

    def check_number_free(number: int, channels: list[dict], except_id: str | None = None) -> None:
        taken = next((c for c in channels if c.get("number") == number and c.get("id") != except_id), None)
        if taken:
            raise tool_error(f"Channel number {number} is taken by '{taken.get('name')}'. Pick another number.")

    async def expand_item(item: dict, items: list[dict], notes: list[str]) -> None:
        """Append a Jellyfin item's playable items: itself, or a show's episodes (by season and
        episode), or a collection's or playlist's movies and episodes."""
        kind = item.get("Type")
        if kind in _PLAYABLE:
            items.append(item)
            return
        params: dict[str, Any] = {"ParentId": item["Id"], "Recursive": True, "IsMissing": False,
                                  "IncludeItemTypes": ",".join(sorted(_PLAYABLE))}
        if kind in ("Series", "Season"):
            params.update(IncludeItemTypes="Episode", SortBy="ParentIndexNumber,IndexNumber,SortName")
        stats = ScanStats()
        children = [c async for c in iter_items(jf, params, _MAX_ITEMS + 1, stats)]
        if not children:
            notes.append(f"{item.get('Name', item['Id'])} ({kind}) has nothing playable in it.")
        items.extend(children)
        if len(items) > _MAX_ITEMS:
            raise tool_error(f"That's more than {_MAX_ITEMS} items. Add fewer at a time "
                             "(for genres, one media type at a time).")

    async def expand_jellyfin(item_ids: list[str], genres: list[str] | None = None,
                              media_types: list[str] | None = None) -> tuple[list[dict], list[str]]:
        """Playable Jellyfin items for the given IDs, then for every movie or show in ``genres``."""
        items: list[dict] = []
        notes: list[str] = []
        for item_id in item_ids:
            await expand_item(await jf.get_item(item_id), items, notes)
        if genres:
            params = {"Genres": "|".join(genres), "IncludeItemTypes": ",".join(media_types or _GENRE_TYPES),
                      "Recursive": True, "IsMissing": False, "SortBy": "SortName"}
            stats = ScanStats()
            matched = [i async for i in iter_items(jf, params, _MAX_ITEMS + 1, stats)]
            if not matched:
                notes.append(f"Nothing in Jellyfin has the genre(s) {', '.join(genres)} (see list_genres).")
            for item in matched:
                await expand_item(item, items, notes)
        seen: set[str] = set()
        unique = []
        for i in items:
            if plain_id(i.get("Id")) not in seen:
                seen.add(plain_id(i.get("Id")))
                unique.append(i)
        return unique, notes

    def check_types(media_types: str) -> list[str]:
        types = split_csv(media_types)
        if bad := [t for t in types if t not in _GENRE_TYPE_CHOICES]:
            raise tool_error(f"Unknown media type(s) {', '.join(bad)}. Use {', '.join(sorted(_GENRE_TYPE_CHOICES))}.")
        return types

    async def resolve_jellyfin(jellyfin_item_ids: str, genres: str | None,
                               media_types: str) -> tuple[list[dict], dict[str, dict], list[str]]:
        """Jellyfin items (expanded to playable ones), their Tunarr programs by Jellyfin ID, and notes."""
        types = check_types(media_types)
        items, notes = await expand_jellyfin(split_csv(jellyfin_item_ids), split_csv(genres), types)
        found = await tunarr.lookup_jellyfin_items([i["Id"] for i in items]) if items else {}
        return items, found, notes

    @tool("read")
    async def tunarr_list_channels() -> list[dict]:
        """List Tunarr's live-TV channels: number, name, program count, cycle length, viewers."""
        return [summarize_channel(c) for c in sorted(await tunarr.channels(), key=lambda c: c.get("number") or 0)]

    @tool("read")
    async def tunarr_guide(channel: str | int | None = None, hours: float = 6) -> dict:
        """What's on Tunarr now and next, or one channel's guide for the coming hours.

        Programs from Jellyfin carry jellyfin_item_id, usable with the Jellyfin tools.

        Args:
            channel: Channel number, name or ID. Omit for now and next on every channel.
            hours: With a channel, how far ahead to show (default 6, max 48).
        """
        now = dt.datetime.now(dt.UTC)
        if channel is None or not str(channel).strip():
            lineups = await tunarr.get("/api/channels/all/lineups", params={
                "from": _query_time(now), "to": _query_time(now + dt.timedelta(hours=4))}) or []
            out = []
            for lineup in sorted(lineups, key=lambda x: x.get("number") or 0):
                upcoming = [p for p in lineup.get("programs") or [] if (p.get("stop") or 0) > now.timestamp() * 1000]
                entry: dict[str, Any] = {"number": lineup.get("number"), "channel": lineup.get("name", "")}
                if upcoming:
                    entry["now"] = _guide_entry(upcoming[0])
                if len(upcoming) > 1:
                    entry["next"] = _guide_entry(upcoming[1])
                out.append(entry)
            return {"at": _query_time(now), "channels": out}

        c = await tunarr.find_channel(channel)
        hours = max(0.5, min(float(hours), 48.0))
        lineup = await tunarr.get(f"/api/channels/{c['id']}/lineup", params={
            "from": _query_time(now), "to": _query_time(now + dt.timedelta(hours=hours))}) or {}
        programs = [_guide_entry(p) for p in lineup.get("programs") or []
                    if (p.get("stop") or 0) > now.timestamp() * 1000]
        if programs:
            programs[0]["on_now"] = True
        return {"number": c.get("number"), "channel": c.get("name", ""), "from": _query_time(now),
                "hours": hours, "programs": programs}

    @tool("read")
    async def tunarr_channel_programming(channel: str | int, limit: int = 50, offset: int = 0) -> dict:
        """A channel's programming: the items it plays in order, then repeats (its cycle).

        Args:
            channel: Channel number, name or ID.
            limit: Max items to list (default 50).
            offset: Skip this many items, for paging through long channels.
        """
        c = await tunarr.find_channel(channel)
        data = await tunarr.get(f"/api/channels/{c['id']}/programming",
                                params={"offset": max(0, offset), "limit": max(1, limit)}) or {}
        programs = data.get("programs") or {}
        items = [{"index": offset + i, **_lineup_entry(item, programs)}
                 for i, item in enumerate(data.get("lineup") or [])]
        total = data.get("totalPrograms", len(items))
        out: dict[str, Any] = {"number": c.get("number"), "channel": c.get("name", ""),
                               "total_items": total, "cycle_hours": _hours(c.get("duration")), "items": items}
        if schedule := data.get("schedule"):
            out["schedule"] = (f"{schedule.get('type', 'slot')} slots: Tunarr regenerates this lineup from the "
                               "channel's slot schedule")
        if offset + len(items) < total:
            out["next_offset"] = offset + len(items)
        return out

    @tool("write")
    async def tunarr_create_channel(
        name: str,
        number: int | None = None,
        group: str = "tunarr",
        transcode_config: str | None = None,
        stealth: bool = False,
        icon_url: str | None = None,
    ) -> dict:
        """Create an empty Tunarr channel. Fill it with tunarr_add_to_channel.

        Args:
            name: Channel name shown in the guide.
            number: Channel number (default: one above the highest).
            group: Guide group title (default "tunarr").
            transcode_config: Tunarr transcode config by name or ID (default: Tunarr's default).
            stealth: Hide the channel from the M3U and guide (it still streams).
            icon_url: Channel logo: an http(s) image URL, such as one uploaded to Tunarr.
        """
        if not name.strip():
            raise tool_error("A channel needs a name.")
        icon = _icon(_NEW_CHANNEL["icon"], icon_url) if icon_url is not None else _NEW_CHANNEL["icon"]
        channels = await tunarr.channels()
        if number is None:
            number = max((c.get("number") or 0 for c in channels), default=0) + 1
        if number < 1:
            raise tool_error("Channel numbers start at 1.")
        check_number_free(number, channels)
        config = await pick_transcode_config(transcode_config)
        start = dt.datetime.now(dt.UTC).replace(second=0, microsecond=0)
        body = {"type": "new", "channel": {
            **_NEW_CHANNEL,
            "id": str(uuid.uuid4()),
            "name": name.strip(),
            "number": number,
            "groupTitle": group,
            "stealth": stealth,
            "icon": icon,
            "startTime": int(start.timestamp() * 1000),
            "transcodeConfigId": config["id"],
        }}
        created = await tunarr.post("/api/channels", json=body) or {}
        return {**summarize_channel(created), "transcode_config": config.get("name", "")}

    @tool("write", idempotent=True)
    async def tunarr_update_channel(
        channel: str | int,
        name: str | None = None,
        number: int | None = None,
        group: str | None = None,
        stealth: bool | None = None,
        on_demand: bool | None = None,
        transcode_config: str | None = None,
        icon_url: str | None = None,
    ) -> dict:
        """Change a Tunarr channel's settings. Only the arguments you pass change; programming,
        fillers, watermark and the rest of the icon settings are kept.

        Args:
            channel: Channel number, name or ID.
            name: New name.
            number: New channel number.
            group: New guide group title.
            stealth: Hide from (True) or show in (False) the M3U and guide.
            on_demand: On-demand mode: the channel pauses while nobody watches.
            transcode_config: Tunarr transcode config by name or ID.
            icon_url: New logo: an http(s) image URL, such as one uploaded to Tunarr; "" removes it.
        """
        c = await tunarr.find_channel(channel)
        full = await tunarr.get(f"/api/channels/{c['id']}") or {}
        body = {k: v for k, v in full.items() if k not in _NOT_SAVEABLE}
        changed: dict[str, Any] = {}
        if name is not None and name.strip():
            changed["name"] = body["name"] = name.strip()
        if number is not None and number != full.get("number"):
            if number < 1:
                raise tool_error("Channel numbers start at 1.")
            check_number_free(number, await tunarr.channels(), except_id=full.get("id"))
            changed["number"] = body["number"] = number
        if group is not None:
            changed["group"] = body["groupTitle"] = group
        if stealth is not None:
            changed["stealth"] = body["stealth"] = stealth
        if on_demand is not None:
            body["onDemand"] = {**(full.get("onDemand") or {}), "enabled": on_demand}
            changed["on_demand"] = on_demand
        if transcode_config is not None:
            config = await pick_transcode_config(transcode_config)
            body["transcodeConfigId"] = config["id"]
            changed["transcode_config"] = config.get("name", "")
        if icon_url is not None:
            body["icon"] = _icon(full.get("icon") or _NEW_CHANNEL["icon"], icon_url)
            changed["icon_url"] = body["icon"]["path"]
        if not changed:
            raise tool_error("Nothing to change: pass at least one setting.")
        saved = await tunarr.put(f"/api/channels/{c['id']}", json=body) or {}
        return {"changed": changed, "channel": summarize_channel({**full, **saved})}

    @tool("write")
    async def tunarr_add_to_channel(
        channel: str | int,
        jellyfin_item_ids: str = "",
        genres: str | None = None,
        media_types: str = "Movie,Series",
        shuffle: bool = False,
        skip_existing: bool = True,
        dry_run: bool = False,
    ) -> dict:
        """Append Jellyfin movies, episodes, whole shows or seasons, collections or playlists to
        the end of a Tunarr channel's programming, picked by item ID or by genre. Shows play in
        episode order, also when shuffled.

        Tunarr only knows items from the Jellyfin libraries it syncs; others are reported in
        not_in_tunarr. Channels run by a slot schedule are refused (edit those in Tunarr).

        Args:
            channel: Channel number, name or ID.
            jellyfin_item_ids: Comma-separated Jellyfin item IDs (from search_media, browse_library...).
            genres: Comma-separated Jellyfin genre names (see list_genres), matching any: adds every
                movie and show in them. Combines with jellyfin_item_ids.
            media_types: With genres, which types to take: Movie, Series (both by default), Episode,
                MusicVideo or Video, comma-separated.
            shuffle: Mix the new items in random order; each show's episodes stay in order.
            skip_existing: Leave out items already on the channel (default True).
            dry_run: Only report what would be added.
        """
        check_types(media_types)
        if not split_csv(jellyfin_item_ids) and not split_csv(genres):
            raise tool_error("Pass Jellyfin item IDs, genres, or both.")
        c = await tunarr.find_channel(channel)
        current = await tunarr.get(f"/api/channels/{c['id']}/programming") or {}
        refuse_slot_schedule(c, current, "Adding items by hand")

        items, found, notes = await resolve_jellyfin(jellyfin_item_ids, genres, media_types)
        existing = {i.get("id") for i in current.get("lineup") or [] if i.get("type") == "content"}

        to_add: list[dict] = []
        shows: list[str] = []  # each program's show (or its own ID), for shuffling
        missing: list[dict] = []
        already = 0
        for item in items:
            program = found.get(plain_id(item.get("Id")))
            if program is None:
                missing.append({"jellyfin_item_id": item.get("Id"), "name": item.get("Name", "")})
            elif skip_existing and program.get("uuid") in existing:
                already += 1
            elif (program.get("duration") or 0) <= 0:
                notes.append(f"Skipped {program_title(program)}: Tunarr has no duration for it.")
            else:
                to_add.append(_with_jellyfin_parents(program, item))
                shows.append(item.get("SeriesId") or item.get("Id"))
        if shuffle:
            to_add = shuffle_keeping_episode_order(to_add, shows)

        out: dict[str, Any] = {"number": c.get("number"), "channel": c.get("name", "")}
        adds_ms = sum(p["duration"] for p in to_add)
        if dry_run:
            out.update(dry_run=True, would_add=len(to_add), would_add_hours=_hours(adds_ms))
        elif not to_add:
            out.update(added=0, total_items=current.get("totalPrograms", len(current.get("lineup") or [])))
        else:
            lineup = [{"type": "content", "id": p["uuid"], "duration": p["duration"]} for p in to_add]
            saved = await tunarr.post(f"/api/channels/{c['id']}/programming",
                                      json={"type": "manual", "lineup": lineup, "append": True}) or {}
            out.update(added=len(to_add), added_hours=_hours(adds_ms),
                       total_items=saved.get("totalPrograms", len(current.get("lineup") or []) + len(to_add)))
        if to_add:
            out["by_type"] = dict(Counter(p.get("type") or "other" for p in to_add))
            out["sample"] = [program_title(p) for p in to_add[:15]]
        if already:
            out["already_on_channel"] = already
        return report_missing(out, missing, notes)

    @tool("admin", destructive=True, idempotent=True)
    async def tunarr_delete_channel(channel: str | int, dry_run: bool = True, force: bool = False) -> dict:
        """Delete a Tunarr channel with its programming and guide entry. Media in Jellyfin is untouched.

        Dry run by default. Refuses while someone is watching the channel unless force=True.

        Args:
            channel: Channel number, name or ID.
            dry_run: Only show what would be deleted (default True).
            force: Delete even while someone is watching.
        """
        c = await tunarr.find_channel(channel)
        summary = summarize_channel(c)
        if dry_run:
            return {"dry_run": True, "would_delete": summary,
                    "note": "Only the Tunarr channel goes; Jellyfin's media and Tunarr's library stay."}
        if summary.get("viewers") and not force:
            raise tool_error(f"{summary['viewers']} viewer(s) are watching channel {c.get('number')} "
                             f"({c.get('name')}). Pass force=True to delete it anyway.")
        await tunarr.delete(f"/api/channels/{c['id']}")
        return {"deleted": summary}

    # -- filler lists ----------------------------------------------------------------
    # Filler (commercials, bumpers, station IDs...) plays in a channel's flex time. Channels list
    # their filler lists in fillerCollections, which only GET /api/channels/{id} returns.

    async def find_filler_list(wanted: str) -> dict:
        lists = await tunarr.get("/api/filler-lists") or []
        needle = str(wanted).strip().lower()
        match = (next((f for f in lists if str(f.get("id", "")).lower() == needle), None)
                 or next((f for f in lists if str(f.get("name", "")).strip().lower() == needle), None))
        if match is None:
            names = ", ".join(f.get("name", "") for f in lists) or "none"
            raise tool_error(f"No Tunarr filler list '{wanted}'. Filler lists: {names}.")
        return match

    async def full_channels(channels: list[dict]) -> list[dict]:
        """Each channel's full settings, which include its filler lists."""
        fulls = await asyncio.gather(*(tunarr.get(f"/api/channels/{c['id']}") for c in channels))
        return [{**c, **(f or {})} for c, f in zip(channels, fulls, strict=True)]

    def filler_programs(items: list[dict], found: dict[str, dict], notes: list[str]) -> tuple[list[dict], list[dict]]:
        """Filler list entries for resolved Jellyfin items (Tunarr wants the whole program), and
        the items Tunarr doesn't know."""
        programs: list[dict] = []
        missing: list[dict] = []
        seen: set[str] = set()
        for item in items:
            program = found.get(plain_id(item.get("Id")))
            if program is None:
                missing.append({"jellyfin_item_id": item.get("Id"), "name": item.get("Name", "")})
            elif (program.get("duration") or 0) <= 0:
                notes.append(f"Skipped {program_title(program)}: Tunarr has no duration for it.")
            elif program["uuid"] not in seen:
                seen.add(program["uuid"])
                programs.append({"type": "content", "id": program["uuid"], "duration": program["duration"],
                                 "program": program})
        return programs, missing

    def filler_summary(entries: list[dict]) -> dict:
        programs = [e.get("program") or {} for e in entries]
        out: dict[str, Any] = {"items": len(entries), "hours": _hours(sum(e.get("duration") or 0 for e in entries))}
        if entries:
            out["by_type"] = dict(Counter(p.get("type") or "other" for p in programs))
            out["sample"] = [program_title(p) for p in programs[:15]]
        return out

    @tool("read")
    async def tunarr_list_filler_lists(filler_list: str | None = None, limit: int = 50) -> dict:
        """Tunarr filler lists (commercials, bumpers, station IDs...) and the channels using each,
        or one list's items.

        Args:
            filler_list: A filler list's name or ID, to list its items.
            limit: With filler_list, max items to list (default 50).
        """
        if filler_list:
            f = await find_filler_list(filler_list)
            entries = await tunarr.get(f"/api/filler-lists/{f['id']}/programs") or []
            items = [{**summarize_program(e.get("program") or {}), "duration_min": _minutes(e.get("duration"))}
                     for e in entries[:max(1, limit)]]
            return {"id": f["id"], "name": f.get("name", ""), "total_items": len(entries),
                    "hours": _hours(sum(e.get("duration") or 0 for e in entries)), "items": items}
        lists = await tunarr.get("/api/filler-lists") or []
        channels = await full_channels(await tunarr.channels())
        out = []
        for f in lists:
            using = [{"number": c.get("number"), "channel": c.get("name", ""), "weight": fc.get("weight"),
                      "cooldown_minutes": round((fc.get("cooldownSeconds") or 0) / 60, 1)}
                     for c in sorted(channels, key=lambda c: c.get("number") or 0)
                     for fc in c.get("fillerCollections") or [] if fc.get("id") == f.get("id")]
            out.append({"id": f.get("id"), "name": f.get("name", ""), "items": f.get("contentCount"),
                        "channels": using})
        return {"filler_lists": out}

    @tool("write")
    async def tunarr_create_filler_list(
        name: str,
        jellyfin_item_ids: str = "",
        genres: str | None = None,
        media_types: str = "Movie,Series",
        dry_run: bool = False,
    ) -> dict:
        """Create a Tunarr filler list (commercials, bumpers, trailers...) from Jellyfin items.
        Attach it to channels with tunarr_set_channel_filler.

        A whole Jellyfin library or folder can be passed by ID (from list_libraries), for example
        a library of commercial clips. Tunarr must sync that library too.

        Args:
            name: Filler list name.
            jellyfin_item_ids: Comma-separated Jellyfin IDs: clips, or libraries, folders, collections,
                playlists or shows to take every video from.
            genres: Comma-separated Jellyfin genre names, matching any.
            media_types: With genres, which types to take (default Movie,Series).
            dry_run: Only report what would go in the list.
        """
        if not name.strip():
            raise tool_error("A filler list needs a name.")
        if not split_csv(jellyfin_item_ids) and not split_csv(genres):
            raise tool_error("Pass Jellyfin item IDs, genres, or both.")
        lists = await tunarr.get("/api/filler-lists") or []
        if any(str(f.get("name", "")).strip().lower() == name.strip().lower() for f in lists):
            raise tool_error(f"A filler list named '{name.strip()}' exists. Change it with tunarr_update_filler_list.")
        items, found, notes = await resolve_jellyfin(jellyfin_item_ids, genres, media_types)
        programs, missing = filler_programs(items, found, notes)
        out: dict[str, Any] = {"name": name.strip(), **filler_summary(programs)}
        if dry_run:
            return report_missing({"dry_run": True, **out}, missing, notes)
        if not programs:
            report_missing(out, missing, notes)
            raise tool_error(f"Nothing to put in the list: none of those items are in Tunarr. {out.get('notes', '')}")
        created = await tunarr.post("/api/filler-lists", json={"name": name.strip(), "programs": programs}) or {}
        return report_missing({"id": created.get("id"), **out}, missing, notes)

    @tool("write")
    async def tunarr_update_filler_list(
        filler_list: str,
        name: str | None = None,
        add_jellyfin_item_ids: str = "",
        add_genres: str | None = None,
        media_types: str = "Movie,Series",
        remove_jellyfin_item_ids: str = "",
        dry_run: bool = False,
    ) -> dict:
        """Rename a Tunarr filler list, or add or remove its items.

        Args:
            filler_list: Filler list name or ID.
            name: New name.
            add_jellyfin_item_ids: Jellyfin IDs to add (clips, or libraries, folders, shows...).
            add_genres: Comma-separated Jellyfin genre names to add, matching any.
            media_types: With add_genres, which types to take (default Movie,Series).
            remove_jellyfin_item_ids: Jellyfin IDs to remove (a show or folder removes everything in it).
            dry_run: Only report the changes.
        """
        f = await find_filler_list(filler_list)
        current = await tunarr.get(f"/api/filler-lists/{f['id']}/programs") or []
        notes: list[str] = []
        body: dict[str, Any] = {}
        out: dict[str, Any] = {"id": f["id"], "name": f.get("name", "")}
        if name is not None and name.strip() and name.strip() != f.get("name"):
            body["name"] = out["renamed_to"] = name.strip()

        missing: list[dict] = []
        added: list[dict] = []
        if split_csv(add_jellyfin_item_ids) or split_csv(add_genres):
            items, found, more = await resolve_jellyfin(add_jellyfin_item_ids, add_genres, media_types)
            notes += more
            candidates, missing = filler_programs(items, found, notes)
            have = {e.get("id") for e in current}
            added = [c for c in candidates if c["id"] not in have]
            if len(candidates) > len(added):
                out["already_in_list"] = len(candidates) - len(added)
        removed: list[dict] = []
        if split_csv(remove_jellyfin_item_ids):
            items, more = await expand_jellyfin(split_csv(remove_jellyfin_item_ids))
            notes += more
            gone = {plain_id(i.get("Id")) for i in items}
            removed = [e for e in current if plain_id((e.get("program") or {}).get("externalId")) in gone]
        if added or removed:
            kept = [e for e in current if e not in removed]
            body["programs"] = kept + added
            if not body["programs"]:
                raise tool_error("That would leave the list empty, which Tunarr refuses. Delete it with "
                                 "tunarr_delete_filler_list instead.")
        if not body:
            report_missing(out, missing, notes)
            raise tool_error(f"Nothing to change in '{f.get('name')}'. {out.get('notes', '')}".strip())
        out.update(added=len(added), removed=len(removed),
                   total_items=len(body.get("programs", current)))
        if added:
            out["added_sample"] = [program_title(a["program"]) for a in added[:15]]
        if removed:
            out["removed_sample"] = [program_title(r.get("program") or {}) for r in removed[:15]]
        if dry_run:
            return report_missing({"dry_run": True, **out}, missing, notes)
        await tunarr.put(f"/api/filler-lists/{f['id']}", json=body)
        return report_missing(out, missing, notes)

    @tool("admin", destructive=True, idempotent=True)
    async def tunarr_delete_filler_list(filler_list: str, dry_run: bool = True) -> dict:
        """Delete a Tunarr filler list; channels using it stop playing it. Media is untouched.

        Dry run by default.

        Args:
            filler_list: Filler list name or ID.
            dry_run: Only show what would be deleted and which channels use it (default True).
        """
        f = await find_filler_list(filler_list)
        channels = await full_channels(await tunarr.channels())
        using = sorted(c.get("number") for c in channels
                       if any(fc.get("id") == f["id"] for fc in c.get("fillerCollections") or []))
        summary = {"id": f["id"], "name": f.get("name", ""), "items": f.get("contentCount"), "used_by_channels": using}
        if dry_run:
            return {"dry_run": True, "would_delete": summary}
        await tunarr.delete(f"/api/filler-lists/{f['id']}")
        return {"deleted": summary}

    @tool("write", idempotent=True)
    async def tunarr_set_channel_filler(
        channels: str,
        filler_list: str,
        remove: bool = False,
        weight: int = 1,
        cooldown_minutes: float = 0,
    ) -> dict:
        """Attach a filler list to channels (or detach it). Filler plays in a channel's flex breaks:
        give manual channels breaks with tunarr_pad_channel.

        Args:
            channels: Comma-separated channel numbers, names or IDs, or "all".
            filler_list: Filler list name or ID.
            remove: Detach the list instead of attaching it.
            weight: How often this list is picked against the channel's other lists (default 1).
            cooldown_minutes: Minimum time before this list plays again on a channel (default 0).
        """
        f = await find_filler_list(filler_list)
        targets = await tunarr.find_channels(channels)
        names = [f"{c.get('number')} {c.get('name')}" for c in targets]
        if not remove:
            if weight < 1 or cooldown_minutes < 0:
                raise tool_error("weight must be at least 1 and cooldown_minutes can't be negative.")
            result = await tunarr.post("/api/channels/bulk/fillers", json={
                "channelIds": [c["id"] for c in targets],
                "fillers": [{"fillerShowId": f["id"], "weight": weight,
                             "cooldownSeconds": int(cooldown_minutes * 60)}],
                "mode": "add",
            }) or {}
            return {"filler_list": f.get("name", ""), "attached_to": names, "weight": weight,
                    "cooldown_minutes": cooldown_minutes, "added": result.get("added"),
                    "updated": result.get("updated"),
                    "note": "Filler plays only in flex time. Channels without breaks show none of it: "
                            "add breaks with tunarr_pad_channel."}
        detached = []
        for c in await full_channels(targets):
            lists = c.get("fillerCollections") or []
            if not any(fc.get("id") == f["id"] for fc in lists):
                continue
            body = {k: v for k, v in c.items() if k not in _NOT_SAVEABLE}
            body["fillerCollections"] = [fc for fc in lists if fc.get("id") != f["id"]]
            await tunarr.put(f"/api/channels/{c['id']}", json=body)
            detached.append(f"{c.get('number')} {c.get('name')}")
        return {"filler_list": f.get("name", ""), "detached_from": detached}

    @tool("write", destructive=True, idempotent=True)
    async def tunarr_pad_channel(
        channel: str | int,
        minutes: Literal[5, 10, 15, 30, 60] = 30,
        min_break_seconds: int = 30,
        dry_run: bool = True,
    ) -> dict:
        """Add a break after each program so the next starts on the clock (:00/:30 for 30), like
        Tunarr's Pad Times. Breaks are flex time, which plays the channel's filler lists
        (commercials) or else its offline screen. Replaces the channel's existing flex items.

        Dry run by default.

        Args:
            channel: Channel number, name or ID.
            minutes: Start programs on multiples of this many minutes past the hour (default 30).
            min_break_seconds: Leave out breaks shorter than this (default 30).
            dry_run: Only report the breaks (default True).
        """
        c = await tunarr.find_channel(channel)
        current = await tunarr.get(f"/api/channels/{c['id']}/programming") or {}
        refuse_slot_schedule(c, current, "Padding it")
        lineup = current.get("lineup") or []
        if not lineup:
            raise tool_error(f"Channel {c.get('number')} ({c.get('name')}) has no programming to pad.")
        padded, stats = pad_lineup(lineup, c.get("startTime") or 0, minutes, max(0, min_break_seconds) * 1000)
        out: dict[str, Any] = {"number": c.get("number"), "channel": c.get("name", ""), "minutes": minutes, **stats}
        full = await tunarr.get(f"/api/channels/{c['id']}") or {}
        if not full.get("fillerCollections"):
            out["note"] = ("This channel has no filler lists, so breaks show its offline screen. "
                           "Attach one with tunarr_set_channel_filler.")
        if dry_run:
            return {"dry_run": True, **out}
        saved = await tunarr.post(f"/api/channels/{c['id']}/programming",
                                  json={"type": "manual", "lineup": padded, "append": False}) or {}
        return {**out, "total_items": saved.get("totalPrograms", len(padded))}
