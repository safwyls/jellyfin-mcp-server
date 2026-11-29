# Test Suite: Tunarr

Tools under test: `tunarr_list_channels`, `tunarr_guide`, `tunarr_channel_programming`, `tunarr_create_channel`, `tunarr_update_channel`, `tunarr_add_to_channel`, `tunarr_delete_channel`

**Setup:**
- **Configure Tunarr.** Set `TUNARR_URL` on the MCP app: Tunarr's address as the container reaches it, such as `http://192.168.0.3:8000`. If Tunarr runs with `TUNARR_BASIC_AUTH_USER` / `TUNARR_BASIC_AUTH_PASSWORD`, set `TUNARR_USERNAME` / `TUNARR_PASSWORD` to the same values.
- **Check the startup log.** It should show `Connected to Tunarr <version>`, and the mode line should list Tunarr.
- **Tunarr needs this Jellyfin as a media source** (Tunarr's **Settings → Media Sources**), with at least the TV and movie libraries enabled and scanned.

**Use a test channel** created by these tests. Leave existing channels alone, apart from reading them. Delete the test channel at the end.

---

## Suite: read-only

### Test: list channels
- **When** I call `tunarr_list_channels()`
- **Then** the numbers, names, program counts and groups match Tunarr's **Channels** page
- **And** a channel someone is watching shows `viewers`

### Test: now and next
- **When** I call `tunarr_guide()`
- **Then** each channel's `now` matches what Tunarr's **Guide** shows airing now, and `next` the one after
- **And** programs from Jellyfin have a `jellyfin_item_id` that `get_item_details` opens

### Test: one channel's guide
- **When** I call `tunarr_guide(channel=<a channel number>, hours=3)`
- **Then** the programs cover the next 3 hours, the first has `on_now: true`, and the times match Tunarr's guide

### Test: programming
- **When** I call `tunarr_channel_programming(channel=<a channel number>, limit=10)`
- **Then** the items match the start of the channel's programming in Tunarr's channel editor, with `next_offset` when there are more
- **And** a channel using time or random slots shows `schedule`

---

## Suite: test channel (standard mode)

### Test: create
- **When** I call `tunarr_create_channel(name="MCP Test")`
- **Then** a new channel appears in Tunarr, numbered one above the highest, with Tunarr's default transcode config
- **When** I call it again with that number
- **Then** it's refused as taken

### Test: add a show and a movie
- **Given** a show's Jellyfin ID and a movie's (from `search_media`)
- **When** I call `tunarr_add_to_channel(channel="MCP Test", jellyfin_item_ids="<show>,<movie>", dry_run=True)`
- **Then** `would_add` is the show's episode count plus one, and nothing changes in Tunarr
- **When** I call it without `dry_run`
- **Then** Tunarr's channel editor lists the episodes in order, then the movie, and `total_items` matches
- **When** I call it once more
- **Then** nothing is added and `already_on_channel` counts them all

### Test: items Tunarr doesn't have
- **Given** an item from a library that isn't enabled in Tunarr
- **When** I add it with `dry_run=True`
- **Then** it's listed in `not_in_tunarr` with a note on enabling the library

### Test: slot-scheduled channels are refused
- **Given** a channel that uses time or random slots
- **When** I call `tunarr_add_to_channel` on it with `dry_run=True`
- **Then** it's refused with a message pointing to Tunarr's slot editor, and the channel is unchanged

### Test: edit
- **When** I call `tunarr_update_channel(channel="MCP Test", name="MCP Test 2", stealth=True)`
- **Then** Tunarr shows the new name and stealth, and the channel's programming, fillers and start time are unchanged

---

## Suite: breaks and filler (test channel)

### Test: breaks
- **When** I call `tunarr_pad_channel(channel="MCP Test 2", minutes=30)`
- **Then** it's a dry run reporting the breaks and their average length, plus a note that the channel has no filler list yet
- **When** I call it with `dry_run=False`
- **Then** Tunarr's guide shows each program starting on :00 or :30, with flex between them
- **When** I call it again
- **Then** the lineup is the same: earlier breaks were replaced, not added to

### Test: filler list
- **Given** a short clip or a small folder of clips in a Jellyfin library that Tunarr syncs
- **When** I call `tunarr_create_filler_list(name="MCP Test Filler", jellyfin_item_ids="<clip or folder ID>")`
- **Then** it appears in Tunarr's **Filler** page with those items, and `tunarr_list_filler_lists()` lists it with no channels
- **When** I call `tunarr_update_filler_list(filler_list="MCP Test Filler", add_jellyfin_item_ids="<another clip>")`, then remove that clip again
- **Then** Tunarr shows the item count going up and back down

### Test: filler on a channel
- **When** I call `tunarr_set_channel_filler(channels="MCP Test 2", filler_list="MCP Test Filler", cooldown_minutes=5)`
- **Then** the channel's **Flex** settings in Tunarr list the filler list, and `tunarr_list_filler_lists()` shows channel 3 using it
- **When** I watch the channel across a break
- **Then** clips from the list play in the break
- **When** I call it with `remove=True`
- **Then** the channel no longer lists it, and nothing else on the channel changed

### Test: delete the filler list (admin mode)
- **When** I call `tunarr_delete_filler_list(filler_list="MCP Test Filler")`
- **Then** it's a dry run listing the channels that use it
- **When** I call it with `dry_run=False`
- **Then** the list is gone from Tunarr

---

## Suite: delete (admin mode)

### Test: delete the test channel
- **When** I call `tunarr_delete_channel(channel="MCP Test 2")`
- **Then** it's a dry run showing the channel, and the channel is still there
- **When** I watch the channel on a device and call it with `dry_run=False`
- **Then** it's refused because of the viewer
- **When** I stop watching (or pass `force=True`) and call it with `dry_run=False`
- **Then** the channel is gone from Tunarr's channels and guide, and the media is still in Jellyfin
