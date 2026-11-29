# Test Suite: Radarr and Sonarr

Tools under test: every `radarr_*` and `sonarr_*` tool, plus `rename_item_files` / `trash_duplicate` deferring to them

**Setup:** set `RADARR_URL`/`RADARR_API_KEY` and `SONARR_URL`/`SONARR_API_KEY` on the MCP app. The URLs are each app's address as the container reaches it, including any URL base, such as `http://192.168.0.3:7878`. Find each API key in the app under **Settings → General → Security**. The startup log should show `Connected to Radarr <version>` and `Connected to Sonarr <version>`, and the mode line should end with `(with Radarr, Sonarr)`.

**Changes are made only on test items:**
- **Pick a test movie and a test series** that you don't mind being added to Radarr or Sonarr and then removed again. Something small or old works.
- **Remove them at the end** with the delete tools and `delete_files=False`, or in each app's web UI.
- **The rename tests need care.** Run them only on an item whose dry run shows the renames you expect.

---

## Suite: read-only

### Test: options
- **When** I call `radarr_options()` and `sonarr_options()`
- **Then** each lists the same quality profiles and root folders as that app's web UI, with free space

### Test: list and filter
- **When** I call `radarr_list_movies(filter="missing")`
- **Then** every movie is monitored, released, and has no file, matching Radarr's **Wanted → Missing**
- **When** I call `radarr_list_movies(filter="below_cutoff")`
- **Then** it matches Radarr's **Wanted → Cutoff Unmet**
- **When** I call `sonarr_list_series(filter="incomplete")`
- **Then** every series shows fewer files than episodes

### Test: Jellyfin IDs resolve
- **Given** a movie ID and a series ID from `browse_library`
- **When** I call `radarr_get_movie(jellyfin_item_id=<movie>)` and `sonarr_get_series(jellyfin_item_id=<series>)`
- **Then** each returns the same title as Jellyfin, with Radarr's or Sonarr's profile, path and file details
- **Given** an episode ID from `get_episodes`
- **When** I call `sonarr_get_series(jellyfin_item_id=<episode>)`
- **Then** it returns that episode's series

### Test: missing episodes
- **When** I call `sonarr_missing_episodes(jellyfin_item_id=<a series with gaps>)`
- **Then** it lists only monitored episodes that have aired and have no file, matching Sonarr's series page
- **When** I call `sonarr_missing_episodes()` with no ID
- **Then** it matches Sonarr's **Wanted → Missing**

### Test: activity
- **When** I call `radarr_activity()` and `sonarr_activity()`
- **Then** `queue` matches each app's **Activity → Queue**, with progress and any problems
- **And** `calendar` lists upcoming releases

---

## Suite: adding and searching (test items)

### Test: add a movie
- **When** I call `radarr_lookup_movie(query="<test movie>")`
- **Then** the result has its `tmdb_id`, and `in_radarr` is false
- **When** I call `radarr_add_movie(tmdb_id=<id>, quality_profile=<a profile>, search_now=False)`
- **Then** the movie appears in Radarr, monitored, with that profile and the root folder

### Test: change a profile and search
- **When** I call `radarr_update_movie(tmdb_id=<id>, quality_profile=<another profile>, search_now=True)`
- **Then** Radarr shows the new profile, and **System → Tasks / Queue** shows a movie search was started

### Test: add a series and search one episode
- **When** I call `sonarr_add_series(tvdb_id=<id>, quality_profile=<p>, monitor="none", search_missing=False)`
- **Then** the series appears in Sonarr, unmonitored
- **When** I call `sonarr_update_series(tvdb_id=<id>, monitor_seasons="1")`
- **Then** only season 1 is monitored
- **When** I call `sonarr_search(tvdb_id=<id>, season_number=1, episode_numbers="1")`
- **Then** Sonarr's queue or history shows a search for just S01E01

---

## Suite: admin tools (admin mode)

### Test: rename through Radarr
- **When** I call `radarr_rename_movie(jellyfin_item_id=<a movie Radarr manages>)`
- **Then** `renames` matches Radarr's **Organize** preview for that movie, or `note` says nothing to do
- Only if the plan looks right: call it with `dry_run=False`, and Radarr renames the file

### Test: file tools defer to Radarr and Sonarr
- **When** I call `rename_item_files(item_id=<a movie whose file Radarr tracks>)`
- **Then** an error says Radarr manages this file, and to use `radarr_rename_movie`
- **And** the same happens for an episode Sonarr tracks, pointing to `sonarr_rename_series`
- **When** I call `trash_duplicate` with the Radarr-tracked copy as `item_id`
- **Then** it refuses, saying to swap `item_id` and `duplicate_of`

### Test: queue IDs show up
- **When** I call `radarr_activity(include="queue")` and `sonarr_activity(include="queue")`
- **Then** every queue item has an `id` and `download_id`
- **And** items stuck importing (`state` "importBlocked" or "importPending") also show `output_path` and the reason under `problems`

### Test: manual import of a stuck download
- **Given** a queue entry with `state` "importBlocked", such as a season pack Sonarr couldn't match
- **When** I call `sonarr_manual_import(queue_id=<id>)` (or `radarr_manual_import`)
- **Then** the dry run matches the app's own **Activity → Queue → Manual Import** screen for it
- **And** files with a permanent rejection appear under `skipped` with the reason
- **If** files were matched to the wrong series or no series:
- **When** I call it again with `jellyfin_item_id=<the right series or season>`
- **Then** they're re-matched to that series and its episodes
- **Only if** the `import` list is right:
- **When** I call it with `dry_run=False`
- **Then** the app imports the files, the queue entry clears, and the episodes appear in Jellyfin after its scan

### Test: remove a leftover queue entry
- **Given** a queue entry that's finished but stuck, or unwanted
- **When** I call `radarr_remove_from_queue(queue_ids=<id>)` (or the Sonarr one)
- **Then** the dry run lists the entry, and `effects` says the download stays in the client
- **When** I call it with `dry_run=False` (add `remove_from_client=True` only if you want the download and its data deleted too)
- **Then** the entry is gone from the app's queue
- **And** the download is still in the client, unless `remove_from_client` was set

### Test: remove the test items
- **When** I call `radarr_delete_movie(tmdb_id=<test movie>)`
- **Then** the dry run shows `delete_files` false and nothing is removed
- **When** I call it again with `dry_run=False`
- **Then** the movie is gone from Radarr, and any files stay on disk
- **And** the same works with `sonarr_delete_series(tvdb_id=<test series>, dry_run=False)`
