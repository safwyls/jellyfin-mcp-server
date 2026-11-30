# Tools

Every MCP tool this server can register, by module. Each module in this folder has a
`register(tool, jf, ...)` that declares its tools with `@tool(level, ...)` (see
`jellyfin_mcp/registry.py`).

- **Level** decides which `JELLYFIN_MCP_MODE` includes the tool: `read` in every mode,
  `write` from `standard` up, `admin` only in `admin`.
- **Hints** are the MCP annotations clients see: *read-only*, *destructive* (can remove or
  overwrite something), *idempotent* (repeating the call changes nothing more).
- **User** marks tools offered in `user` mode, where each person acts as themselves
  (`user_safe=True`).
- Radarr, Sonarr, Seerr and Tunarr tools exist only when that service is configured.

`tests/test_tools_readme.py` fails when a tool is missing here or listed but gone. Update this
file when you add, rename or remove a tool.

| Module | Tools |
|--------|-------|
| [Libraries](#libraries) (`library.py`) | 4 |
| [Search and browse](#search-and-browse) (`browse.py`) | 9 |
| [TV shows](#tv-shows) (`shows.py`) | 4 |
| [Watch state](#watch-state) (`userdata.py`) | 1 |
| [Playlists](#playlists) (`playlists.py`) | 8 |
| [Collections](#collections) (`boxsets.py`) | 3 |
| [Metadata](#metadata) (`metadata.py`) | 5 |
| [Artwork](#artwork) (`images.py`) | 2 |
| [Subtitles](#subtitles) (`subtitles.py`) | 2 |
| [Playback and devices](#playback-and-devices) (`sessions.py`) | 4 |
| [Scheduled tasks](#scheduled-tasks) (`tasks.py`) | 3 |
| [Server status](#server-status) (`status.py`) | 1 |
| [Administration](#administration) (`admin.py`) | 4 |
| [Files](#files) (`files.py`) | 6 |
| [Radarr](#radarr) (`radarr.py`) | 12 |
| [Sonarr](#sonarr) (`sonarr.py`) | 13 |
| [Seerr](#seerr) (`seerr.py`) | 7 |
| [Tunarr](#tunarr) (`tunarr.py`) | 13 |

## Libraries

`library.py`. Library folders, rescans and item counts.

| Tool | Level | Hints | User | What it does |
|------|-------|-------|------|--------------|
| `get_library_stats` | read | read-only | yes | Count items on the server: totals by type, plus per-library counts. |
| `list_libraries` | read | read-only | yes | List all Jellyfin media libraries with their IDs, names, types, and folder paths. |
| `scan_all_libraries` | write | idempotent |  | Trigger a full rescan of all Jellyfin libraries. Returns immediately; scan runs in background. |
| `scan_library` | write | idempotent |  | Trigger a recursive rescan of a specific library. |

## Search and browse

`browse.py`. Finding items by name, filters, quality, genre and person, and item details.

| Tool | Level | Hints | User | What it does |
|------|-------|-------|------|--------------|
| `browse_library` | read | read-only | yes | Browse items with filters, sorting and pagination. Results include the user's watch state. |
| `find_media_by_quality` | read | read-only | yes | Find videos by technical quality: resolution, codec, HDR, audio channels/language, subtitles. |
| `get_continue_watching` | read | read-only | yes | Items the user started but didn't finish, most recently played first, with progress. |
| `get_item_details` | read | read-only | yes | Get detailed information about a specific Jellyfin item (album, track, movie, etc.). |
| `get_recent_items` | read | read-only | yes | Get recently added items, sorted by date added (newest first). |
| `get_similar_items` | read | read-only | yes | Get items similar to a given item (works for albums, movies, series, etc.). |
| `list_genres` | read | read-only | yes | List genre names (and IDs) on the server, for use with browse_library(genres=...). |
| `search_media` | read | read-only | yes | Search the Jellyfin library by name/keyword. |
| `search_people` | read | read-only | yes | Find actors, directors, writers and other people by name, to get IDs for browse_library(person_ids=...). |

## TV shows

`shows.py`. Seasons, episodes, next up and upcoming episodes.

| Tool | Level | Hints | User | What it does |
|------|-------|-------|------|--------------|
| `get_episodes` | read | read-only | yes | List episodes of a series in order, optionally for one season, with watch state. |
| `get_next_up` | read | read-only | yes | The next episode to watch for each show the user is following (or for one show). |
| `get_seasons` | read | read-only | yes | List the seasons of a series, with season IDs and unwatched-episode counts. |
| `get_upcoming_episodes` | read | read-only | yes | Episodes with a future air date for shows in the library, soonest first. |

## Watch state

`userdata.py`. Played, favorite and rating for one item or a whole season or series.

| Tool | Level | Hints | User | What it does |
|------|-------|-------|------|--------------|
| `set_user_data` | write | idempotent | yes | Mark items played/unplayed, add/remove favorites, or like/dislike them, for one user. |

## Playlists

`playlists.py`. Create, edit, reorder and delete playlists; instant mixes.

| Tool | Level | Hints | User | What it does |
|------|-------|-------|------|--------------|
| `create_playlist` | write | — | yes | Create a new playlist, optionally with initial items. |
| `delete_playlist` | write | destructive, idempotent | yes | Permanently delete a playlist. Refuses if the ID isn't a playlist. |
| `get_instant_mix` | read | read-only | yes | Jellyfin's auto-generated mix of similar music for a song, album, artist, genre or playlist. |
| `get_playlist_items` | read | read-only | yes | Get items in a playlist. Each item includes a playlist_item_id needed for removal. |
| `list_playlists` | read | read-only | yes | List all playlists on the server. |
| `modify_playlist` | write | destructive | yes | Add and/or remove items from a playlist in a single operation. |
| `move_playlist_item` | write | idempotent | yes | Move one entry to a new position in a playlist. |
| `rename_playlist` | write | idempotent | yes | Rename a playlist. Needs Jellyfin 10.9 or newer. |

## Collections

`boxsets.py`. Collections (BoxSets). Deleting a collection never touches media.

| Tool | Level | Hints | User | What it does |
|------|-------|-------|------|--------------|
| `create_collection` | write | — |  | Create a collection (BoxSet), optionally with initial items. |
| `delete_collection` | write | destructive, idempotent |  | Delete a collection. Its items stay in the library. Refuses if the ID isn't a collection. |
| `modify_collection` | write | destructive |  | Add and/or remove items in a collection. Removing only unlinks items; media is untouched. |

## Metadata

`metadata.py`. Audits, identification, field edits (locked) and refreshes.

| Tool | Level | Hints | User | What it does |
|------|-------|-------|------|--------------|
| `apply_metadata_match` | write | destructive, idempotent |  | Re-identify an item as a specific provider match and replace its metadata. |
| `find_metadata_problems` | read | read-only |  | Audit a library for metadata problems: unidentified items, missing overview, poster or genres, duplicates, and (for shows) missing episodes. |
| `refresh_item_metadata` | write | destructive, idempotent |  | Refresh metadata for one item (movie, series, album, ...) or a whole folder/library. |
| `search_metadata_matches` | read | read-only |  | Search metadata providers (TMDB, TVDB, MusicBrainz...) for what an item really is. |
| `update_item_metadata` | write | destructive, idempotent |  | Edit an item's metadata fields. Only the arguments you pass are changed. |

## Artwork

`images.py`. Provider artwork for an item, and setting it from a URL.

| Tool | Level | Hints | User | What it does |
|------|-------|-------|------|--------------|
| `list_remote_images` | read | read-only |  | List artwork that metadata providers (TMDB, Fanart.tv, ...) offer for an item. |
| `set_item_image` | write | destructive |  | Set an item's poster, backdrop, logo or other artwork from an image URL. |

## Subtitles

`subtitles.py`. Searching and downloading subtitles through Jellyfin's subtitle providers.

| Tool | Level | Hints | User | What it does |
|------|-------|-------|------|--------------|
| `download_subtitle` | write | idempotent |  | Download a subtitle found by search_subtitles and attach it to the item. |
| `search_subtitles` | read | read-only |  | Search subtitle providers for a movie or episode. |

## Playback and devices

`sessions.py`. Connected devices, remote playback and on-screen messages.

| Tool | Level | Hints | User | What it does |
|------|-------|-------|------|--------------|
| `control_session` | write | — | yes | Control playback or volume on a device. |
| `list_sessions` | read | read-only | yes | List connected clients/devices: who is watching what, position, paused, volume, and whether the device accepts remote control. |
| `play_on_device` | write | — | yes | Start playing items on a device, or add them to its queue. |
| `send_message` | write | — | yes | Show a message on a device's screen. |

## Scheduled tasks

`tasks.py`. Jellyfin's scheduled tasks.

| Tool | Level | Hints | User | What it does |
|------|-------|-------|------|--------------|
| `list_scheduled_tasks` | read | read-only |  | List all scheduled tasks on the Jellyfin server with their IDs, names, states and schedules. |
| `run_scheduled_task` | write | destructive |  | Trigger a scheduled task to run immediately. |
| `set_task_triggers` | admin | destructive, idempotent |  | Replace a scheduled task's triggers (when it runs on its own), like the dashboard's task page. |

## Server status

`status.py`. Server info, sessions, tasks and the activity log in one call.

| Tool | Level | Hints | User | What it does |
|------|-------|-------|------|--------------|
| `server_status` | read | read-only |  | Get Jellyfin server status information. |

## Administration

`admin.py`. Logs, plugins, users and devices, restart. Admin mode only.

| Tool | Level | Hints | User | What it does |
|------|-------|-------|------|--------------|
| `list_plugins` | admin | read-only |  | List installed plugins with version and status, and whether an update is available. |
| `list_users_and_devices` | admin | read-only |  | List Jellyfin user accounts and/or registered devices (read-only). |
| `read_server_log` | admin | read-only |  | Read the end of a Jellyfin server log, optionally filtered — for troubleshooting ("why did the last scan fail?", "any errors since the update?"). |
| `restart_server` | admin | destructive |  | Restart the Jellyfin server. Everyone's playback stops while it restarts. |

## Files

`files.py`. Media files on disk: inspect, rename, merge or split versions, trash and restore. Admin mode only, dry run by default; see the file rules in CLAUDE.md.

| Tool | Level | Hints | User | What it does |
|------|-------|-------|------|--------------|
| `list_item_files` | admin | read-only |  | Show the files behind an item: its path in Jellyfin and in this container, the folder's contents (main video, companion subtitles/nfo/images/extras, other videos), merged versions, and the name Jellyfin's naming guide suggests. |
| `list_trash` | admin | read-only |  | List what's in the libraries' .jellyfin-mcp-trash folders, newest first, with sizes. |
| `manage_versions` | admin | idempotent |  | Merge duplicate movies into one item with several versions (no files change), or split a merged item back into separate items. |
| `rename_item_files` | admin | destructive, idempotent |  | Rename a movie's or episode's file (plus its subtitles, .nfo, images and extras) to a clean name — by default Jellyfin's convention from its metadata. |
| `restore_from_trash` | admin | — |  | Move a trashed item's files back to where they were, then tell Jellyfin. |
| `trash_duplicate` | admin | destructive |  | Move a duplicate movie or episode file into the library's trash folder, keeping the other copy. |

## Radarr

`radarr.py`. Registered when `RADARR_URL` and `RADARR_API_KEY` are set.

| Tool | Level | Hints | User | What it does |
|------|-------|-------|------|--------------|
| `radarr_activity` | read | read-only |  | What Radarr is doing: the download queue (progress, ETA, problems) and upcoming releases. |
| `radarr_add_movie` | write (admin with Seerr) | — |  | Add a movie to Radarr so it gets downloaded (find tmdb_id with radarr_lookup_movie). |
| `radarr_delete_movie` | admin | destructive, idempotent |  | Remove a movie from Radarr, optionally deleting its files. |
| `radarr_get_movie` | read | read-only |  | Radarr's view of one movie: monitoring, profile, path, file quality and media info. |
| `radarr_list_movies` | read | read-only |  | List movies in Radarr with their monitoring, file and quality state. |
| `radarr_lookup_movie` | read | read-only |  | Search Radarr's metadata source for movies to add (by title, or exact TMDb ID). |
| `radarr_manual_import` | admin | destructive |  | Manually import a finished download Radarr couldn't import on its own (state importBlocked or importPending in radarr_activity) — e.g. a file matched to the wrong movie or not at all. |
| `radarr_options` | read | read-only |  | Radarr's quality profiles, root folders (with free space) and tags — the choices for adding movies. |
| `radarr_remove_from_queue` | admin | destructive |  | Remove stuck or unwanted entries from Radarr's download queue (IDs from radarr_activity). |
| `radarr_rename_movie` | admin | destructive, idempotent |  | Rename a movie's files to Radarr's naming format, through Radarr, so Radarr keeps tracking them. |
| `radarr_search_movie` | write | — |  | Tell Radarr to search for releases now (for a missing movie, or an upgrade after a profile change). |
| `radarr_update_movie` | write | idempotent |  | Change a movie's quality profile, monitoring or availability — e.g. move it to a 4K profile and set search_now=True to grab the upgrade. |

## Sonarr

`sonarr.py`. Registered when `SONARR_URL` and `SONARR_API_KEY` are set.

| Tool | Level | Hints | User | What it does |
|------|-------|-------|------|--------------|
| `sonarr_activity` | read | read-only |  | What Sonarr is doing: the download queue (progress, ETA, problems) and episodes airing soon. |
| `sonarr_add_series` | write (admin with Seerr) | — |  | Add a series to Sonarr so its episodes get downloaded (find tvdb_id with sonarr_lookup_series). |
| `sonarr_delete_series` | admin | destructive, idempotent |  | Remove a series from Sonarr, optionally deleting its files. |
| `sonarr_get_series` | read | read-only |  | Sonarr's view of a series: profile, path, type, and each season's monitoring and episode counts. |
| `sonarr_list_series` | read | read-only |  | List series in Sonarr with episode counts (have/total), status and profile. |
| `sonarr_lookup_series` | read | read-only |  | Search Sonarr's metadata source for series to add (by title, or exact TVDb ID). |
| `sonarr_manual_import` | admin | destructive |  | Manually import a finished download Sonarr couldn't import on its own (state importBlocked or importPending in sonarr_activity) — e.g. a season pack matched to the wrong series. |
| `sonarr_missing_episodes` | read | read-only |  | Monitored episodes that have aired but have no file — for one series, or across Sonarr. |
| `sonarr_options` | read | read-only |  | Sonarr's quality profiles, root folders (with free space) and tags — the choices for adding series. |
| `sonarr_remove_from_queue` | admin | destructive |  | Remove stuck or unwanted entries from Sonarr's download queue (IDs from sonarr_activity). |
| `sonarr_rename_series` | admin | destructive, idempotent |  | Rename a series' episode files to Sonarr's naming format, through Sonarr, so Sonarr keeps tracking them. |
| `sonarr_search` | write | — |  | Tell Sonarr to search now: a whole series, one season, or specific episodes. |
| `sonarr_update_series` | write | idempotent |  | Change a series' quality profile or monitoring, overall or per season. |

## Seerr

`seerr.py`. Registered when `SEERR_URL` and `SEERR_API_KEY` are set.

| Tool | Level | Hints | User | What it does |
|------|-------|-------|------|--------------|
| `seerr_decide_request` | write | idempotent |  | Approve or decline a pending Seerr request. Approving sends it to Radarr/Sonarr. |
| `seerr_list_issues` | read | read-only |  | List problems users reported in Seerr (bad video/audio/subtitles…), with the latest comment. |
| `seerr_list_requests` | read | read-only | yes | List Seerr requests — by default the ones waiting for approval — newest first. |
| `seerr_request` | write | — | yes | Request a movie or show in Seerr (find tmdb_id with seerr_search). |
| `seerr_request_status` | read | read-only | yes | Where a request is now: approval, Radarr/Sonarr download progress, and whether it's in Jellyfin. |
| `seerr_search` | read | read-only | yes | Search Seerr for movies and shows, with whether each is already available or requested. |
| `seerr_update_issue` | write | — |  | Comment on, resolve, or reopen a Seerr issue. A message with resolve/reopen is posted first. |

## Tunarr

`tunarr.py`. Registered when `TUNARR_URL` is set. Live-TV channels, their programming, filler lists and breaks.

| Tool | Level | Hints | User | What it does |
|------|-------|-------|------|--------------|
| `tunarr_add_to_channel` | write | — |  | Append Jellyfin movies, episodes, whole shows or seasons, collections or playlists to the end of a Tunarr channel's programming, picked by item ID or by genre. |
| `tunarr_channel_programming` | read | read-only |  | A channel's programming: the items it plays in order, then repeats (its cycle). |
| `tunarr_create_channel` | write | — |  | Create an empty Tunarr channel. Fill it with tunarr_add_to_channel. |
| `tunarr_create_filler_list` | write | — |  | Create a Tunarr filler list (commercials, bumpers, trailers...) from Jellyfin items. Attach it to channels with tunarr_set_channel_filler. |
| `tunarr_delete_channel` | admin | destructive, idempotent |  | Delete a Tunarr channel with its programming and guide entry. Media in Jellyfin is untouched. |
| `tunarr_delete_filler_list` | admin | destructive, idempotent |  | Delete a Tunarr filler list; channels using it stop playing it. Media is untouched. |
| `tunarr_guide` | read | read-only |  | What's on Tunarr now and next, or one channel's guide for the coming hours. |
| `tunarr_list_channels` | read | read-only |  | List Tunarr's live-TV channels: number, name, program count, cycle length, viewers. |
| `tunarr_list_filler_lists` | read | read-only |  | Tunarr filler lists (commercials, bumpers, station IDs...) and the channels using each, or one list's items. |
| `tunarr_pad_channel` | write | destructive, idempotent |  | Add a break after each program so the next starts on the clock (:00/:30 for 30), like Tunarr's Pad Times. |
| `tunarr_set_channel_filler` | write | idempotent |  | Attach a filler list to channels (or detach it). Filler plays in a channel's flex breaks: give manual channels breaks with tunarr_pad_channel. |
| `tunarr_update_channel` | write | idempotent |  | Change a Tunarr channel's settings. Only the arguments you pass change; programming, fillers, watermark and the rest of the icon settings are kept. |
| `tunarr_update_filler_list` | write | — |  | Rename a Tunarr filler list, or add or remove its items. |
