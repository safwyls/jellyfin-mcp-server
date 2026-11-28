# Test Suite: Admin Tools

Tools under test: `read_server_log`, `list_plugins`, `list_users_and_devices`, `restart_server`

**Setup:** Run the server with `JELLYFIN_MCP_MODE=admin`. In any other mode these tools aren't registered. The first test checks that. Run the `restart_server` tests last, at a time when a restart is fine.

---

## Suite: mode gating

### Test: admin tools are hidden outside admin mode
- **Given** the server runs with `JELLYFIN_MCP_MODE=standard`
- **Then** the tool list has none of `read_server_log`, `list_plugins`, `list_users_and_devices`, `restart_server`
- **Given** the server runs with `JELLYFIN_MCP_MODE=admin`
- **Then** all four are listed, and the startup log says "Mode 'admin': 47 tools enabled"

---

## Suite: read_server_log

### Test: newest log tail
- **When** I call `read_server_log()`
- **Then** `log` is the newest entry in `available_logs`, `text` has up to 100 lines, and the last line is recent

### Test: errors only, with stack traces
- **When** I call `read_server_log(min_level="error", lines=200)`
- **Then** every line starting with "[" has level `[ERR]` or `[FTL]`
- **And** stack-trace lines appear directly under their error line

### Test: find a scan problem
- **Given** I trigger `scan_library(<a library id>)` and wait for it to finish
- **When** I call `read_server_log(contains="<library folder name>")`
- **Then** the result shows the scan's entries for that folder

### Test: older log and bad name
- **When** I call `read_server_log(name=<second name in available_logs>)`
- **Then** `log` is that name
- **When** I call `read_server_log(name="nope.log")`
- **Then** an error lists the recent log names

---

## Suite: list_plugins

### Test: installed plugins and updates
- **When** I call `list_plugins()`
- **Then** each plugin has `name`, `version`, `status` and `id`, and built-in ones are marked `bundled`
- **And** `update_check` is "ok", or starts with "failed:" if the server can't reach the plugin repositories
- **And** each plugin with `update_available` matches what Dashboard > Plugins > Catalog shows as updatable

### Test: skip the update check
- **When** I call `list_plugins(check_updates=False)`
- **Then** there is no `update_check` key and the call returns quickly

---

## Suite: list_users_and_devices

### Test: users
- **When** I call `list_users_and_devices(include="users")`
- **Then** every Jellyfin user is listed with `admin`, `disabled`, `remote_access`, `has_password`, and dates
- **And** the configured `JELLYFIN_USERNAME` is among them

### Test: devices
- **When** I call `list_users_and_devices(include="devices")`
- **Then** devices match Dashboard > Devices, with `app`, `app_version`, `last_user` and `last_active`

---

## Suite: restart_server (run last)

### Test: refuses while someone is playing
- **Given** a client is playing something
- **When** I call `restart_server()`
- **Then** an error names who is playing on which device, and the server keeps running (`server_status()` still answers)

### Test: restart when idle
- **Given** nothing is playing
- **When** I call `restart_server()`
- **Then** the result says Jellyfin is restarting
- **And** tools fail with "Can't reach Jellyfin" for a short time
- **And** within about a minute `server_status()` answers again and `has_pending_restart` is false
