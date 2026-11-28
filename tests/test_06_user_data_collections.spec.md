# Test Suite: User Data, Playlist Editing, Collections

Tools under test: `set_user_data`, `rename_playlist`, `move_playlist_item`, `get_instant_mix`, `create_collection`, `modify_collection`, `delete_collection`, plus the type guard on `delete_playlist`

**Important:** Tests change real watch state. Before each `set_user_data` test, record the item's current `user_data` from `get_item_details`, and restore it in cleanup. Created playlists and collections are named with a `[TEST]` prefix and MUST be deleted in cleanup, even if the test fails.

---

## Suite: set_user_data

### Test: mark a movie played, then unplayed
- **Given** an unwatched movie from `browse_library(media_type="Movie", played=False, limit=1)` → movie
- **When** I call `set_user_data(item_ids=<movie id>, played=True)`
- **Then** the result is `{"updated_count": 1, "changes": {"played": true}}`
- **And** `get_item_details(item_id=<movie id>)` shows `user_data.played` = true
- **When** I call `set_user_data(item_ids=<movie id>, played=False)`
- **Then** `get_item_details` no longer shows `user_data.played`
- **Cleanup** restore the original state

### Test: mark a whole season played
- **Given** a series with a season that has unwatched episodes: `get_seasons(series_id=<id>)` → season with `user_data.unplayed_count` > 0
- **When** I call `set_user_data(item_ids=<season id>, played=True)`
- **Then** `get_episodes(series_id=<id>, season_id=<season id>)` shows every episode with `user_data.played` = true
- **And** `get_seasons` shows that season without `unplayed_count`
- **Cleanup** call `set_user_data(item_ids=<season id>, played=False)`, then re-mark any episodes that were played before

### Test: favorite and unfavorite several items at once
- **Given** two non-favorite items
- **When** I call `set_user_data(item_ids="<id1>,<id2>", favorite=True)`
- **Then** `updated_count` is 2
- **And** `browse_library(favorites_only=True)` includes both
- **Cleanup** call `set_user_data(item_ids="<id1>,<id2>", favorite=False)`

### Test: like, dislike, and clear a rating
- **Given** an item with no like or dislike
- **When** I call `set_user_data(item_ids=<id>, rating="like")`, then `rating="dislike"`, then `rating="clear"`
- **Then** each call returns `updated_count` 1 and no error

### Test: acting for another user
- **Given** a second Jellyfin user exists (a name from the "Available users" list in the unknown-user error)
- **When** I call `set_user_data(item_ids=<id>, favorite=True, user="<other user>")`
- **Then** `get_item_details(item_id=<id>, user="<other user>")` shows `user_data.favorite` = true
- **And** `get_item_details(item_id=<id>)` for the configured user is unchanged
- **Cleanup** unfavorite for the other user

### Test: invalid item ID is reported per item
- **When** I call `set_user_data(item_ids="<valid id>,00000000-0000-0000-0000-000000000000", favorite=True)`
- **Then** `updated_count` is 1 and `failed` has one entry for the zero ID with an error message
- **Cleanup** unfavorite the valid item

### Test: nothing to change
- **When** I call `set_user_data(item_ids=<id>)` with no played, favorite or rating
- **Then** an error says "Nothing to change"

---

## Suite: playlist editing

### Test: rename a playlist (Jellyfin 10.9+)
- **Given** `create_playlist(name="[TEST] Before Rename")` → playlist
- **When** I call `rename_playlist(playlist_id=<id>, name="[TEST] After Rename")`
- **Then** `list_playlists()` shows the playlist with the new name
- **Cleanup** delete the playlist

### Test: move a playlist entry
- **Given** a `[TEST]` playlist with 3 audio items, and their `playlist_item_id`s from `get_playlist_items` in order A, B, C
- **When** I call `move_playlist_item(playlist_id=<id>, playlist_item_id=<C entry>, new_index=0)`
- **Then** `get_playlist_items` returns C, A, B
- **Cleanup** delete the playlist

### Test: instant mix from a song, saved as a playlist
- **Given** an audio item from `search_media(query="a", media_type="Audio", limit=1)`
- **When** I call `get_instant_mix(item_id=<song id>, limit=10)`
- **Then** `items` has between 1 and 10 entries, each with `type` "Audio"
- **When** I call `create_playlist(name="[TEST] Mix", item_ids=<the mix IDs, comma-separated>)`
- **Then** `get_playlist_items` shows the same number of items
- **Cleanup** delete the playlist

### Test: delete_playlist refuses a non-playlist
- **Given** a movie ID
- **When** I call `delete_playlist(playlist_id=<movie id>)`
- **Then** an error starts with "Refusing:" and names the item as a Movie
- **And** `get_item_details(item_id=<movie id>)` still succeeds (the movie was not deleted)

---

## Suite: collections

### Test: create, fill, inspect and delete a collection
- **Given** two movie IDs from `browse_library(media_type="Movie", limit=2)`
- **When** I call `create_collection(name="[TEST] Collection", item_ids="<m1>,<m2>")`
- **Then** the result has a non-empty `id`
- **And** `browse_library(media_type="BoxSet")` lists it
- **And** `browse_library(library_id=<collection id>)` returns both movies
- **When** I call `modify_collection(collection_id=<id>, remove_item_ids=<m1>)`
- **Then** `browse_library(library_id=<collection id>)` returns only m2
- **And** `get_item_details(item_id=<m1>)` still succeeds (removing only unlinks)
- **Cleanup** `delete_collection(collection_id=<id>)`; then both movies still exist

### Test: delete_collection refuses a non-collection
- **Given** a playlist or movie ID
- **When** I call `delete_collection(collection_id=<that id>)`
- **Then** an error starts with "Refusing:" and nothing is deleted
