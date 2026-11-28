# Test Suite: Metadata Maintenance and Subtitles

Tools under test: `refresh_item_metadata`, `search_metadata_matches`, `apply_metadata_match`, `update_item_metadata`, `find_metadata_problems`, `list_remote_images`, `set_item_image`, `search_subtitles`, `download_subtitle`

**Important:** These tools change real metadata. Pick one movie as the test subject. Before the suites, save its full `get_item_details` output (name, overview, genres, tags, provider_ids). Restore it in cleanup with `update_item_metadata`, or with `apply_metadata_match` using the saved provider IDs. Avoid `mode="replace_all"` and `replace_images=True` on anything you care about.

---

## Suite: find_metadata_problems (read-only, run first)

### Test: default audit of movies
- **When** I call `find_metadata_problems(media_type="Movie", limit=20)`
- **Then** the result has `total_items`, `inspected`, `complete`, `counts` (keys unidentified, no_overview, no_poster, no_genres), `items`, `duplicate_group_count` and `duplicates`
- **And** each entry in `items` has a non-empty `problems` list
- **And** for one reported item, `get_item_details` confirms the problem (for example an empty `provider_ids` for "unidentified")

### Test: duplicates are real
- **Given** the audit reports at least one duplicate group
- **Then** every item in a group shares the group's provider ID, or the same name and year
- **And** their `path` values differ (they are separate files, not one item listed twice)

### Test: missing episodes
- **When** I call `find_metadata_problems(media_type="Series", checks="missing_episodes")`
- **Then** the result only has `missing_episodes` with `total_count` and `items`
- **And** each item has `type` "Episode" and `missing` true (an empty list is fine if the server doesn't track missing episodes)

### Test: invalid check name
- **When** I call `find_metadata_problems(checks="no_posters")`
- **Then** an error lists the valid check names

---

## Suite: identify

### Test: search returns candidates for a movie
- **When** I call `search_metadata_matches(item_id=<test movie>)`
- **Then** `item.type` is "Movie" and `matches` has at least one entry with `name` and `provider_ids`
- **And** one match has the same IDs as the movie's current `provider_ids`

### Test: search with a different title
- **When** I call `search_metadata_matches(item_id=<test movie>, name="<a different film's title>", year=<its year>)`
- **Then** the top matches are for that other film

### Test: re-apply the current match (safe round trip)
- **When** I call `apply_metadata_match(item_id=<test movie>, provider_ids=<its current provider_ids>, replace_images=False)`
- **Then** the result says the item is now the same name and year
- **And** `get_item_details` shows the same `provider_ids` as before

### Test: episodes can't be identified directly
- **When** I call `search_metadata_matches(item_id=<an episode id>)`
- **Then** an error says to identify the parent series instead

---

## Suite: update_item_metadata

### Test: edit and lock, then restore
- **When** I call `update_item_metadata(item_id=<test movie>, overview="[TEST] overview", tags="<current tags>,mcp-test")`
- **Then** `updated` shows the new Overview and Tags
- **And** `locked_fields` includes "Overview" and "Tags"
- **And** there is no `unexpected_changes` key (genres, name, provider IDs and people were all preserved)
- **And** `get_item_details` shows the new overview, the extra tag, and unchanged `people` and `genres`
- **When** I call `refresh_item_metadata(item_id=<test movie>, mode="missing")` and wait about 30 seconds
- **Then** `get_item_details` still shows "[TEST] overview" (the lock held)
- **Cleanup** call `update_item_metadata(item_id=<id>, overview=<saved overview>, tags=<saved tags>)`. Remove the "Overview" and "Tags" locks in the Jellyfin UI if they weren't locked before.

### Test: lock and unlock the whole item
- **When** I call `update_item_metadata(item_id=<test movie>, lock_item=True)`
- **Then** `item_locked` is true
- **Cleanup** call `update_item_metadata(item_id=<test movie>, lock_item=False)`; then `item_locked` is false

### Test: nothing to change
- **When** I call `update_item_metadata(item_id=<test movie>)`
- **Then** an error says "Nothing to change"

---

## Suite: refresh_item_metadata

### Test: scan mode on a library
- **When** I call `refresh_item_metadata(item_id=<a library id from list_libraries>, mode="scan")`
- **Then** the result says a refresh started
- **And** `list_scheduled_tasks` or `server_status(include="activity")` shows the scan activity

---

## Suite: artwork

Use a throwaway collection: `create_collection(name="MCP Test Art", item_ids=<one movie id>)`. It starts with no poster.

### Test: provider artwork for a movie
- **When** I call `list_remote_images(item_id=<test movie>, image_type="Primary", limit=5)`
- **Then** `images` has up to 5 entries, each with a `url` and usually `provider`, `width` and `height`
- **And** `providers` lists at least one provider (for example "TheMovieDb")

### Test: no provider artwork for a custom collection
- **When** I call `list_remote_images(item_id=<test collection>)`
- **Then** `images` is empty and `note` points to `set_item_image`

### Test: set a poster from a URL
- **When** I call `set_item_image(item_id=<test collection>, image_url=<the first url from the movie test>)`
- **Then** `image_type` is "Primary", `replaced_existing` is false, and there is no `warning`
- **And** `find_metadata_problems(media_type="BoxSet", checks="no_poster")` no longer lists the collection
- **When** I call it again with a different URL from the same list
- **Then** `replaced_existing` is true

### Test: add a backdrop
- **When** I call `set_item_image(item_id=<test collection>, image_url=<a Backdrop url from list_remote_images(item_id=<test movie>, image_type="Backdrop")>, image_type="backdrop")`
- **Then** `image_type` is "Backdrop" and `backdrop_count` is 1

### Test: bad input
- **When** I call `set_item_image(item_id=<test collection>, image_url="file:///etc/passwd")`
- **Then** an error asks for an http:// or https:// link
- **When** I call `set_item_image(item_id=<test collection>, image_url=<a url>, image_type="Chapter")`
- **Then** an error lists the valid image types
- **When** I call `set_item_image(item_id=<test collection>, image_url="https://example.org/not-an-image")`
- **Then** an error says Jellyfin couldn't save the image and to check the URL

- **Cleanup** `delete_collection(collection_id=<test collection>)`

---

## Suite: subtitles (needs a subtitle provider plugin)

### Test: search for English subtitles on an episode
- **When** I call `search_subtitles(item_id=<an episode id>, language="eng")`
- **Then** either `subtitles` has entries (each with `id`, `name`, and usually `provider` and `format`), or `total_count` is 0 and `note` mentions the plugin

### Test: download a subtitle
- **Given** the previous test returned at least one subtitle
- **When** I call `download_subtitle(item_id=<episode id>, subtitle_id=<first id>)`
- **Then** the call succeeds
- **And** after a minute, `get_item_details(item_id=<episode id>)` lists the new language under `media.subtitles`
- **Cleanup** delete the downloaded subtitle in the Jellyfin UI if it isn't wanted

### Test: bad language code
- **When** I call `search_subtitles(item_id=<id>, language="en")`
- **Then** an error asks for a three-letter code
