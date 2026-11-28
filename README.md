# Jellyfin MCP Server

An [MCP](https://modelcontextprotocol.io/) server that lets AI assistants manage a [Jellyfin](https://jellyfin.org/) media server. Built with [FastMCP](https://github.com/jlowin/fastmcp) and designed for use with [Claude Code](https://docs.anthropic.com/en/docs/claude-code), but compatible with any MCP client.

## Capabilities

### Library Management
- **List libraries** — enumerate all configured libraries (Movies, Music, Shows, Books, etc.)
- **Scan libraries** — trigger a full rescan or rescan a specific library

### Search & Browse
- **Search media** — find items by keyword with optional type filtering (Audio, MusicAlbum, MusicArtist, Movie, Series, Episode, Book)
- **Browse library** — paginated browsing with configurable sorting (by name, date added, rating, year, etc.)
- **Get item details** — full metadata for any item including genres, tags, people, file path, bitrate, and provider IDs
- **Get recent items** — recently added content, sorted newest first
- **Find similar items** — discover related content based on a given item

### Playlist Management
- **List, create, and delete playlists**
- **Modify playlists** — add and remove items in a single operation
- **Inspect playlist contents** — includes playlist-item IDs needed for removal

### Scheduled Tasks
- **List scheduled tasks** — see all tasks with their current state and progress percentage
- **Run tasks on demand** — trigger any scheduled task immediately (library scans, lyrics downloads, etc.)

### Server Monitoring
- **Server status** — version info, active sessions (with now-playing), scheduled task states, and recent activity log — all in a single configurable call

## Requirements

- Python 3.10+
- [uv](https://docs.astral.sh/uv/) (recommended) or pip
- A Jellyfin server with an API key

## Installation

```bash
git clone https://github.com/AlphaGit/jellyfin-mcp-server.git
cd jellyfin-mcp-server
uv sync
```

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

The username is resolved to a user ID at startup. This is required for user-scoped API calls (playlists, item details, etc.) since API key authentication doesn't support the `/Users/Me` endpoint.

## Usage with Claude Code

The repository includes a `.mcp.json` that registers the server automatically. Just open Claude Code in the project directory and restart — the tools will be available immediately.

To use this server from a different project, add it to that project's `.mcp.json`:

```json
{
  "mcpServers": {
    "jellyfin": {
      "type": "stdio",
      "command": "uv",
      "args": ["run", "--project", "/path/to/jellyfin-mcp-server", "python", "jellyfin_mcp.py"]
    }
  }
}
```

## Usage with other MCP clients

Run the server directly:

```bash
uv run python jellyfin_mcp.py
```

The server communicates over stdio using the MCP protocol by default.

## Running over the network (Docker / TrueNAS)

Set `MCP_TRANSPORT=http` and the server speaks MCP streamable HTTP at `http://<host>:8000/mcp` instead of stdio. The Docker image does this by default.

| Variable | Default | Purpose |
|----------|---------|---------|
| `JELLYFIN_URL` | — | Jellyfin base URL as reachable **from the container**, e.g. `http://192.168.1.50:8096` |
| `JELLYFIN_API_KEY` | — | Jellyfin API key |
| `JELLYFIN_USERNAME` | — | Jellyfin user for user-scoped calls |
| `MCP_AUTH_TOKEN` | *(empty)* | Shared secret; clients send `Authorization: Bearer <token>`. If empty, the endpoint is unauthenticated. |
| `MCP_TRANSPORT` | `stdio` (`http` in Docker) | `stdio`, `http`, or `sse` |
| `MCP_HOST` / `MCP_PORT` / `MCP_PATH` | `0.0.0.0` / `8000` / `/mcp` | Listen address and endpoint path |
| `JELLYFIN_VERIFY_SSL` | `true` | Set `false` only for an https Jellyfin with a self-signed certificate |

`GET /health` returns `{"status":"ok"}` without auth and backs the image's `HEALTHCHECK`.

The tools can delete playlists and kick off scans, so set `MCP_AUTH_TOKEN` (`openssl rand -hex 32`) and keep the port on your LAN or behind a VPN. Don't port-forward it to the internet.

### Any Docker host

```bash
cp .env.example .env   # fill in JELLYFIN_* and MCP_AUTH_TOKEN
docker compose up -d --build
curl http://localhost:8000/health
```

### TrueNAS SCALE (24.10 or later)

TrueNAS custom apps pull an image, so get one into a registry first:

- **GHCR (easiest):** push this repo to GitHub. `.github/workflows/docker.yml` builds `linux/amd64` and `linux/arm64` images and publishes `ghcr.io/<owner>/jellyfin-mcp-server:latest` on every push to `main`. The package starts out private. Either make it public (GitHub → Packages → package settings → Change visibility) or add GHCR credentials under TrueNAS **Apps → Configuration → Manage Container Image Registries**.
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
```

If Jellyfin also runs as a TrueNAS app, use the NAS's LAN IP plus Jellyfin's published port (usually `8096`, or `30013` for the catalog app). Don't use `localhost`, which points at the MCP container itself.

### Connecting a client

Claude Code (`.mcp.json` in any project, or `claude mcp add`):

```json
{
  "mcpServers": {
    "jellyfin": {
      "type": "http",
      "url": "http://truenas.local:8000/mcp",
      "headers": { "Authorization": "Bearer your-long-random-token" }
    }
  }
}
```

```bash
claude mcp add --transport http jellyfin http://truenas.local:8000/mcp --header "Authorization: Bearer your-long-random-token"
```

For a client that only speaks stdio, bridge it with [`mcp-remote`](https://www.npmjs.com/package/mcp-remote): `npx mcp-remote http://truenas.local:8000/mcp --allow-http --header "Authorization: Bearer ..."`.

## License

MIT
