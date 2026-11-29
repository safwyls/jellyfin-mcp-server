"""Tunarr tools: live-TV channels built from Jellyfin media. What's on, each channel's
programming, and creating, editing, filling and deleting channels.

Registered only when TUNARR_URL is set. Tunarr refers to Jellyfin media by Jellyfin item ID,
so the tools take Jellyfin IDs (from search_media, browse_library...) and look up Tunarr's
own program IDs with POST /api/programming/batch/lookup.

None of these tools is offered in user mode. Tunarr has no users or permissions of its own:
its guide covers every channel, including stealth ones, and titles from libraries a given
Jellyfin user may not be allowed to open, and Live TV access is a separate Jellyfin
permission. Every call also uses the server's one Tunarr sign-in.
"""

from __future__ import annotations

import datetime as dt
import random
import uuid
from collections import Counter
from typing import Any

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
        ids = split_csv(jellyfin_item_ids)
        genre_list = split_csv(genres)
        types = split_csv(media_types)
        if not ids and not genre_list:
            raise tool_error("Pass Jellyfin item IDs, genres, or both.")
        if bad := [t for t in types if t not in _GENRE_TYPE_CHOICES]:
            raise tool_error(f"Unknown media type(s) {', '.join(bad)}. Use {', '.join(sorted(_GENRE_TYPE_CHOICES))}.")
        c = await tunarr.find_channel(channel)
        current = await tunarr.get(f"/api/channels/{c['id']}/programming") or {}
        if schedule := current.get("schedule"):
            raise tool_error(
                f"Channel {c.get('number')} ({c.get('name')}) is programmed by a {schedule.get('type', 'slot')} slot "
                "schedule, which Tunarr regenerates. Adding items by hand would replace that with a fixed lineup, "
                "so change its slots in Tunarr's web UI instead."
            )

        items, notes = await expand_jellyfin(ids, genre_list, types)
        found = await tunarr.lookup_jellyfin_items([i["Id"] for i in items])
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
        if missing:
            out["not_in_tunarr"] = missing[:20]
            out["not_in_tunarr_count"] = len(missing)
            notes.append("Tunarr hasn't imported the items in not_in_tunarr. Check that their library is enabled "
                         "for this Jellyfin server under Settings → Media Sources in Tunarr, and scanned.")
        if notes:
            out["notes"] = notes
        return out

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
