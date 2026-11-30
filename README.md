# Jellyfin MCP Server

An [MCP](https://modelcontextprotocol.io/) server that lets AI assistants manage a [Jellyfin](https://jellyfin.org/) media server, with optional Radarr, Sonarr, Seerr and Tunarr tools. Built with [FastMCP](https://github.com/PrefectHQ/fastmcp) 4. It runs locally over stdio, or as a Docker container that serves MCP over HTTP, for you on your LAN and, in `user` mode, for your Jellyfin users over HTTPS.

A fork of [AlphaGit/jellyfin-mcp-server](https://github.com/AlphaGit/jellyfin-mcp-server), adding the Docker deployment, access modes, user mode, and the tools beyond the original sixteen.

![Architecture: Claude's apps reach the user-mode and admin servers through Cloudflare (Access and a tunnel), and Claude Code reaches the admin server on the LAN. The user-mode server calls Jellyfin with each caller's token and Seerr as the caller. The admin server calls Jellyfin with the API key, Radarr/Sonarr, and the media folders.](docs/architecture.svg)

For an interactive version, with guided views and links to the source of each part, open [docs/architecture.html](docs/architecture.html) in a browser. GitHub only shows its source.

## What it can do

Every tool, with its level, hints and whether it's offered in `user` mode, is listed in [jellyfin_mcp/tools/README.md](jellyfin_mcp/tools/README.md).

| Area | Tools |
|------|-------|
| Libraries | List libraries, rescan all or one, item counts per type and library |
| Search and browse | Keyword search; browse by genre, person, studio, year, rating, watched or favorite; item details with streams and watch state; recently added; similar items; continue watching; find by quality ("4K movies", "1080p without HEVC", "no English subtitles") |
| TV shows | Next up, upcoming episodes, seasons and episodes with missing-episode markers |
| Watch state | Played, favorite, like or dislike for up to 200 items at once, or a whole season or series in one call |
| Playlists and collections | Create, rename, reorder, add and remove items, delete, instant mixes. Deleting checks the item really is a playlist or collection, and collections never touch media. |
| Metadata | Audit a library (unidentified items, missing overviews, posters or genres, duplicates, missing episodes), fix a wrong match, edit fields (locked so refreshes don't undo them), refresh, set artwork from a URL |
| Subtitles | Search and download (needs a subtitle plugin such as OpenSubtitles) |
| Playback | Who's watching what, play or queue on a device, pause, seek, volume, on-screen messages. Devices can be named ("pause the Living Room TV"). |
| Server | Scheduled tasks (list, run now, change schedule), server status and activity log |
| Admin *(admin mode)* | Server logs, plugins and updates, users and devices, restart (refuses while someone is watching unless forced) |
| Files *(admin mode)* | Inspect an item's files, rename to Jellyfin's naming, merge or split versions, move a duplicate to the trash, restore from the trash |
| Radarr / Sonarr *(optional)* | Look up and add, list by state (missing, below cutoff…), missing episodes, search now, change profile or monitoring, queue and calendar. In admin mode: rename, delete, manual import of stuck downloads, queue removal. |
| Seerr *(optional)* | Search, request (seasons, 4K, on behalf of a user), approve or decline, "is my request ready yet?" from approval through the download queue to Jellyfin, issues |
| Tunarr *(optional)* | Live-TV channels: what's on now and next, a channel's guide and programming, create and edit channels (name, number, logo…), add Jellyfin movies, episodes, whole shows, collections or playlists by item ID, or everything in a genre. Filler lists (commercials, bumpers) attached to channels, and breaks that start programs on the hour or half hour so the filler plays. In admin mode: delete a channel or filler list (dry run by default). |

Notes:
- **Per-user tools act as `JELLYFIN_USERNAME`** by default. Pass `user` to act on another account.
- **Destructive tools are marked as such** with MCP hints, so clients such as Claude Code can ask before running them.
- **File tools are careful.**
  - **Dry runs.** They're dry runs by default.
  - **Limits.** They stay inside the library folders (symlinks resolved), never overwrite, and undo completed steps if one fails.
  - **No deletion.** They never delete: duplicates go to a `.jellyfin-mcp-trash` folder in the same library, which Jellyfin skips.
  - **Radarr/Sonarr files.** They refuse files that Radarr or Sonarr tracks and point to that app's tool. If a configured app can't be reached, they refuse too.
- **Radarr and Sonarr tools accept Jellyfin item IDs**, as well as their own and TMDb/TVDb IDs. Their rename, delete and queue tools are dry runs by default, and deleting keeps files unless you pass `delete_files=true`.
- **With Seerr and Radarr/Sonarr both configured, new titles go through Seerr.** The model is told to use `seerr_request`, so Seerr's approvals and quotas apply. The direct add tools (`radarr_add_movie`, `sonarr_add_series`) move to admin mode.
- **Tunarr tools take Jellyfin item IDs.** `tunarr_add_to_channel` appends to a channel's programming, never replaces it, and skips items already on the channel. Tunarr only knows the Jellyfin libraries it syncs, so anything else is reported as not in Tunarr. Channels run by a slot schedule are left to Tunarr's web UI.
- **Filler plays in breaks.** On a channel you program by hand, Tunarr plays filler only in flex time. `tunarr_pad_channel` adds a break after each program so the next starts on the clock (like Tunarr's Pad Times), and `tunarr_set_channel_filler` attaches filler lists to one channel or `all`. Keep commercial clips in their own Jellyfin library (and enable it in Tunarr), then pass its ID to `tunarr_create_filler_list`.

## Access modes

`JELLYFIN_MCP_MODE` decides which tools exist. Tools outside the mode are never registered, so clients can't see or call them.

| Mode | What's included | Tools |
|------|-----------------|-------|
| `read-only` | Only tools that read | 25 |
| `standard` *(default)* | Plus scans and tasks, watch state, playlists and collections, metadata, artwork, subtitles, playback control | 45 |
| `admin` | Plus the admin and file tools | 55 |
| `user` | For [your Jellyfin users](#sharing-with-your-jellyfin-users-user-mode): each person connects with their own link, and tools act only on their account | 28 |

Configured services add tools:

| Service | `read-only` | `standard` | `admin` | `user` |
|---------|-------------|------------|---------|--------|
| Radarr | +5 | +8 | +12 | none |
| Sonarr | +6 | +9 | +13 | none |
| Seerr | +4 | +7 | +7 | +4 |
| Tunarr | +4 | +11 | +13 | none |

With Seerr and either Radarr or Sonarr configured, that app's add tool moves from `standard` to `admin`. Tunarr has no users or permissions of its own (its guide includes stealth channels and titles from every synced library), so its tools aren't offered in `user` mode.

## Quick start (local)

Needs Python 3.11+, [uv](https://docs.astral.sh/uv/), and a Jellyfin API key (**Administration → Advanced → API Keys** in the dashboard).

```bash
git clone https://github.com/safwyls/jellyfin-mcp-server.git
cd jellyfin-mcp-server
uv sync
cp .env.example .env   # set JELLYFIN_URL, JELLYFIN_API_KEY, JELLYFIN_USERNAME
uv run jellyfin-mcp    # MCP over stdio; normally your client starts this for you
```

`JELLYFIN_USERNAME` is resolved to a user ID on first use. API keys can't use `/Users/Me`, so per-user calls need it.

Claude Code picks the server up from this repo's `.mcp.json` when you open the folder. To use it from any project, see [Connecting a client](#connecting-a-client).

## Running in Docker or on TrueNAS

The image runs `MCP_TRANSPORT=http`: MCP streamable HTTP at `http://<host>:8000/mcp`. `GET /health` answers without auth and backs the container's health check. On startup the log shows what it reached (Jellyfin and its version, each configured service, each media folder), so check it first when something fails.

**Keep it private.** In `standard` and `admin` mode the tools change your server, and in `admin` mode they can also restart it and move media files.
- **LAN.** Set `MCP_AUTH_TOKEN` (`openssl rand -hex 32`) and keep the port on your LAN.
- **Outside your network.** To reach it from outside, use a VPN, [HTTPS](#https), or [Cloudflare Access](#claudes-web-and-mobile-apps-cloudflare-access).
- **Other people.** Don't share the token; run a [user-mode](#sharing-with-your-jellyfin-users-user-mode) container instead.

### Settings

| Variable | Default | Purpose |
|----------|---------|---------|
| `JELLYFIN_URL` | — | Jellyfin as reached **from the container**, e.g. `http://192.168.1.50:8096`. Not `localhost`, which is the container itself. |
| `JELLYFIN_API_KEY` / `JELLYFIN_USERNAME` | — | API key, and the user that per-user tools act as (not used in `user` mode) |
| `JELLYFIN_MCP_MODE` | `standard` | `read-only`, `standard`, `admin` or `user` |
| `MCP_AUTH_TOKEN` | *(empty)* | Clients send `Authorization: Bearer <token>`. Empty means no authentication. |
| `MCP_TRANSPORT` | `stdio` (`http` in Docker) | `stdio`, `http` or `sse` |
| `MCP_HOST` / `MCP_PORT` / `MCP_PATH` | `0.0.0.0` / `8000` / `/mcp` | Where it listens |
| `MCP_TLS_CERT` / `MCP_TLS_KEY` | *(empty)* | PEM files to serve HTTPS directly |
| `MCP_CF_ACCESS_TEAM` / `MCP_CF_ACCESS_AUD` | *(empty)* | Accept [Cloudflare Access](#claudes-web-and-mobile-apps-cloudflare-access) sign-ins (not in `user` mode) |
| `MCP_PUBLIC_URL` | *(empty)* | `user` mode: the `https://` address people use |
| `MCP_CLIENT_IP_HEADER` | *(empty)* | `user` mode: header your proxy sets to each visitor's address, e.g. `CF-Connecting-IP` |
| `JELLYFIN_MCP_DATA_DIR` | `data` (`/data` in Docker) | `user` mode: where personal links are stored |
| `RADARR_URL` / `RADARR_API_KEY` | *(empty)* | Enables the Radarr tools, e.g. `http://192.168.0.3:7878` (include any URL base) |
| `SONARR_URL` / `SONARR_API_KEY` | *(empty)* | Enables the Sonarr tools, e.g. `http://192.168.0.3:8989` |
| `SEERR_URL` / `SEERR_API_KEY` | *(empty)* | Enables the Seerr tools, e.g. `http://192.168.0.3:5055` |
| `TUNARR_URL` | *(empty)* | Enables the Tunarr tools, e.g. `http://192.168.0.3:8000` |
| `TUNARR_USERNAME` / `TUNARR_PASSWORD` | *(empty)* | Only if Tunarr runs with `TUNARR_BASIC_AUTH_USER` / `TUNARR_BASIC_AUTH_PASSWORD`: the same values |
| `JELLYFIN_VERIFY_SSL` / `ARR_VERIFY_SSL` | `true` | `false` only for https with a self-signed certificate (`ARR_VERIFY_SSL` covers Radarr, Sonarr, Seerr and Tunarr) |
| `JELLYFIN_MCP_PATH_MAP` | *(empty)* | File tools: `jellyfin_path=container_path;…` when media isn't mounted at Jellyfin's paths |

`.env.example` lists them all with comments. Radarr and Sonarr keys are under **Settings → General → Security** in each app. Seerr's is under **Settings → General**. Tunarr has no API key. A service with only one of its two settings is refused at startup.

### Docker

```bash
cp .env.example .env   # fill in JELLYFIN_* and MCP_AUTH_TOKEN
docker compose up -d --build
curl http://localhost:8000/health
```

### TrueNAS SCALE (24.10 or later)

The workflow in `.github/workflows/docker.yml` tests every push to `main`, then publishes `ghcr.io/safwyls/jellyfin-mcp-server:latest` for amd64 and arm64. A fork publishes its own image, which starts out private: make the package public, or add GHCR credentials under **Apps → Configuration → Manage Container Image Registries**. To build on the NAS instead, run `sudo docker build -t jellyfin-mcp:latest .` and use that image with `pull_policy: never`.

Install it from **Apps → Discover Apps → ⋮ → Install via YAML**:

```yaml
services:
  jellyfin-mcp:
    image: ghcr.io/safwyls/jellyfin-mcp-server:latest
    restart: unless-stopped
    ports:
      - "8000:8000"
    environment:
      JELLYFIN_URL: http://192.168.1.50:8096   # the NAS's LAN IP and Jellyfin's port
      JELLYFIN_API_KEY: your-api-key
      JELLYFIN_USERNAME: your-username
      MCP_AUTH_TOKEN: your-long-random-token
      # JELLYFIN_MCP_MODE: admin
```

TrueNAS doesn't fill in `${...}` variables, so put the values in directly. To update after a new image is published, open the app and choose **Update**, which pulls the new `latest`.

### Media for the file tools

The file tools need `admin` mode and Jellyfin's media folders mounted read-write, ideally **at the same paths Jellyfin uses**. To find those paths, use `list_libraries` (each library's `locations`), **Dashboard → Libraries**, or the Jellyfin app's storage settings in TrueNAS. Run the container as Jellyfin's user and group (TrueNAS apps use `568:568`), so renamed files keep their permissions:

```yaml
    user: "568:568"
    volumes:
      - /mnt/tank/media/movies:/movies   # host path : the path Jellyfin uses
      - /mnt/tank/media/tv:/tv
```

The startup log says whether each library folder is `writable`, `read-only` or `NOT MOUNTED`, and `list_item_files` shows `visible: true` for files the container can see. If you can't use Jellyfin's paths, map them: `JELLYFIN_MCP_PATH_MAP: "/movies=/media/movies;/tv=/media/tv"`. Keep media out of `/data`, which holds the server's own state.

Moves are plain renames, which don't cross filesystems. So each library folder gets its own trash folder, and nothing moves between datasets. Collection and playlist folders hold no media and don't need mounting. The Radarr and Sonarr tools don't need media mounted at all: they ask the apps to do the work.

## Remote access

### HTTPS

- **Proxy or tunnel (recommended):** a Cloudflare Tunnel, Caddy, Traefik or Nginx Proxy Manager in front of port 8000 handles certificates. Streamable HTTP needs response buffering off, which Caddy and Traefik do by default. In Nginx Proxy Manager, add `proxy_buffering off;`.
- **Directly:** mount a certificate and key and set `MCP_TLS_CERT` / `MCP_TLS_KEY`. You renew the certificate yourself and restart the container to load it.

### Claude's web and mobile apps (Cloudflare Access)

Claude's custom connectors connect from Anthropic's servers and sign in with OAuth, so they can't send `MCP_AUTH_TOKEN`. Put the server behind [Cloudflare Access](https://developers.cloudflare.com/cloudflare-one/access-controls/ai-controls/secure-mcp-servers/) with managed OAuth. Claude signs in through Access, and Access forwards each request with a JWT it signed (`Cf-Access-Jwt-Assertion`). The server checks that JWT against your team's public keys, its issuer and the application's AUD tag, so a forged header gets a 401.

1. **Hostname:** in your Cloudflare Tunnel, add a public hostname such as `jf-admin.example.com` pointing at the container (`http://192.168.0.3:8000`).
2. **Access application:** **Zero Trust → Access → Applications → Add → Self-hosted**:
   - Cover the whole hostname (no path).
   - Add an **Allow** policy for your email only, plus any login requirements such as two-factor.
   - Turn on **managed OAuth**.
   - Add `https://claude.ai/api/mcp/auth_callback` to its allowed redirect URIs.
3. **Server settings:**
   ```yaml
   MCP_CF_ACCESS_TEAM: myteam.cloudflareaccess.com   # Zero Trust → Settings
   MCP_CF_ACCESS_AUD: <the application's Application Audience (AUD) Tag>
   ```
   Keep `MCP_AUTH_TOKEN` as well, for Claude Code on your LAN. The startup log says `Accepting Cloudflare Access sign-ins from …`.
4. **Connector:** in Claude, go to **Settings → Connectors → Add custom connector**:
   - **URL:** `https://jf-admin.example.com/mcp`
   - **Authentication:** *Sign in now*
   - **OAuth client:** *Register automatically* (Access supports dynamic registration, not Claude's published identity)
   - Sign in with the email you allowed.

If tools fail with a 401 after signing in, the container log says why. `audience mismatch` means `MCP_CF_ACCESS_AUD` holds another application's tag: the log shows the tag Access actually used.

Everyone the Access policy allows gets this server's full tool set. To offer less over the web, point the hostname at a second container in `standard` mode, and keep `admin` on your LAN. To switch individual tools off instead, Cloudflare's [MCP server portals](https://developers.cloudflare.com/cloudflare-one/access-controls/ai-controls/mcp-portals/) can do that. They take more setup, though, and rename every tool with a server prefix.

## Sharing with your Jellyfin users (user mode)

A second container with `JELLYFIN_MCP_MODE=user` gives each of your Jellyfin users their own MCP connection, for whichever assistant they use.

1. They open `https://<your domain>/connect` and press **Get a Quick Connect code**.
2. They approve the code in a Jellyfin app they're signed into (profile or Settings → **Quick Connect**).
3. The page shows their personal link, `https://<your domain>/u/<secret>/mcp`, with setup steps. They add it as a custom connector with no sign-in. Clients that send headers can instead use `/mcp` with the secret as a bearer token.

**What they get.** Every call runs with that person's own Jellyfin sign-in, and the server holds no API key, so Jellyfin applies their library access, parental controls and playlist ownership. They get 28 tools:
- search, browse and details
- shows and next up
- their own watch state and playlists
- playback on their own devices

With Seerr configured they can also request titles and follow their own requests. Each person has to have signed in to Seerr once. Their calls go to Seerr as them, so Seerr applies their own permissions, quotas and auto-approve.

They get no scans, metadata edits, collections, tasks, Radarr/Sonarr, admin or file tools. Tools never take a `user` argument here, and other people's sessions are hidden.

**Requirements:** Quick Connect enabled (**Dashboard → General → Quick Connect**), and HTTPS. The server refuses to start in `user` mode unless `MCP_PUBLIC_URL` is `https://`, because links work like passwords.

### Deploying with a Cloudflare Tunnel

`compose.users.yaml` runs the server next to `cloudflared`, so you don't open any ports:

1. **Tunnel:** **Zero Trust → Networks → Tunnels**: create a tunnel and copy its token. Add a public hostname, e.g. `mcp.example.com`, with service `HTTP` and URL `jellyfin-mcp-users:8000`.
2. **Access on `/connect` only:**
   - Add a self-hosted Access application for your domain with the path `connect`.
   - Give it an Allow policy listing your users' emails, with the one-time PIN login method.
   - That way only your people can start a sign-in, so strangers can't get codes to trick your users with.
   - Leave the rest of the domain open: assistants call `/u/…` and `/mcp` directly, and the link secret guards those. If a wider Access app (such as a wildcard) also covers the host, add a **Bypass** app for the hostname.
3. **Start:**
   ```bash
   MCP_DOMAIN=mcp.example.com JELLYFIN_URL=http://192.168.1.50:8096 \
   CLOUDFLARE_TUNNEL_TOKEN=eyJ... docker compose -f compose.users.yaml up -d --build
   ```
4. **Check:**
   - In a private window, `/connect` should ask for your email.
   - `/health` should return `{"status":"ok"}`.
   - `/mcp` without a token should get a 401 from the server, not a Cloudflare login.

**On TrueNAS,** install it as a second custom app with `JELLYFIN_MCP_MODE: user`, `JELLYFIN_URL`, `MCP_PUBLIC_URL`, `MCP_CLIENT_IP_HEADER: CF-Connecting-IP`, and a dataset mounted at `/data` that its user can write. Leave out the API key and `MCP_AUTH_TOKEN`. If your `cloudflared` runs in a separate app, publish a port for the tunnel to reach, but don't port-forward it.

**Sign-in limits.** `/connect` allows each visitor at most 3 waiting codes and 10 new codes per 10 minutes. Behind Cloudflare it reads the visitor's address from `CF-Connecting-IP`, which Cloudflare overwrites, so it can't be faked as long as Cloudflare is the only way in. Don't trust Cloudflare's `X-Forwarded-For`: it appends to whatever the visitor sent.

**With another proxy instead,** leave `MCP_CLIENT_IP_HEADER` unset. Set `FORWARDED_ALLOW_IPS` to the proxy's address (or `*` if only the proxy can reach the container), and do that only if the proxy replaces any `X-Forwarded-For` the visitor sends, as Caddy does. If Claude's connectors fail behind Cloudflare, check **Security → Events** for bot or WAF blocks on `/u/` and `/mcp`.

**Looking after links:**
- **Storage:** links are kept in `/data/links.json`, so keep that volume.
  - It stores only a hash of each link's secret, which can't be turned back into a link.
  - It also holds each person's Jellyfin token, so keep it private and backed up.
- **Turning one off:** the person can paste their link into the form on `/connect`. You can delete their "Jellyfin MCP link" device in Jellyfin.
- **Logs:** the server's access log shows link paths as `/u/***`. If your proxy logs paths, turn that off, because the secret is part of the URL.

## Connecting a client

The examples use `http://truenas.local:8000/mcp` and `your-long-random-token`. Replace them with your server's address and its `MCP_AUTH_TOKEN`. A 401 (`Unauthorized`) means a wrong or missing token.

### Claude Code

```bash
claude mcp add --scope user --transport http jellyfin http://truenas.local:8000/mcp --header "Authorization: Bearer your-long-random-token"
```

`--scope user` makes it available in every project. To share it with one project instead, commit a `.mcp.json` in that project that reads the token from an environment variable:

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

For a local install, use `claude mcp add --scope user jellyfin -- uv run --project /path/to/jellyfin-mcp-server jellyfin-mcp`. It still reads that folder's `.env`. Check connections with `claude mcp list`, or `/mcp` inside a session.

### Claude Desktop

Edit `claude_desktop_config.json` via **Settings → Developer → Edit Config**. It lives at `%APPDATA%\Claude\` on Windows and `~/Library/Application Support/Claude/` on macOS. Microsoft Store installs may use a copy under `%LOCALAPPDATA%\Packages\Claude_*\LocalCache\Roaming\Claude\`. Quit Claude completely and restart it after saving.

The config file only starts local programs, so reach a Docker or TrueNAS server through [`mcp-remote`](https://github.com/geelen/mcp-remote), which needs Node.js 18+:

```json
{
  "mcpServers": {
    "jellyfin": {
      "command": "npx",
      "args": ["-y", "mcp-remote", "http://truenas.local:8000/mcp", "--allow-http",
               "--header", "Authorization:${AUTH_HEADER}"],
      "env": { "AUTH_HEADER": "Bearer your-long-random-token" }
    }
  }
}
```

Keep the token in `env` with no space after `Authorization:`, because Claude Desktop on Windows mangles arguments with spaces. For a local install, use the full path to `uv` as the command, with `"args": ["run", "--project", "C:\\path\\to\\jellyfin-mcp-server", "jellyfin-mcp"]`.

### Claude on the web and phone

Custom connectors connect from Anthropic's cloud, so they can't reach a LAN address. Use [Cloudflare Access](#claudes-web-and-mobile-apps-cloudflare-access) for your own server, and personal links from [user mode](#sharing-with-your-jellyfin-users-user-mode) for everyone else.

### Other clients

Point clients that speak streamable HTTP at `/mcp` with the header `Authorization: Bearer <token>`. For clients that only start local programs, use `npx -y mcp-remote http://truenas.local:8000/mcp --allow-http --header "Authorization: Bearer <token>"`, or `uv run --project /path/to/jellyfin-mcp-server jellyfin-mcp` for a local install.

## Development

```bash
uv sync          # includes pytest and respx
uv run pytest -q
```

Unit tests mock Jellyfin with respx and drive the tools through an in-memory MCP client.
- **CI.** They run on Python 3.11 to 3.13 before every image build. They run with `FASTMCP_MCP_CAMELCASE_COMPAT=false`, and pytest fails on any `DeprecationWarning`, so a FastMCP upgrade that removes something breaks CI rather than the running server.
- **Live specs.** `tests/test_01_*.spec.md` through `tests/test_14_*.spec.md` are manual checks against a real server. Those that change data say how to restore it.

`CLAUDE.md` describes the code layout and the rules for adding tools.

## License

MIT, see [LICENSE](LICENSE). This project started as a fork of Alpha's Jellyfin MCP server (March 2026), whose copyright notice the license keeps.
