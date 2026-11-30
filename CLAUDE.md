# Jellyfin MCP Server

An MCP (Model Context Protocol) server that exposes Jellyfin media server management tools for use with Claude Code and other MCP-compatible clients.

## Setup

1. Install dependencies: `uv sync`
2. Generate an API key in the Jellyfin dashboard: **Administration > Advanced > API Keys**
3. Copy `.env.example` to `.env` and fill in your server URL, API key, and username
4. If using Claude Code, the `.mcp.json` registers the server automatically on restart

## Code layout

- `jellyfin_mcp/server.py` — `create_server(settings)`, auth, `/health`, `main()` (the `jellyfin-mcp` command)
- `jellyfin_mcp/config.py` — `Settings` from env vars, plus `JELLYFIN_MCP_MODE` levels
- `jellyfin_mcp/client.py` — `JellyfinClient`: maps HTTP errors to readable `ToolError`s, caches the user lookup and server version
- `jellyfin_mcp/registry.py` — `ToolRegistrar`. Register tools with `@tool("read" | "write" | "admin", destructive=..., idempotent=..., read_only=..., user_safe=...)`. The level decides which modes include the tool and sets its MCP annotations. Admin tools that only read pass `read_only=True`. `user_safe=True` adds the tool to user mode (see below).
- `jellyfin_mcp/links.py` — user mode's personal links: `LinkStore` (`<data_dir>/links.json`), `LinkVerifier`, `/u/<secret>/mcp` path handling, log redaction
- `jellyfin_mcp/connect.py` — the `/connect` page and its Quick Connect flow
- `jellyfin_mcp/cf_access.py` — optional Cloudflare Access sign-in (`ServerAuth`: `MCP_AUTH_TOKEN` and/or Access's signed JWT)
- `jellyfin_mcp/tunarr.py` — `TunarrClient` (an `ArrClient` with optional Basic auth): channel lookup, Jellyfin ID → Tunarr program lookup, startup check
- `jellyfin_mcp/healthcheck.py` — the Docker `HEALTHCHECK` (follows `MCP_TLS_CERT`)
- `jellyfin_mcp/tools/*.py` — one module per tool group, each with `register(tool, jf)`. `jellyfin_mcp/tools/README.md` lists every tool with its level, hints and user-mode availability.
- `jellyfin_mcp/summarize.py`, `media_info.py` — trim Jellyfin JSON for the LLM
- `docs/architecture.json` → `docs/architecture.html` (Archify, showcase quality) and `docs/architecture.svg` (the viewer's **Export → SVG**, embedded in the README). After changing the JSON, re-deliver the HTML and re-export the SVG, so the two match.

Built on FastMCP 4 (MCP Python SDK v2). Use the SDK's snake_case field names (`read_only_hint`, `structured_content`, ...), not the old camelCase ones. CI runs with `FASTMCP_MCP_CAMELCASE_COMPAT=false`, and pytest fails on any `DeprecationWarning`. Raise expected failures with `client.tool_error(...)`: it logs the reason once, which FastMCP 4's own error log line leaves out.

List items with `jf.items(params, user)`, never a bare `jf.get("/Items")`. Without `userId`, Jellyfin 12 answers `/Items` with the top-level folders and collections and ignores `IncludeItemTypes`, so results come back short with no error. That's what broke `find_metadata_problems` on a 12.4 server. Other item endpoints such as `/Items/{id}/Similar` also need `userId`. `tests/test_user_scoping.py` checks every listing tool. Add new ones to it.

New tools go in the matching `tools/` module with the right level, get a unit test (`tests/test_tools.py`, `tests/test_phase2.py`), and get a row in `jellyfin_mcp/tools/README.md` (`tests/test_tools_readme.py` checks it). Check routes against the server's `/api-docs/openapi.json`. Jellyfin 10.9 moved several per-user routes from `/Users/{userId}/...` to `?userId=`. Use `jf.uses_user_query_routes()` to pick between them (see `set_user_data`), and `jf.get_item()` to fetch one item.

`DELETE /Items/{id}` deletes whatever the ID is, including media files on disk. Any tool that calls it must first check the item's type with `jf.require_type(...)` (see `delete_playlist`, `delete_collection`).

`POST /Items/{id}` replaces the item with the posted copy, so a field missing from the GET can be wiped. `update_item_metadata` GETs with every editable field (`_EDIT_FIELDS`, including `Settings` for locks and the forced sort name), then re-reads the item and reports `unexpected_changes`. Keep both if you touch it. Tools that scan a whole library should use `paging.iter_items`.

`set_item_image` (`tools/images.py`) uses `POST /Items/{id}/RemoteImages/Download?type=&imageUrl=`. The server downloads the URL itself. For Backdrop it adds an image; for every other type it replaces the current one, which is why the tool is destructive and not idempotent. The RemoteImages routes take no `userId`, so the tools check the item with `jf.get_item()` first.

File tools (`tools/files.py`, admin only) change media on disk. Keep their filesystem logic in `jellyfin_mcp/files.py`, which is plain functions testable on temporary folders (`tests/test_files.py`).
- **Map paths.** Map every Jellyfin path with `PathMapper` (`JELLYFIN_MCP_PATH_MAP`).
- **Stay inside the libraries.** Check every source and target with `find_root` / `check_plan`: inside a library folder, symlinks resolved, never overwriting.
- **Run changes through plans.** Run changes only via `apply_plan`, which rolls back on failure.
- **Never delete.** Move to `.jellyfin-mcp-trash` with `plan_trash` / `commit_trash`, which write the manifest before moving.
- **Dry run first.** New write tools default to `dry_run=True`.
- **Tell Jellyfin.** Call `notify()` (`POST /Library/Media/Updated`) after changing paths.

Radarr and Sonarr tools (`tools/radarr.py`, `tools/sonarr.py`) register only when `RADARR_*` / `SONARR_*` are set. Both apps use one client, `jellyfin_mcp/arr.py` (`ArrClient`: X-Api-Key header, readable errors including validation lists, `command()`, `pick_profile()`, `pick_root_folder()`).
- **Item lookup.** Tools that act on one item take an app ID, a TMDb/TVDb ID, or a `jellyfin_item_id`, resolved through `resolve_movie` / `resolve`. Sonarr's `resolve` also returns the season and episode numbers when given a Jellyfin season or episode.
- **Routes.** Check new routes against `src/Radarr.Api.V3/openapi.json` / `src/Sonarr.Api.V3/openapi.json` in each app's repo. Command names (`MoviesSearch`, `EpisodeSearch`, `RenameFiles`…) aren't in the specs; they're the ones the web UIs send.
- **Admin-only tools.** Renames, deletes, queue removal and manual import through the apps are admin-only and dry run by default.
- **Queue and import.** `ArrClient.queue_entries_by_id` refuses IDs that aren't in the queue, and `remove_from_queue` uses `DELETE /queue/{id}` for one ID or `/queue/bulk` for several. Queue removal leaves the download in the client unless `remove_from_client=True`.
- **Manual import.** It previews with `GET /manualimport` (filterExistingFiles, plus `movieId` or `seriesId`/`seasonNumber` to re-match files), then runs the `ManualImport` command. Files with a `permanent` rejection are skipped unless `force=True`, because "not an upgrade" would replace an existing file. Sonarr files also need a matched series and episodes.
- **File-tool hand-off.** The file tools call `arr_owner()` before renaming or trashing. If Radarr or Sonarr tracks the file (matched by file name), they refuse and point to the app's tool. If a configured app is unreachable, they also refuse (fail closed).

Seerr tools (`tools/seerr.py`) register only when `SEERR_*` is set. They use the same `ArrClient` against `/api/v1` (`ArrService.status_path` is `/api/v1/status`).
- **Route source.** Check routes against `seerr-api.yml` in the `seerr-team/seerr` repo.
- **Status codes.** `REQUEST_STATUS` / `MEDIA_STATUS` / `ISSUE_*` map Seerr's numeric codes. Unknown codes show as "status N".
- **Titles.** Requests and issues carry only TMDb IDs, so titles come from `/movie/{id}` or `/tv/{id}`, cached per call.
- **Request status.** `seerr_request_status` takes the optional Radarr/Sonarr clients and checks Jellyfin with `jf.items`. Each of those checks is caught separately, so one being down adds a `notes` entry instead of failing the tool.
- **Routing.** With Seerr and Radarr/Sonarr both configured, new titles go through `seerr_request`:
  - `server.build_instructions()` adds the routing rules to the model's instructions, only for the services that are configured.
  - `radarr.register` / `sonarr.register` get `seerr_configured=True`, which registers `radarr_add_movie` / `sonarr_add_series` at `admin` level and adds `SEERR_ADD_NOTE` to their descriptions with `arr.with_note()`. The note goes after the summary line, so the `Args:` section still parses.

  `tests/test_seerr.py` covers the routing, the descriptions and the instructions.

Tunarr tools (`tools/tunarr.py`) register only when `TUNARR_URL` is set.
- **Auth.** Tunarr has no API key. It's open, or every route needs HTTP Basic auth when Tunarr runs with `TUNARR_BASIC_AUTH_USER`/`_PASSWORD`; ours are `TUNARR_USERNAME`/`TUNARR_PASSWORD`, both or neither. The startup check reads `GET /api/version` (`{"tunarr": ...}`).
- **Route source.** Check routes against `server/src/api/*.ts` and the zod schemas in `types/src/` in `chrisbenincasa/tunarr` (`docs/generated/tunarr-latest-openapi.json` lags behind).
- **Jellyfin IDs.** Tunarr's programs are its own UUIDs. `lookup_jellyfin_items` maps Jellyfin item IDs with `POST /api/programming/batch/lookup` (`jellyfin|<media source id>|<item id>`, IDs without dashes). Only items from libraries Tunarr syncs are found; report the rest, don't fail.
- **Adding.** `tunarr_add_to_channel` expands series, seasons, collections, playlists and `genres` (Jellyfin's `Genres=a|b`) through `jf.items`, then posts `{"type": "manual", "lineup": [...], "append": true}`. It refuses channels with a slot `schedule`, since a manual save replaces the schedule's lineup.
- **Editing.** `PUT /api/channels/{id}` takes the whole channel and replaces its fillers with the posted list, so `tunarr_update_channel` starts from `GET /api/channels/{id}` and leaves out `startTime` (omitted keeps it).
- **Filler lists.** `POST`/`PUT /api/filler-lists` validate whole programs (`{"type": "content", "id", "duration", "program": <TerminalProgram>}`), though only `id` is stored: send the batch lookup's program as returned, never one with fields added. A list can't be empty. Only `GET /api/channels/{id}` returns a channel's `fillerCollections`, not the channel list. Attach with `POST /api/channels/bulk/fillers` (mode `add`); detach by PUT-ing the channel without it.
- **Breaks.** On a manual lineup, filler plays only in `flex` items. Pre/post/mid-roll exists only in slot schedules, which these tools leave to Tunarr's UI. `pad_lineup` drops existing flex and adds a flex after each item so the next starts on a multiple of `minutes` from the channel's `startTime`, then the tool saves with `append: false`.
- **Logos.** `icon_url` sets the channel icon's `path`. Tunarr serves its own uploads: `POST /api/upload/image` (multipart) returns a `fileUrl`. The MCP server can't read the user's files, so upload first and pass that URL.
- **No user mode.** Tunarr has no per-user permissions, so nothing is `user_safe`.
- **Never return media source tokens.** `GET /api/media-sources` includes each source's access token; `jellyfin_sources()` keeps only id, name and uri.

  `tests/test_tunarr.py` covers config, modes, auth and every tool.

User mode (`JELLYFIN_MCP_MODE=user`) serves the server's Jellyfin users over HTTPS. Each person gets a personal link from `/connect` via Quick Connect, and every tool call runs with that person's own Jellyfin token. There is no API key, so Jellyfin enforces their library access and ownership.
- **Opt in per tool.** Only tools marked `user_safe=True` exist in this mode. Mark a tool only if it touches nothing but the caller's own data, or data every user may see.
- **Never pick the user.** The registrar removes the `caller_args` (default `user`) from the tool's schema and docstring. `jf.user_id()` returns the caller and refuses other names.
- **Use the caller's token.** `JellyfinClient` sends the link's token on every request and has no default credentials in this mode. A 401 removes the link.
- **No admin routes.** Admin-only routes such as `/Library/VirtualFolders` and `/System/Info` fail with a user token. Branch on `jf.user_mode` (see `library.library_folders`, `server_version`).
- **Filter what Jellyfin shows admins.** Filter results Jellyfin would show an admin user for other people, such as sessions (`sessions.get_sessions`).
- **Seerr as the caller.** In user mode, `seerr` inside `tools/seerr.py` is a `SeerrAsCaller`: it sends `X-API-User: <caller's Seerr ID>`, so Seerr applies the caller's own permissions, quotas and auto-approve. Without it the API key acts as Seerr's admin and auto-approves everything. Only the account lookups (`caller_seerr_id`, `find_user`) use `admin_seerr`. Don't send `userId` in user mode (Seerr refuses it from non-managers), and still scope results to `caller_seerr_id` as a second check.
- **Sign-in limits.** `/connect/start` limits each client address (3 waiting codes, 10 starts per 10 minutes). `connect.client_address` reads the address from `MCP_CLIENT_IP_HEADER` (`CF-Connecting-IP` behind Cloudflare). Otherwise it uses the connection's address, which behind other proxies needs `FORWARDED_ALLOW_IPS`. Don't trust `X-Forwarded-For` from Cloudflare: it appends to what the visitor sent, so the leftmost entry can be faked.

`tests/test_user_mode.py` covers config, links, `/connect`, tool scoping and an HTTP round trip.

Session tools take a session ID or device name. Resolve it with `sessions.resolve_session`, which also refuses devices without remote control. Check `supported_commands(session)` before sending a general command such as volume or `DisplayMessage`.

## Available Tools

| Tool | Description |
|------|-------------|
| `list_libraries` | List all libraries with IDs, names, types, and paths |
| `scan_all_libraries` | Trigger a full rescan of all libraries |
| `scan_library` | Rescan a specific library by ID |
| `get_library_stats` | Item totals by type and per-library counts |
| `search_media` | Search by name/keyword with optional type filter and pagination |
| `get_item_details` | Get full details for a specific item, including streams and watch state |
| `browse_library` | Browse with filters (genre, person, studio, year, rating, played, favorites), sorting and pagination |
| `get_recent_items` | Get recently added items (newest first) |
| `get_similar_items` | Find items similar to a given item |
| `get_continue_watching` | In-progress items, most recently played first |
| `list_genres` | Genre names/IDs, optionally scoped to a library or type |
| `search_people` | Find actors, directors, etc. by name |
| `find_media_by_quality` | Filter videos by resolution, codec, HDR, audio, subtitles |
| `get_next_up` | Next episode to watch per show |
| `get_upcoming_episodes` | Episodes with a future air date |
| `get_seasons` | Seasons of a series |
| `get_episodes` | Episodes of a series or season |
| `set_user_data` | Mark played/unplayed, favorite, like/dislike (many items, or a whole season/series) |
| `list_playlists` | List all playlists |
| `create_playlist` | Create a playlist with optional initial items |
| `get_playlist_items` | List items in a playlist (includes IDs needed for removal and moves) |
| `modify_playlist` | Add and/or remove items from a playlist |
| `rename_playlist` | Rename a playlist (Jellyfin 10.9+) |
| `move_playlist_item` | Move a playlist entry to a new position |
| `get_instant_mix` | Auto-generated music mix from a seed item |
| `delete_playlist` | Delete a playlist (refuses non-playlists) |
| `create_collection` | Create a collection (BoxSet) with optional items |
| `modify_collection` | Add and/or remove collection items |
| `delete_collection` | Delete a collection (refuses non-collections; media untouched) |
| `refresh_item_metadata` | Refresh an item/series/library: scan, fill missing, or replace all |
| `search_metadata_matches` | Search providers for what an item really is |
| `apply_metadata_match` | Re-identify an item as a chosen provider match |
| `update_item_metadata` | Edit metadata fields, locking edited fields; reports unexpected changes |
| `find_metadata_problems` | Audit for unidentified items, missing overview/poster/genres, duplicates, missing episodes |
| `list_remote_images` | Provider artwork (posters, backdrops, logos...) offered for an item |
| `set_item_image` | Set an item's poster/backdrop/logo/... from an image URL (backdrops are added, other types replaced) |
| `search_subtitles` | Search subtitle providers for a movie or episode |
| `download_subtitle` | Download a subtitle from search_subtitles |
| `list_sessions` | Connected devices: now playing, position, paused, volume, remote-control support |
| `play_on_device` | Play/queue/shuffle/instant-mix items on a device |
| `control_session` | Pause, resume, stop, next, previous, seek, volume on a device |
| `send_message` | Show a message on a device's screen |
| `read_server_log` | *(admin)* Tail of a server log, filtered by level/text |
| `list_plugins` | *(admin)* Installed plugins, status, available updates |
| `list_users_and_devices` | *(admin)* User accounts and registered devices |
| `restart_server` | *(admin)* Restart Jellyfin; refuses while someone is playing unless forced |
| `list_item_files` | *(admin)* Files behind an item: main video, companions, other videos, versions, suggested name |
| `rename_item_files` | *(admin)* Rename to Jellyfin naming (with companions, own folder); dry run by default |
| `trash_duplicate` | *(admin)* Move a verified duplicate's files to the library trash; dry run by default |
| `list_trash` | *(admin)* What's in the libraries' `.jellyfin-mcp-trash` folders |
| `restore_from_trash` | *(admin)* Put a trash entry's files back |
| `manage_versions` | *(admin)* Merge duplicates into one item with versions, or split them |
| `radarr_lookup_movie` / `radarr_options` | *(Radarr)* Find movies to add; quality profiles, root folders, tags |
| `radarr_list_movies` / `radarr_get_movie` | *(Radarr)* Movies by state (missing, below cutoff…); one movie's profile, path, file |
| `radarr_activity` | *(Radarr)* Download queue and release calendar |
| `radarr_add_movie` / `radarr_search_movie` / `radarr_update_movie` | *(Radarr)* Add, search now, change profile/monitoring |
| `radarr_rename_movie` / `radarr_delete_movie` | *(Radarr, admin)* Rename via Radarr; remove from Radarr; dry run by default |
| `radarr_manual_import` / `radarr_remove_from_queue` | *(Radarr, admin)* Import a stuck download (re-match, force); remove queue entries; dry run by default |
| `sonarr_lookup_series` / `sonarr_options` | *(Sonarr)* Find series to add; quality profiles, root folders, tags |
| `sonarr_list_series` / `sonarr_get_series` | *(Sonarr)* Series by state; one series' seasons, profile, path |
| `sonarr_missing_episodes` / `sonarr_activity` | *(Sonarr)* Aired, monitored episodes without files; queue and calendar |
| `sonarr_add_series` / `sonarr_search` / `sonarr_update_series` | *(Sonarr)* Add, search series/season/episodes, change profile/monitoring |
| `sonarr_rename_series` / `sonarr_delete_series` | *(Sonarr, admin)* Rename via Sonarr; remove from Sonarr; dry run by default |
| `sonarr_manual_import` / `sonarr_remove_from_queue` | *(Sonarr, admin)* Import a stuck download or season pack (re-match to a series/season, force); remove queue entries; dry run by default |
| `seerr_search` | *(Seerr)* Movies/shows with availability and request state |
| `seerr_list_requests` / `seerr_request_status` | *(Seerr)* Requests by status/user; one request followed through Radarr/Sonarr to Jellyfin |
| `seerr_list_issues` | *(Seerr)* Reported problems with latest comment |
| `seerr_request` / `seerr_decide_request` / `seerr_update_issue` | *(Seerr)* Request (seasons, 4K, on behalf of a user); approve/decline; comment/resolve/reopen issues |
| `tunarr_list_channels` / `tunarr_guide` / `tunarr_channel_programming` | *(Tunarr)* Channels with viewers; now and next on every channel, or one channel's guide; a channel's programming cycle |
| `tunarr_create_channel` / `tunarr_update_channel` | *(Tunarr)* Create an empty channel; change name, number, group, stealth, on-demand, transcode config, logo URL |
| `tunarr_add_to_channel` | *(Tunarr)* Append Jellyfin items, shows, seasons, collections or playlists, or whole genres, to a channel; dry run optional |
| `tunarr_delete_channel` | *(Tunarr, admin)* Delete a channel (refuses while watched unless forced); dry run by default |
| `tunarr_pad_channel` | *(Tunarr)* Add breaks so programs start on the clock (flex time that plays filler); dry run by default |
| `tunarr_list_filler_lists` | *(Tunarr)* Filler lists and the channels using each, or one list's items |
| `tunarr_create_filler_list` / `tunarr_update_filler_list` | *(Tunarr)* Create a filler list from Jellyfin items, libraries or genres; rename, add or remove items |
| `tunarr_set_channel_filler` | *(Tunarr)* Attach a filler list to channels (or `all`) with weight and cooldown, or detach it |
| `tunarr_delete_filler_list` | *(Tunarr, admin)* Delete a filler list; dry run by default, lists the channels using it |
| `list_scheduled_tasks` | List all scheduled tasks with IDs, names, states and schedules |
| `run_scheduled_task` | Trigger a scheduled task to run immediately |
| `set_task_triggers` | *(admin)* Replace a task's schedule: every N hours, daily/weekly at a time, at startup |
| `server_status` | Get server info, active sessions, scheduled tasks, and activity log |

## Testing

Run the unit tests after every change: `uv run pytest -q`. They mock Jellyfin with respx and need no server.

Also run the relevant live test specs against the real server to verify correctness. Test specs are in `tests/` and organized by tool category:

- `tests/test_01_libraries.spec.md` — library listing and scanning
- `tests/test_02_search_browse.spec.md` — search, browse, details, recent, similar
- `tests/test_03_playlists.spec.md` — playlist CRUD and modification
- `tests/test_04_scheduled_tasks.spec.md` — scheduled task listing, triggering and schedules
- `tests/test_05_server_status.spec.md` — server status sections
- `tests/test_06_user_data_collections.spec.md` — watch state, playlist rename/move/instant mix, collections, delete guards
- `tests/test_07_metadata.spec.md` — metadata audit, identify, edit/lock, refresh, artwork, subtitles
- `tests/test_08_sessions_playback.spec.md` — sessions, remote playback, playback/volume control, messages (needs an open client)
- `tests/test_09_admin.spec.md` — admin mode gating, logs, plugins, users/devices, restart (run restart last)
- `tests/test_10_files.spec.md` — file tools on a test copy: inspect, rename, merge/split, trash and restore (needs media mounted)
- `tests/test_11_radarr_sonarr.spec.md` — Radarr/Sonarr tools on test items, and the file tools deferring to them (needs both configured)
- `tests/test_12_seerr.spec.md` — Seerr search, requests and approval on a test title, request status through to Jellyfin, issues
- `tests/test_13_user_mode.spec.md` — user mode: Quick Connect sign-in, personal links, tools acting as a non-admin test user, revoking links
- `tests/test_14_tunarr.spec.md` — Tunarr: channels and guide, a test channel created, filled from Jellyfin, padded, given a filler list, edited and deleted (needs Tunarr configured)

## Transports

`JELLYFIN_MCP_MODE` (`read-only`, `standard`, `admin`, `user`) selects which tool levels are registered. `MCP_TRANSPORT` selects `stdio` (default) or `http`. The Docker image (`Dockerfile`, `compose.yaml`) runs `http` on port 8000 at `/mcp`. When `MCP_AUTH_TOKEN` is set, HTTP clients must send `Authorization: Bearer <token>`. `GET /health` is unauthenticated. `MCP_TLS_CERT` / `MCP_TLS_KEY` serve HTTPS directly. `compose.users.yaml` runs user mode behind a Cloudflare Tunnel (`cloudflared`), with Access protecting only `/connect`. User mode requires `http`, an `https://` `MCP_PUBLIC_URL`, and no `MCP_AUTH_TOKEN`. See the README's "Running over the network" and "Sharing with your Jellyfin users" sections.

## Authentication

MCP clients authenticate with `MCP_AUTH_TOKEN`, with Cloudflare Access, or (user mode) with personal links.
- **Cloudflare Access.** `MCP_CF_ACCESS_TEAM` / `MCP_CF_ACCESS_AUD` add `cf_access.ServerAuth`. It moves Access's `Cf-Access-Jwt-Assertion` header into `Authorization`, then verifies it with FastMCP's `JWTVerifier`: the team's JWKS at `/cdn-cgi/access/certs`, the issuer, and the AUD tag. The static token still works alongside.
- **Why.** This lets Claude's web and mobile connectors reach the admin server behind an Access application with managed OAuth. Claude's connector registers with Access by DCR. A wrong `MCP_CF_ACCESS_AUD` shows as an "audience mismatch" warning, which names the AUD Access used.
- **Tests.** `tests/test_cf_access.py` signs test JWTs.

Jellyfin itself is called with the API key, not user tokens. The `JELLYFIN_USERNAME` is resolved to a user ID on first use via the `/Users` endpoint, which is needed for user-scoped operations like playlists. User mode is the exception: it uses each caller's own Quick Connect token and has no API key.
