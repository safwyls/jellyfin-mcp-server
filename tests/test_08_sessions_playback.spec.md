# Test Suite: Sessions and Remote Playback

Tools under test: `list_sessions`, `play_on_device`, `control_session`, `send_message`, plus `id` in `server_status(include="sessions")`

**Setup:** These tests act on a real device. Before starting, open a Jellyfin client that supports remote control, such as the web client in a browser tab, Android TV, or the mobile app. In the web client, check that remote control is allowed (it is by default). Use a short item for playback tests, such as a song or a trailer. Stop playback when finished.

**Run first:** the first test answers whether Jellyfin accepts remote-control commands from an API key (this server's auth) at all. If it fails with 400, 401 or 403, stop and report it. The remaining playback tests can't pass until that's solved.

---

## Suite: API-key remote control (run first)

### Test: a playstate command is accepted
- **Given** the web client is open and playing any item
- **When** I call `control_session(session="<web client device name>", action="pause")`
- **Then** the call succeeds and the web client pauses
- **If** it fails, record the exact error text, which comes from Jellyfin

---

## Suite: list_sessions

### Test: the open client is listed with its ID and capabilities
- **When** I call `list_sessions()`
- **Then** the open client appears with `id`, `device`, `client`, `user`, and `remote_control` true
- **And** a web or TV client lists `DisplayMessage` in `commands`

### Test: now playing details
- **Given** the client is playing something
- **When** I call `list_sessions()`
- **Then** its entry has `now_playing` with `name`, `position_seconds`, `progress_percent` and `paused`
- **And** `position_seconds` roughly matches the client's progress bar

### Test: controllable_only
- **When** I call `list_sessions(controllable_only=True)`
- **Then** every entry has `remote_control` true

### Test: server_status sessions carry IDs
- **When** I call `server_status(include="sessions")`
- **Then** each session has an `id` matching one from `list_sessions`

---

## Suite: play_on_device

### Test: play an item now
- **Given** a short item ID (song or trailer)
- **When** I call `play_on_device(session="<device name>", item_ids=<id>)`
- **Then** the client starts playing that item within a few seconds
- **And** `list_sessions` shows it under `now_playing`

### Test: queue next and resume position
- **When** I call `play_on_device(session=<id>, item_ids=<another song id>, mode="next")`
- **Then** `list_sessions` shows `queue_length` increased by one
- **When** I call `play_on_device(session=<id>, item_ids=<a movie id>, start_position_seconds=60)`
- **Then** the movie starts at about 1:00

### Test: device without remote control
- **Given** a session with `remote_control` false (for example a third-party player), if one is connected
- **When** I call `play_on_device(session=<that device>, item_ids=<id>)`
- **Then** an error says the device doesn't accept remote control

---

## Suite: control_session

### Test: pause, resume, seek
- **Given** something is playing
- **When** I call `control_session(session=<id>, action="pause")`, then `action="resume"`
- **Then** the client pauses, then resumes (`list_sessions` shows `paused` false/true accordingly)
- **When** I call `control_session(session=<id>, action="seek", position_seconds=30)`
- **Then** playback jumps to about 0:30

### Test: next / previous on a queue
- **Given** two or more items are queued
- **When** I call `control_session(session=<id>, action="next")`
- **Then** the next item plays

### Test: volume (TV and mobile clients)
- **Given** a client whose `commands` include `SetVolume`
- **When** I call `control_session(session=<id>, action="set_volume", volume=20)`
- **Then** the client volume changes and `list_sessions` shows `volume` 20
- **Given** a client without volume commands (often the web client)
- **When** I call `control_session(session=<that id>, action="volume_up")`
- **Then** an error says the device doesn't support it

### Test: stop
- **When** I call `control_session(session=<id>, action="stop")`
- **Then** playback stops and `now_playing` disappears from `list_sessions`

### Test: ambiguous device name
- **Given** two sessions whose device names share a word
- **When** I call `control_session(session="<shared word>", action="pause")`
- **Then** an error lists both sessions with their IDs

---

## Suite: send_message

### Test: message shows and times out
- **When** I call `send_message(session=<id>, text="[TEST] hello from MCP", timeout_seconds=5)`
- **Then** the message appears on the device and disappears after about 5 seconds

### Test: empty text is rejected
- **When** I call `send_message(session=<id>, text="  ")`
- **Then** an error says the text is empty and nothing is shown
