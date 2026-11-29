# Jellyfin MCP Server

An [MCP](https://modelcontextprotocol.io/) server that lets AI assistants manage a [Jellyfin](https://jellyfin.org/) media server. Built with [FastMCP](https://github.com/PrefectHQ/fastmcp) 4 and designed for use with [Claude Code](https://code.claude.com/docs/en/overview), but compatible with any MCP client. It runs locally over stdio or as a Docker container that serves MCP over HTTP (see [Running over the network](#running-over-the-network-docker--truenas)).

This is a fork of [AlphaGit/jellyfin-mcp-server](https://github.com/AlphaGit/jellyfin-mcp-server). It adds the Docker/HTTP deployment, access modes, and the tools beyond the original sixteen.

## Capabilities

### Library Management
- **List libraries** — enumerate all configured libraries (Movies, Music, Shows, Books, etc.)
- **Scan libraries** — trigger a full rescan or rescan a specific library
- **Library stats** — item totals by type, plus per-library counts

### Search & Browse
- **Search media** — find items by keyword with optional type filtering (Audio, MusicAlbum, MusicArtist, Movie, Series, Episode, Book)
- **Browse library** — paginated browsing with filters for genre, person, studio, year, minimum rating, watched/unwatched and favorites, plus sorting (name, date added, date played, rating, year, random, etc.). Results include watch state.
- **Get item details** — full metadata for any item, including genres, tags, people, file path, bitrate, video/audio/subtitle streams, provider IDs, and watch state
- **Get recent items** — recently added content, sorted newest first
- **Find similar items** — discover related content based on a given item
- **Continue watching** — items started but not finished, with progress
- **Genres and people** — list genre names, and find actors and directors by name to filter browsing
- **Find media by quality** — filter by resolution, codec, HDR, audio channels, audio language, or subtitle language, e.g. "4K movies", "non-HEVC 1080p", or "movies without English subtitles"

### TV Shows
- **Next up** — the next episode to watch for each show, or for one show
- **Upcoming episodes** — episodes with a future air date
- **Seasons and episodes** — walk a series season by season, with watch state and missing-episode markers

### Watch State and Favorites
- **Set user data** — mark items played or unplayed, add or remove favorites, and like or dislike items. Takes up to 200 IDs per call. A Series or Season ID applies to all of its episodes, so "mark season 2 watched" is one call.

Per-user tools default to `JELLYFIN_USERNAME`. Pass `user` to read or change another account's watch state.

### Playlist Management
- **List, create, rename, and delete playlists**. Delete checks the item really is a playlist first.
- **Modify playlists** — add and remove items in a single operation, or move an entry to a new position
- **Inspect playlist contents** — includes playlist-item IDs needed for removal and reordering
- **Instant mix** — Jellyfin's auto-generated mix from a song, album, artist, genre or playlist, ready to save as a playlist

### Collections
- **Create, modify, and delete collections** (Jellyfin "BoxSets"), e.g. "make a Marvel collection". Removing items or deleting a collection never touches the media. List collections with `browse_library(media_type="BoxSet")`, and a collection's contents with `browse_library(library_id=<collection id>)`.

### Metadata Maintenance
- **Find metadata problems** — audits a library for unidentified items (no provider IDs), missing overviews, posters or genres, duplicates (same provider ID, or same name and year), and missing episodes
- **Fix a wrong match** — search TMDB, TVDB, MusicBrainz and other providers for what an item really is, then apply the right match. Works for movies, series, albums, artists, music videos, collections, books and people.
- **Edit metadata** — change title, sort name, original title, overview, year, genres, tags, age rating or community rating. Edited fields are locked by default so refreshes don't undo them, and you can lock the whole item. Each edit re-reads the item afterwards and reports any field that changed without being asked.
- **Refresh metadata** — for an item, series or library: scan for file changes, fill in missing metadata, or replace everything
- **Set artwork** — list the posters, backdrops, logos and other images that providers offer for an item, or set any of them from an image URL. Useful for hand-made collections ("Christmas Movies") that no provider has artwork for. Jellyfin downloads the image itself, so the URL must be a direct image link the server can reach. A new image replaces the current one of that type; backdrops are added alongside existing ones.

### Subtitles
- **Search and download subtitles** for a movie or episode, by language, with exact-file matches ranked first. Needs a subtitle provider plugin such as OpenSubtitles installed in Jellyfin.

### Playback and Devices
- **List sessions** — who is watching what on which device, with position, progress, paused state, volume, queue length, and whether the device accepts remote control
- **Play on a device** — play items now, queue them next or last, shuffle, or start an instant mix, optionally from a start position
- **Control playback** — pause, resume, stop, next, previous, seek, and volume up, down, mute, unmute or set. Volume needs a client that supports it, usually TV and mobile apps.
- **Send a message** — show a message on a device's screen

Devices can be named instead of using session IDs ("pause the Living Room TV"). An ambiguous name returns the matching sessions to choose from. Only clients with remote control enabled can be controlled.

### Scheduled Tasks
- **List scheduled tasks** — see all tasks with their current state and progress percentage
- **Run tasks on demand** — trigger any scheduled task immediately (library scans, lyrics downloads, etc.)

### Server Monitoring
- **Server status** — version info, active sessions (with IDs and now-playing), scheduled task states, and recent activity log — all in a single configurable call

### Administration (admin mode only)
Only registered when `JELLYFIN_MCP_MODE=admin`.
- **Read server logs** — the end of the newest (or a chosen) log, filtered by minimum level or text, with stack traces kept with their entry. The log is read line by line, so a large log doesn't use much memory.
- **Plugins** — installed plugins with version and status, and which ones have an update compatible with your server version
- **Users and devices** — accounts (admin, disabled, remote access, last login) and registered devices (read-only)
- **Restart server** — refuses while anyone is playing something, unless forced

### File Management (admin mode only)
Fixes duplicates and messy filenames on disk. These tools need Jellyfin's media folders mounted into the MCP container with write access (see [Mounting media for the file tools](#mounting-media-for-the-file-tools)).
- **Inspect files** — the files behind an item, in Jellyfin and in the container: the main video, its subtitles, `.nfo` files, images and extras, any other videos in the folder, merged versions, and the name Jellyfin's naming guide suggests
- **Rename to Jellyfin's naming** — `Title (Year)` for movies (optionally with `[imdbid-…]` so Jellyfin always identifies it) and `Series S01E02 - Title` for episodes. Subtitles, `.nfo` files, images and extras are renamed too. A movie's own folder is renamed with it; a movie sharing a folder with other videos is moved into a folder of its own.
- **Merge or split versions** — group duplicate copies (say 1080p and 4K) into one movie with several versions, without touching any files, or split them apart again
- **Trash a duplicate** — move one copy's files into a `.jellyfin-mcp-trash` folder in the same library, keeping the other copy. It refuses unless the two really are duplicates (same IMDb, TMDb or TVDb ID, or same title and year, or the same episode) and the kept copy's file is present.
- **Restore from the trash** — list what's in the trash, with sizes, and put any entry back. Nothing is ever deleted permanently: empty the trash folder by hand once you're sure.

Safety rules for every file tool:
- Changes are a **dry run by default**. They return the planned moves, and only run when called again with `dry_run=false`.
- They only touch paths inside Jellyfin's library folders, with symlinks resolved first. They never overwrite an existing file, and never copy between filesystems.
- If any step fails, the completed steps are undone.
- After a change, Jellyfin is told which paths changed. Renamed files may show up in Jellyfin as new items, so a rename returns the item's earlier watch state, to restore with `set_user_data`.

### Radarr and Sonarr (optional)
These tools appear only when you set the service's URL and API key (see [Connecting Radarr and Sonarr](#connecting-radarr-and-sonarr)). Every tool that acts on one movie or series accepts a Radarr or Sonarr ID, a TMDb or TVDb ID, or a **Jellyfin item ID**. A Jellyfin ID is matched through its provider IDs, so the model can go straight from a Jellyfin result to Radarr or Sonarr.
- **Look up and add:** find a movie or series to add (`radarr_lookup_movie`, `sonarr_lookup_series`), see the quality profiles and root folders on offer (`radarr_options`, `sonarr_options`), then add it (`radarr_add_movie`, `sonarr_add_series`). Adding can start a search right away. If Seerr is also configured, new titles go through Seerr instead and these two add tools become admin-only (see [Seerr](#seerr-optional)).
- **What's in each app:** list movies and series, filtered by missing, downloaded, monitored or below their quality cutoff, or by ended or incomplete for series. Inspect one item's profile, path, file quality and media info.
- **Missing episodes:** monitored episodes that have aired but have no file, for one series or season, or across Sonarr (`sonarr_missing_episodes`).
- **Search now:** `radarr_search_movie`; `sonarr_search` for a whole series, a season, or specific episodes. A Jellyfin episode ID searches just that episode.
- **Change settings:** quality profile, monitoring, or minimum availability. For series, monitoring can also be set per season. For example, move a 1080p movie to a 4K profile and search for the upgrade.
- **Activity:** the download queue (progress, ETA, warnings) and the release calendar. Each queue entry has an `id` and `download_id`, and imports that are stuck also show their `output_path` and the reason.
- **Admin mode only:** rename files through Radarr or Sonarr (`radarr_rename_movie`, `sonarr_rename_series`), so they keep tracking them, and remove items from either app (`radarr_delete_movie`, `sonarr_delete_series`). Each of these is a dry run by default. Deleting keeps the files unless you pass `delete_files=true`.
- **Unstick the queue (admin mode only, dry run by default):**
  - **Manual import** (`radarr_manual_import`, `sonarr_manual_import`) a finished download the app couldn't import itself, by queue ID, download ID or folder. The dry run shows the app's own import preview: each file, what it matched, and any rejections. Pass a movie or series (or a Jellyfin ID) to re-match files that were matched wrongly or not at all, which helps with season packs. Files with a permanent rejection, such as "not an upgrade", which would replace an existing file, are skipped unless you pass `force=true`.
  - **Remove queue entries** (`radarr_remove_from_queue`, `sonarr_remove_from_queue`), optionally blocklisting the release and choosing whether to search for another. The download stays in the download client unless you pass `remove_from_client=true`, which deletes it and its data.

The file tools hand over to Radarr and Sonarr:
- **Tracked files are refused.** `rename_item_files` and `trash_duplicate` refuse a file that Radarr or Sonarr tracks, and point to the Radarr or Sonarr tool to use instead. Renaming a tracked file behind their back would leave them reporting it missing.
- **They fail closed.** If a configured app can't be reached, the file tools refuse rather than guess.

### Seerr (optional)
These tools appear only when you set `SEERR_URL` and `SEERR_API_KEY` (see [Connecting Seerr](#connecting-seerr)).
- **Search** — find movies and shows, with whether each is already available or requested (`seerr_search`)
- **Requests** — list requests, by default those waiting for approval. Filter by status, type or requesting user (`seerr_list_requests`). Approve or decline one (`seerr_decide_request`).
- **Request something** — a movie, or a show (all seasons or chosen ones), optionally in 4K or on behalf of another Seerr user (`seerr_request`)
- **"Is it ready yet?"** — `seerr_request_status` follows a request from approval to the Radarr or Sonarr download queue (with progress and any problems, when those are configured), then checks whether it's in Jellyfin. It returns a one-line `summary`, such as "Downloading 75%." or "Available in Jellyfin.".
- **Issues** — problems users reported, with the latest comment (`seerr_list_issues`). Comment on, resolve or reopen one (`seerr_update_issue`).

**With Seerr and Radarr/Sonarr both configured, new titles go through Seerr:**
- **The model is told to request through Seerr.** Its instructions say to add new titles with `seerr_request`. Seerr then applies its approval rules and quotas, records who asked, and sends the title to Radarr or Sonarr with its own defaults.
- **Direct adds become admin-only.** `radarr_add_movie` and `sonarr_add_series` move to `admin` mode, and their descriptions say to use `seerr_request` unless asked to bypass Seerr. So standard-mode clients can't skip Seerr's approvals.
- **Nothing else changes.** Searching, changing profiles and monitoring, and the other Radarr/Sonarr tools stay in `standard` for titles already added. Without Seerr, the add tools stay in `standard` as before.

## Requirements

- Python 3.11+ (required by FastMCP 4)
- [uv](https://docs.astral.sh/uv/) (recommended) or pip
- A Jellyfin server with an API key

## Installation

```bash
git clone https://github.com/safwyls/jellyfin-mcp-server.git
cd jellyfin-mcp-server
uv sync
```

For Docker or TrueNAS you don't need a local install; see [Running over the network](#running-over-the-network-docker--truenas).

## Configuration

1. Generate an API key in the Jellyfin dashboard under **Administration > Advanced > API Keys**

2. Copy the example env file and fill in your values:

```bash
cp .env.example .env
```

```env
JELLYFIN_URL=https://your-jellyfin-server.com
JELLYFIN_API_KEY=your-api-key-here
JELLYFIN_USERNAME=your-username-here
```

The username is resolved to a user ID on first use. User-scoped API calls (playlists, watch state, item details, etc.) need it, because API key authentication doesn't support the `/Users/Me` endpoint.

### Access modes

`JELLYFIN_MCP_MODE` controls which tools exist at all. Tools outside the mode are never registered, so clients can't see or call them.

| Mode | Tools | Count |
|------|-------|-------|
| `read-only` | Only tools that read. Nothing on the server or any device can change. | 25 |
| `standard` *(default)* | Read tools, plus: scans and scheduled tasks; watch state and favorites; playlist and collection editing; metadata edits, refreshes and re-identification; artwork; subtitle downloads; and playback control on devices | 45 |
| `admin` | Everything in `standard`, plus the [admin tools](#administration-admin-mode-only) (server logs, plugins and updates, users and devices, server restart) and the [file tools](#file-management-admin-mode-only) (rename, merge, trash and restore) | 55 |
| `user` | For sharing with your Jellyfin users over HTTPS. Each person connects with their own Quick Connect link, and tools act only on their account: search and browse, shows, their watch state and favorites, their playlists, and their own devices. No API key. See [Sharing with your Jellyfin users](#sharing-with-your-jellyfin-users-user-mode). | 28 |

These counts are without Radarr and Sonarr. Each one adds tools once configured:
- **Radarr:** 5 read tools, 3 more in `standard`, and 4 more in `admin`.
- **Sonarr:** 6 read tools, 3 more in `standard`, and 4 more in `admin`.
- **Seerr:** 4 read tools and 3 more in `standard`. With Radarr or Sonarr also configured, their add tools move from `standard` to `admin` (see [Seerr](#seerr-optional)). In `user` mode Seerr adds 4 tools: search, request, and the caller's own requests and their status. `user` mode has no Radarr or Sonarr tools.

Every tool also carries MCP hints (`readOnlyHint`, `destructiveHint`, `idempotentHint`). Clients that honor them, such as Claude Code, can ask before running destructive tools: `delete_playlist`, `modify_playlist`, `delete_collection`, `modify_collection`, `update_item_metadata`, `apply_metadata_match`, `refresh_item_metadata`, `set_item_image`, `run_scheduled_task` and, in admin mode, `restart_server`, `rename_item_files` and `trash_duplicate`. With Radarr or Sonarr configured, `radarr_rename_movie`, `radarr_delete_movie`, `sonarr_rename_series`, `sonarr_delete_series` and the queue tools (`*_remove_from_queue`, `*_manual_import`) are destructive too. `set_user_data` isn't flagged destructive, because watch state and favorites can be set back. Marking an item unplayed does clear its resume position and play count.

## Running locally

```bash
uv run jellyfin-mcp
```

The server talks MCP over stdio by default, so an MCP client normally starts it for you. [Connecting a client](#connecting-a-client) shows where each client's config goes, both for a local install and for a server running on Docker or TrueNAS.

> Upgrading from 0.1: the server is now a package with a `jellyfin-mcp` command, and `jellyfin_mcp.py` is gone. Change `python jellyfin_mcp.py` to `jellyfin-mcp` (or `python -m jellyfin_mcp`) in any existing config.

## Development

```bash
uv sync            # includes the dev dependency group (pytest, respx)
uv run pytest -q
```

Unit tests in `tests/test_*.py` mock Jellyfin with respx and drive the tools through an in-memory MCP client.
- **CI:** they run on Python 3.11, 3.12 and 3.13 before every image build. CI runs with `FASTMCP_MCP_CAMELCASE_COMPAT=false`, and pytest fails on any `DeprecationWarning`, so a FastMCP upgrade that removes something breaks CI rather than the running server.
- **Live checks:** `tests/test_01_*.spec.md` through `tests/test_09_*.spec.md` are manual checks to run against a real server. The later ones change real data and say how to restore it.

## Running over the network (Docker / TrueNAS)

Set `MCP_TRANSPORT=http` and the server speaks MCP streamable HTTP at `http://<host>:8000/mcp` instead of stdio. The Docker image does this by default.

| Variable | Default | Purpose |
|----------|---------|---------|
| `JELLYFIN_URL` | — | Jellyfin base URL as reachable **from the container**, e.g. `http://192.168.1.50:8096` |
| `JELLYFIN_API_KEY` | — | Jellyfin API key |
| `JELLYFIN_USERNAME` | — | Jellyfin user for user-scoped calls |
| `MCP_AUTH_TOKEN` | *(empty)* | Shared secret; clients send `Authorization: Bearer <token>`. If empty, the endpoint is unauthenticated. |
| `JELLYFIN_MCP_MODE` | `standard` | `read-only`, `standard`, or `admin` (see [Access modes](#access-modes)) |
| `MCP_TRANSPORT` | `stdio` (`http` in Docker) | `stdio`, `http`, or `sse` |
| `MCP_HOST` / `MCP_PORT` / `MCP_PATH` | `0.0.0.0` / `8000` / `/mcp` | Listen address and endpoint path |
| `MCP_TLS_CERT` / `MCP_TLS_KEY` | *(empty)* | PEM certificate and key files; set both to serve HTTPS directly (see [HTTPS](#https)) |
| `MCP_PUBLIC_URL` | *(empty)* | `user` mode only: the `https://` address people reach the server at, e.g. `https://mcp.example.com` |
| `JELLYFIN_MCP_DATA_DIR` | `data` (`/data` in Docker) | `user` mode only: where personal links are stored |
| `MCP_CLIENT_IP_HEADER` | *(empty)* | `user` mode: header that carries each visitor's address, set by your proxy, e.g. `CF-Connecting-IP` behind Cloudflare. Used for the sign-in limits on `/connect`. |
| `JELLYFIN_VERIFY_SSL` | `true` | Set `false` only for an https Jellyfin with a self-signed certificate |
| `RADARR_URL` / `RADARR_API_KEY` | *(empty)* | Optional: enables the Radarr tools. Use the URL as reached from the container, including any URL base, e.g. `http://192.168.0.3:7878`. |
| `SONARR_URL` / `SONARR_API_KEY` | *(empty)* | Optional: enables the Sonarr tools, e.g. `http://192.168.0.3:8989`. |
| `SEERR_URL` / `SEERR_API_KEY` | *(empty)* | Optional: enables the Seerr tools, e.g. `http://192.168.0.3:5055`. |
| `ARR_VERIFY_SSL` | `true` | Set `false` only if Radarr, Sonarr or Seerr use https with a self-signed certificate |
| `JELLYFIN_MCP_PATH_MAP` | *(empty)* | File tools only: where Jellyfin's library paths are mounted in this container, as `jellyfin_path=container_path;…`. Leave empty when they're mounted at the same paths Jellyfin uses. |

`GET /health` returns `{"status":"ok"}` without auth and backs the image's `HEALTHCHECK`. On startup the container logs whether it reached Jellyfin and which version it found, so check the app logs first if tools fail.

In `standard` mode the tools can delete playlists and collections, rewrite metadata, start scans, and control playback on your devices. In `admin` mode they can also restart the server and, if media is mounted, rename and trash media files. So set `MCP_AUTH_TOKEN` (`openssl rand -hex 32`) and keep the port on your LAN or behind a VPN. Don't port-forward it to the internet. The token travels in plain text over HTTP, so to reach the server from outside your network, use a VPN or [HTTPS](#https). Use `JELLYFIN_MCP_MODE=read-only` for clients that should only look. To give other people access, don't share the token: run a second container in [`user` mode](#sharing-with-your-jellyfin-users-user-mode). To use your own admin server from Claude's web or mobile app, put a [Cloudflare MCP portal](#admin-access-from-claude-on-the-web-and-phone-cloudflare-mcp-portal) in front of it instead of exposing it.

### HTTPS

There are two ways to serve HTTPS:
- **Proxy or tunnel (recommended for the internet).** A Cloudflare Tunnel, Caddy, Traefik or Nginx Proxy Manager in front of port 8000 terminates TLS and renews certificates. `compose.users.yaml` runs a Cloudflare Tunnel, so no ports need to be opened.
- **Directly.** Mount a certificate and key into the container and set `MCP_TLS_CERT` and `MCP_TLS_KEY` to their paths. The server then speaks HTTPS on `MCP_PORT`, and the health check follows. You renew the certificate yourself and restart the container to load a new one.

Either way, clients connect to `https://…/mcp`.

### Admin access from Claude on the web and phone (Cloudflare MCP portal)

Claude's web, desktop and mobile apps add servers as custom connectors, which sign in with OAuth and can't send `MCP_AUTH_TOKEN`. A [Cloudflare MCP server portal](https://developers.cloudflare.com/cloudflare-one/access-controls/ai-controls/mcp-portals/) bridges the gap. Claude signs in to the portal through Cloudflare Access. The portal then calls your admin container over a Cloudflare Tunnel, sending `MCP_AUTH_TOKEN`. The container never gets a public address, and this server needs no changes.

1. **Reach the container privately.** In your Cloudflare Tunnel (the one from [user mode](#sharing-with-your-jellyfin-users-user-mode) works), add a private network route to the admin container, for example `192.168.0.3/32`. Don't give it a public hostname. Keep `MCP_AUTH_TOKEN` set; it's the portal's credential, and it guards the container on your LAN.
2. **Add the MCP server.** Go to **Zero Trust → Access → AI controls → MCP servers → Add an MCP server**:
   - **ID:** something without underscores, e.g. `jellyfin`. The portal names each tool `<id>_<tool>`, e.g. `jellyfin_scan_library`, and splits on the first underscore.
   - **URL:** the container's private address, e.g. `http://192.168.0.3:8000/mcp`.
   - **Routing:** turn on **Route traffic through Cloudflare Gateway**, so the portal reaches it through the tunnel.
   - **Authentication:** bearer, with your `MCP_AUTH_TOKEN`. If the dashboard doesn't offer bearer auth, set it through Cloudflare's API or Terraform (`auth_type: "bearer"`, with the token in `auth_credentials`).
   
   Cloudflare then connects and lists the tools; the server shows **Ready**.
3. **Create the portal.** Go to **AI controls → MCP server portals**. Give it its own hostname, e.g. `jf-admin.example.com`, and add the `jellyfin` server. In the portal's Access policy, allow only your own email, and set any login requirements here, such as two-factor. Cloudflare's docs note that requirements set on the server itself (two-factor, purpose justification, temporary access) aren't applied to calls through a portal. If Claude's sign-in fails with a redirect error, add `https://claude.ai/api/mcp/auth_callback` to the portal's allowed redirect URIs.
4. **Choose the remote tools.** In the portal, turn off anything you don't want reachable from your phone, such as `restart_server`, the file tools, and the Radarr/Sonarr delete, rename and import tools. Your LAN connection keeps them all.
5. **Add the connector.** In Claude, go to **Settings → Connectors → Add custom connector** and enter `https://jf-admin.example.com/mcp`. Claude opens Cloudflare's login; sign in with the account the policy allows.

Things to know:
- **Keep the container private.** Cloudflare warns that anyone who can reach an MCP server's own address bypasses the portal's policies. No public hostname and no port forward; `MCP_AUTH_TOKEN` is the last line of defense on your LAN.
- **Server instructions.** This server's instructions to the model (for example, request new titles through Seerr rather than adding them to Radarr/Sonarr) may not reach Claude through the portal. The `radarr_add_movie` / `sonarr_add_series` descriptions repeat that rule, so it still applies.
- **Plan and limits.** Portals are generally available to all Cloudflare customers. Check your Zero Trust plan's limits in Cloudflare's docs, including how long a tool call may run.
- **Claude Code on your LAN** keeps connecting to the container directly with `MCP_AUTH_TOKEN`, as before.

### Any Docker host

```bash
cp .env.example .env   # fill in JELLYFIN_* and MCP_AUTH_TOKEN
docker compose up -d --build
curl http://localhost:8000/health
```

### TrueNAS SCALE (24.10 or later)

TrueNAS custom apps pull an image, so get one into a registry first:

- **GHCR (easiest):** push this repo to GitHub. `.github/workflows/docker.yml` runs the tests, then builds `linux/amd64` and `linux/arm64` images and publishes `ghcr.io/<owner>/jellyfin-mcp-server:latest` on every push to `main`. Pull requests only check that the image builds. The package starts out private. Either make it public (GitHub → Packages → package settings → Change visibility) or add GHCR credentials under TrueNAS **Apps → Configuration → Manage Container Image Registries**.
- **Build on the NAS:** clone the repo onto a dataset, then run `sudo docker build -t jellyfin-mcp:latest .` from a TrueNAS shell and use `image: jellyfin-mcp:latest` with `pull_policy: never`.

Then go to **Apps → Discover Apps → ⋮ → Install via YAML** and paste:

```yaml
services:
  jellyfin-mcp:
    image: ghcr.io/safwyls/jellyfin-mcp-server:latest
    restart: unless-stopped
    ports:
      - "8000:8000"
    environment:
      JELLYFIN_URL: http://192.168.1.50:8096   # your Jellyfin host:port
      JELLYFIN_API_KEY: your-api-key
      JELLYFIN_USERNAME: your-username
      MCP_AUTH_TOKEN: your-long-random-token
      # JELLYFIN_MCP_MODE: read-only   # or admin; default standard
      # For the file tools (admin mode), also mount your media; see "Mounting media for the file tools".
```

If Jellyfin also runs as a TrueNAS app, use the NAS's LAN IP plus the web port shown in the Jellyfin app's settings (Jellyfin's own default is `8096`). Don't use `localhost`, which points at the MCP container itself.

To update after a new image is published, open the app in **Apps** and choose **Update** (or edit and save it), so TrueNAS pulls the new `latest` image.

### Mounting media for the file tools

The [file tools](#file-management-admin-mode-only) only work in `admin` mode, and only on folders mounted into this container. They need write access, and they're simplest when the folders are mounted at **the same paths the Jellyfin container uses**. Those paths differ between setups, so look yours up instead of copying the example below.
1. **Find Jellyfin's paths.** Use whichever is easiest:
   - Ask the server: the `list_libraries` tool returns each library's `locations`, such as `/movies` and `/tv`.
   - In Jellyfin, open **Dashboard → Libraries** and check each library's folders.
   - In TrueNAS, open the Jellyfin app's settings and note each storage entry's **host path** and **mount path**, for example `/mnt/tank/media/movies` → `/movies`.
2. **Add the same mounts to the MCP app,** with the same host path and the same mount path. Also run it as the same user and group as Jellyfin (TrueNAS apps default to `568:568`), so its renames have the same file permissions.

This example assumes Jellyfin uses `/movies` and `/tv`. Replace both sides with your own paths:

```yaml
services:
  jellyfin-mcp:
    image: ghcr.io/safwyls/jellyfin-mcp-server:latest
    user: "568:568"                     # same user and group as the Jellyfin app
    environment:
      JELLYFIN_MCP_MODE: admin
      # ...JELLYFIN_URL, JELLYFIN_API_KEY, JELLYFIN_USERNAME, MCP_AUTH_TOKEN as above
    volumes:
      # <host path on the NAS>:<the path Jellyfin uses>
      - /mnt/tank/media/movies:/movies
      - /mnt/tank/media/tv:/tv
```

Collection and playlist libraries, such as Jellyfin's internal `/config/data/collections`, hold no media files and don't need mounting.

On startup, the app log shows one line per library folder, saying whether it's `writable`, `read-only` or `NOT MOUNTED`. To check a single item, run `list_item_files` on it: `visible: true` means the container can see its file.

If you can't mount at Jellyfin's paths, map them instead. For example, with Jellyfin's `/movies` and `/tv` mounted at `/data/movies` and `/data/tv` in the MCP container: `JELLYFIN_MCP_PATH_MAP: "/movies=/data/movies;/tv=/data/tv"`.

Moves and trashing use plain renames, which don't work across filesystems. So the trash folder (`.jellyfin-mcp-trash`) sits inside each library folder, and a rename never moves a file to a different dataset. The trash folder contains a `.ignore` file, so Jellyfin skips it when scanning.

### Connecting Radarr and Sonarr

Add each app's address and API key to the MCP app's environment. Find the key in each app under **Settings → General → Security**. Use the NAS's LAN IP and the app's port, plus any URL base set in the app (**Settings → General → URL Base**):

```yaml
    environment:
      RADARR_URL: http://192.168.0.3:7878
      RADARR_API_KEY: your-radarr-api-key
      SONARR_URL: http://192.168.0.3:8989
      SONARR_API_KEY: your-sonarr-api-key
```

On startup, the app log shows `Connected to Radarr <version>` and `Connected to Sonarr <version>`, or the reason it couldn't connect. The mode line ends with `(with Radarr, Sonarr)`. Leave a service's two settings unset to turn its tools off. Setting only one of the two is refused at startup.

The Radarr and Sonarr tools don't need media mounted: they ask the apps to do the work. If you also use the file tools, mounted media is still required for files Radarr and Sonarr don't track.

### Connecting Seerr

Add Seerr's address and API key, which is under Seerr's **Settings → General**:

```yaml
    environment:
      SEERR_URL: http://192.168.0.3:5055
      SEERR_API_KEY: your-seerr-api-key
```

On startup, the log shows `Connected to Seerr <version>`. Requests made with the API key count as made by Seerr's admin user, unless a tool is given `user`. With Radarr and Sonarr also configured, `seerr_request_status` can report download progress as well as approval and availability.

## Sharing with your Jellyfin users (user mode)

A container with `JELLYFIN_MCP_MODE=user` gives each of your Jellyfin users their own MCP connection, for whichever assistant they use (Claude, ChatGPT, Claude Code and others). Run it next to your own admin or standard container.

**How people connect:**
1. They open `https://<your domain>/connect` and press **Get a Quick Connect code**.
2. They enter the code in any Jellyfin app they're signed into (profile or Settings → **Quick Connect**).
3. The page shows their personal link, `https://<your domain>/u/<secret>/mcp`, with setup steps for common assistants. They add it as a custom connector with no OAuth. Clients that can send headers can use `https://<your domain>/mcp` with the secret as a bearer token instead.

**What it can do:** each link carries that person's own Jellyfin sign-in, and the server holds no API key. Jellyfin applies their usual library access, parental controls and playlist ownership. There are 28 tools:
- search, browse and item details
- shows, seasons, episodes and next up
- their watch state, favorites and likes
- their playlists and instant mixes
- playback control on their own devices

With Seerr configured, they can also search, request titles in their own name, and follow their own requests. Seerr matches them by their Jellyfin account, so each person needs to have signed in to Seerr once. Their Seerr calls are made as them (Seerr's `X-API-User` header), so Seerr applies their own request permissions, quotas and auto-approve settings, not the API key's. Nothing else is offered: no scans, metadata edits, collections, scheduled tasks, Radarr/Sonarr, admin or file tools. Tools never take a `user` argument here, and sessions from other people are filtered out.

**Requirements:**
- Quick Connect enabled in Jellyfin (**Dashboard → General → Quick Connect**).
- A domain with HTTPS. The server refuses to start in `user` mode unless `MCP_PUBLIC_URL` starts with `https://`, because the links work like passwords.

**Deploying with a Cloudflare Tunnel (`compose.users.yaml`):** Cloudflare handles HTTPS, and the tunnel connects outward from your network, so you don't open any ports. Your domain needs to be on Cloudflare.

1. **Create the tunnel.** In the Cloudflare dashboard, go to **Zero Trust → Networks → Tunnels**, create a tunnel, and copy its token.
2. **Add a public hostname** to the tunnel: your domain (e.g. `mcp.example.com`) → service `HTTP`, URL `jellyfin-mcp-users:8000`.
3. **Put Access on `/connect` only.** Go to **Zero Trust → Access → Applications** and add a self-hosted application for your domain with the path `connect`. Give it an Allow policy listing your users' email addresses, and turn on the one-time PIN login method, so people get a code by email. Then only your people can start a Quick Connect sign-in, which stops strangers from getting codes to trick your users with. Don't protect the whole domain: assistants call `/u/…` and `/mcp` directly, and the link secret already guards those.
4. **Start it:**
   ```bash
   MCP_DOMAIN=mcp.example.com JELLYFIN_URL=http://192.168.1.50:8096 \
   CLOUDFLARE_TUNNEL_TOKEN=eyJ... docker compose -f compose.users.yaml up -d --build
   ```
5. **Check it.** Open `https://mcp.example.com/connect` in a private window. Cloudflare should ask for your email first. `https://mcp.example.com/health` should return `{"status":"ok"}` without asking.

Things to know with Cloudflare:
- **Visitors' addresses.** Cloudflare puts each visitor's address in the `CF-Connecting-IP` header and overwrites any value the visitor sends. The compose file sets `MCP_CLIENT_IP_HEADER: CF-Connecting-IP`, so `/connect` limits sign-ins per visitor: at most 3 waiting codes and 10 new codes per 10 minutes from one address. That header is only trustworthy when Cloudflare is the only way in. If you also publish the container's port, anyone who reaches that port can fake it.
- **Bot protection.** Claude's connectors call your server from Anthropic's servers. If they fail to connect, check **Security → Events** for blocked requests, and skip Bot Fight Mode or WAF challenges for `/u/` and `/mcp`.
- **Link secrets pass through Cloudflare,** because it terminates HTTPS.
- **On TrueNAS,** run this server as a second custom app with `JELLYFIN_MCP_MODE: user`, `JELLYFIN_URL`, `MCP_PUBLIC_URL`, `MCP_CLIENT_IP_HEADER` and a dataset mounted at `/data`. Point a cloudflared app or container at it. Don't port-forward it.

**With your own reverse proxy instead:** replace the `cloudflared` service with your proxy, publish the MCP container's port 8000, and proxy your domain to it. Streamable HTTP needs response buffering off, which Caddy and Traefik do by default; in Nginx Proxy Manager add `proxy_buffering off;`. Remove `MCP_CLIENT_IP_HEADER`, and instead set `FORWARDED_ALLOW_IPS` to the proxy's address (or `*` if only the proxy can reach the container). uvicorn then takes each visitor's address from `X-Forwarded-For`. Only do this if your proxy replaces any `X-Forwarded-For` a visitor sends, as Caddy does by default; otherwise visitors can fake their address. Without either setting, every visitor shares the proxy's address and the same limit.

**Looking after links:**
- **Storage.** Links are stored in `/data/links.json`. Keep that volume; without it everyone has to reconnect after an update. The file holds only a hash of each link's secret, so it can't be turned back into working links. It does hold each person's Jellyfin token, so keep it private.
- **Turning a link off.** The person can paste the link into the form at the bottom of `/connect`. An admin can delete the "Jellyfin MCP link" device in Jellyfin's dashboard; the server then drops the link the next time it's used.
- **Logs.** The server's own access log hides link secrets. If your proxy writes access logs, turn them off or scrub `/u/` paths, because the secret is part of the URL.

## Connecting a client

The examples use `http://truenas.local:8000/mcp`. Replace it with your server's address and port. Replace `your-long-random-token` with the container's `MCP_AUTH_TOKEN`. A wrong or missing token makes the client report a 401 (`Unauthorized`) error.

### Claude Code

Claude Code reads MCP servers from three places, depending on the scope:

| Scope | Where it's stored | Who sees it |
|-------|-------------------|-------------|
| `local` *(default for `claude mcp add`)* | `~/.claude.json`, under the current project | Only you, only in this project |
| `project` | `.mcp.json` at the project's root folder | Everyone who opens the project; meant to be committed |
| `user` | `~/.claude.json` | Only you, in every project |

`~/.claude.json` is in your home folder, which is `C:\Users\<you>\.claude.json` on Windows. Let `claude mcp add` write it rather than editing it by hand.

**Server on Docker/TrueNAS.** To use it from every project, run:

```bash
claude mcp add --scope user --transport http jellyfin http://truenas.local:8000/mcp --header "Authorization: Bearer your-long-random-token"
```

To share it with a project instead, create `.mcp.json` in that project's root folder. Leave the token out of the file: `${JELLYFIN_MCP_TOKEN}` is read from an environment variable, so the file can be committed safely.

```json
{
  "mcpServers": {
    "jellyfin": {
      "type": "http",
      "url": "http://truenas.local:8000/mcp",
      "headers": { "Authorization": "Bearer ${JELLYFIN_MCP_TOKEN}" }
    }
  }
}
```

**Local install (stdio).** This repo's own `.mcp.json` already registers the server, so opening Claude Code in this folder is enough. It reads `JELLYFIN_*` from `.env` in the repo folder. To use the local install from any project:

```bash
claude mcp add --scope user jellyfin -- uv run --project /path/to/jellyfin-mcp-server jellyfin-mcp
```

The `.env` file in `/path/to/jellyfin-mcp-server` is still used, whichever project you run Claude Code from.

**Check the connection** with `claude mcp list`, which shows Connected or Failed to connect for each server. Inside a session, use `/mcp`.

### Claude Desktop

Claude Desktop reads `claude_desktop_config.json`:

| OS | Location |
|----|----------|
| Windows | `%APPDATA%\Claude\claude_desktop_config.json` |
| macOS | `~/Library/Application Support/Claude/claude_desktop_config.json` |

To open it from the app, use **Settings** (from the Claude menu) → **Developer** → **Edit Config**. If the file already has an `mcpServers` block, add the `jellyfin` entry inside it. After saving, quit Claude Desktop completely (including from the system tray or menu bar) and start it again.

> Microsoft Store installs of Claude Desktop have been reported to read a copy of this file under `%LOCALAPPDATA%\Packages\Claude_*\LocalCache\Roaming\Claude\` instead. If your changes have no effect, check there.

The config file starts local programs (stdio servers), so a server on Docker/TrueNAS needs a small bridge.

**Server on Docker/TrueNAS** — via [`mcp-remote`](https://github.com/geelen/mcp-remote). This needs [Node.js](https://nodejs.org/) 18 or newer installed on the computer running Claude Desktop.

```json
{
  "mcpServers": {
    "jellyfin": {
      "command": "npx",
      "args": [
        "-y", "mcp-remote", "http://truenas.local:8000/mcp",
        "--allow-http",
        "--header", "Authorization:${AUTH_HEADER}"
      ],
      "env": { "AUTH_HEADER": "Bearer your-long-random-token" }
    }
  }
}
```

`--allow-http` lets `mcp-remote` use plain `http://` on your LAN. Put the token in `env` exactly as shown, with no space after `Authorization:`: Claude Desktop on Windows mangles arguments that contain spaces.

**Local install (stdio).** No Node.js needed. Use the full path to `uv` (find it with `where.exe uv` on Windows or `which uv` on macOS), because Claude Desktop may not see your shell's `PATH`. In JSON, Windows paths need doubled backslashes:

```json
{
  "mcpServers": {
    "jellyfin": {
      "command": "C:\\Users\\you\\.local\\bin\\uv.exe",
      "args": ["run", "--project", "C:\\Users\\you\\jellyfin-mcp-server", "jellyfin-mcp"],
      "env": {
        "JELLYFIN_URL": "http://192.168.1.50:8096",
        "JELLYFIN_API_KEY": "your-api-key",
        "JELLYFIN_USERNAME": "your-username"
      }
    }
  }
}
```

The `env` block can be left out if `.env` in the repo folder already has these values.

**Why not "custom connectors"?** Claude's **Customize → Connectors → Add custom connector** connects to the server from Anthropic's cloud, not from your computer. It needs a server that is publicly reachable over HTTPS on port 443, so it can't reach a LAN-only address like `http://truenas.local:8000`. Use the config file above instead.

### Other MCP clients

- **Clients that support streamable HTTP and custom headers:** point them at `http://truenas.local:8000/mcp` with the header `Authorization: Bearer your-long-random-token`.
- **Clients that only start local programs:** use the same `mcp-remote` bridge as Claude Desktop: `npx -y mcp-remote http://truenas.local:8000/mcp --allow-http --header "Authorization: Bearer your-long-random-token"`.
- **Local install:** have the client run `uv run --project /path/to/jellyfin-mcp-server jellyfin-mcp`.

## License

MIT
