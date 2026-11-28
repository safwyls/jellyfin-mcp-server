# Test Suite: File Management (admin mode)

Tools under test: `list_item_files`, `rename_item_files`, `trash_duplicate`, `list_trash`, `restore_from_trash`, `manage_versions`

**Setup:**
- Run with `JELLYFIN_MCP_MODE=admin`.
- Mount the media folders into the MCP container read-write, at the same paths the Jellyfin app uses (or set `JELLYFIN_MCP_PATH_MAP`).
- Run the container as the same user as Jellyfin (TrueNAS default `568:568`).

The startup log should show one `File tools: <library> <path> -> <path>: writable` line per library folder. If any says `NOT MOUNTED` or `read-only`, fix the mounts before going on.

**Work on a test copy first:** copy one small movie into the Movies library as `Test.Movie.2001.mkv`. Add a `Test.Movie.2001.en.srt` next to it. Scan the library, and make sure the copy shows up in Jellyfin. Every change below starts with a dry run. Check its plan before running it again with `dry_run=False`.

---

## Suite: mode gating

### Test: hidden outside admin mode
- **Given** the server runs in `standard` mode
- **Then** none of the six file tools are listed

---

## Suite: list_item_files

### Test: a movie's files
- **When** I call `list_item_files(item_id=<test copy id>)`
- **Then** `visible` is true, and `library` names the Movies library
- **And** `files` lists the `.mkv` as `main` and the `.srt` as `companion`
- **And** `suggested_name` is "Title (Year)" from Jellyfin's metadata

### Test: something not mounted
- **Given** a library folder that isn't mounted into the container
- **Then** `list_item_files` on one of its items returns `visible` false with a mount `hint`

---

## Suite: rename_item_files

### Test: dry run changes nothing
- **When** I call `rename_item_files(item_id=<test copy id>)`
- **Then** `dry_run` is true and `moves` lists both files going to "Title (Year)"
- **And** the files on disk are unchanged

### Test: apply
- **When** I call it again with `dry_run=False`
- **Then** `applied` is true and `jellyfin` says Jellyfin was notified
- **And** within about a minute, Jellyfin shows the movie at its new path (`list_item_files` shows the new `jellyfin_path`)
- **And** if the item lost its watch state, `set_user_data` with `watch_state_before` restores it

### Test: refuses to overwrite
- **Given** a file already exists at the planned target name
- **Then** `rename_item_files(..., dry_run=False)` errors with "already exists; refusing to overwrite" and nothing moves

---

## Suite: duplicates

### Test: merge instead of delete
- **Given** two copies of the same movie (or the test copy plus its original)
- **When** I call `manage_versions(action="merge", item_ids="<id1>,<id2>")`
- **Then** Jellyfin shows one item with two versions, and no files changed
- **When** I call `manage_versions(action="split", item_ids=<merged id>)`
- **Then** they are separate items again

### Test: trash a duplicate, then restore it
- **When** I call `trash_duplicate(item_id=<test copy id>, duplicate_of=<original id>)`
- **Then** `duplicate_because` names the shared provider ID or title and year, and `trashing` lists only the copy's files
- **When** I call it again with `dry_run=False`
- **Then** the files are in `<library>/.jellyfin-mcp-trash/<trash_id>/files/…`, and Jellyfin no longer shows the copy
- **And** `list_trash()` shows the entry with its size
- **When** I call `restore_from_trash(trash_id=<trash_id>)`
- **Then** the files are back where they were and Jellyfin shows the copy again
- **Cleanup:** delete the test copy from disk.

### Test: refuses non-duplicates
- **When** I call `trash_duplicate(item_id=<one movie>, duplicate_of=<a different movie>)`
- **Then** an error says they don't look like duplicates, and nothing moves

### Test: the trash folder is ignored by Jellyfin
- **Given** a trash entry exists
- **When** I scan the library
- **Then** nothing from `.jellyfin-mcp-trash` shows up in Jellyfin
