# Test Suite: User Mode (personal Quick Connect links)

Tools under test: the `/connect` page and flow, personal links, and the 28 user-mode tools (32 with Seerr)

**Setup:**
- Quick Connect is enabled in Jellyfin (Dashboard → General → Quick Connect).
- Run a second server with `JELLYFIN_MCP_MODE=user`, `MCP_TRANSPORT=http`, `JELLYFIN_URL`, and `MCP_PUBLIC_URL`. For a local check, `MCP_PUBLIC_URL=http://localhost:<port>` is allowed. Don't set `JELLYFIN_API_KEY`.
- Have two Jellyfin accounts: your own and a non-admin test user who can't see at least one library.
- Leave the admin server alone; nothing here changes its settings.

---

## Suite: startup

### Test: user mode refuses unsafe settings
- **When** I start it with `MCP_PUBLIC_URL=http://mcp.example.com`
- **Then** it exits with "MCP_PUBLIC_URL must start with https://"
- **When** I start it with `MCP_AUTH_TOKEN` set
- **Then** it exits with "MCP_AUTH_TOKEN doesn't apply in user mode"

### Test: startup log
- **Then** the log shows "Connected to Jellyfin <version>" (from the public info route), "User mode: N personal link(s)", and "Mode 'user': 28 tools enabled"

---

## Suite: connecting

### Test: Quick Connect sign-in
- **When** I open `<MCP_PUBLIC_URL>/connect` and press "Get a Quick Connect code"
- **Then** a 6-digit code appears
- **When** I enter it in a Jellyfin app signed in as the test user and authorize
- **Then** within a few seconds the page says "Connected as <test user>" and shows a `/u/jfmcp_.../mcp` link
- **And** the test user's Jellyfin devices list a "Jellyfin MCP link" device

### Test: the link works in a client
- **When** I add the link as an MCP server (`claude mcp add --transport http jf-user "<link>"`)
- **Then** it lists 28 tools (32 with Seerr), and none has a `user` argument
- **And** the same secret works as `Authorization: Bearer <secret>` on `<MCP_PUBLIC_URL>/mcp`
- **And** `<MCP_PUBLIC_URL>/mcp` with no token returns 401

### Test: sign-ins are limited per address
- **When** I press "Get a Quick Connect code" 11 times within 10 minutes from one address
- **Then** the 11th fails with "Too many codes requested from this address", and a second device on another network can still get a code
- **And** behind Cloudflare, the limit applies per visitor, not to everyone at once (`MCP_CLIENT_IP_HEADER=CF-Connecting-IP`), and sending a made-up `X-Forwarded-For` or `CF-Connecting-IP` doesn't get around it

### Test: Cloudflare Access guards /connect only (Cloudflare deployment)
- **When** I open `<MCP_PUBLIC_URL>/connect` in a private window, or `POST <MCP_PUBLIC_URL>/connect/start` with curl
- **Then** Cloudflare asks for an allowed email first (curl gets Cloudflare's login redirect or a 403, not a code)
- **And** `<MCP_PUBLIC_URL>/health`, `/mcp` and the personal link answer without Cloudflare's login (`/mcp` with 401 from this server)

### Test: secrets stay out of logs
- **Then** the server's access log shows requests as `/u/***/mcp`

---

## Suite: acting as the user

### Test: libraries and search follow the user's access
- **When** I call `list_libraries()` through the test user's link
- **Then** it lists only the libraries the test user can see, with no folder paths
- **When** I call `search_media(query=<a title only in a hidden library>)`
- **Then** it finds nothing

### Test: watch state lands on the right account
- **When** I call `set_user_data(item_ids=<a movie>, favorite=true)` through the link
- **Then** the movie is a favorite for the test user in Jellyfin, and not for my own account
- **Then** set it back with `favorite=false`

### Test: playlists are the user's own
- **When** I call `create_playlist(name="MCP user test")`, then `list_playlists()`
- **Then** the new playlist is listed, and my own private playlists aren't
- **When** I call `delete_playlist(<its id>)`
- **Then** it's gone (if Jellyfin refuses with 403, note it: deleting needs the user's content-deletion permission)

### Test: only the user's own devices
- **Given** my own account is playing something on one device, and the test user has a client open
- **When** I call `list_sessions()` through the link
- **Then** only the test user's sessions are listed, and no "Jellyfin MCP link" session
- **When** I call `control_session(session=<my device name>, action="pause")`
- **Then** it fails with "No active session matches"

### Test: Seerr requests in the user's name (with Seerr configured)
- **Given** the test user has signed in to Seerr once with Jellyfin
- **When** I call `seerr_request(media_type="movie", tmdb_id=<a title not yet requested>)`
- **Then** Seerr shows the request made by the test user, under their quota
- **And** it waits for approval, unless the test user has auto-approve in Seerr (the API key's admin auto-approve doesn't apply)
- **When** I call `seerr_list_requests(filter="all")`
- **Then** only the test user's requests are listed
- **When** I call `seerr_request_status(<someone else's request id>)`
- **Then** it fails with "isn't one of yours"
- **Then** delete the test request in Seerr

---

## Suite: turning links off

### Test: revoke from the page
- **When** I paste the link into "Turn off a link" on `/connect`
- **Then** it says "Link turned off", the "Jellyfin MCP link" device disappears from the test user's devices, and the client gets 401

### Test: revoke from Jellyfin
- **Given** a fresh link for the test user
- **When** I delete its "Jellyfin MCP link" device in the Jellyfin dashboard and call any tool through the link
- **Then** the call fails with "Jellyfin no longer accepts this link's sign-in", and the next request gets 401
