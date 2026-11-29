# Test Suite: Seerr

Tools under test: `seerr_search`, `seerr_list_requests`, `seerr_request_status`, `seerr_list_issues`, `seerr_request`, `seerr_decide_request`, `seerr_update_issue`

**Setup:**
- **Configure Seerr.** Set `SEERR_URL` and `SEERR_API_KEY` on the MCP app. The URL is Seerr's address as the container reaches it, such as `http://192.168.0.3:5055`. The API key is under Seerr's **Settings → General**.
- **Check the startup log.** It should show `Connected to Seerr <version>`, and the mode line should list Seerr.
- **Configure Radarr and Sonarr too** if you can: `seerr_request_status` uses them to report download progress.

**Use a test title** that you don't mind requesting and then removing: something small and not in your library. Clean up at the end: delete the request in Seerr, then remove the title from Radarr or Sonarr (`radarr_delete_movie` / `sonarr_delete_series` with `delete_files=False`, or in their web UIs).

---

## Suite: read-only

### Test: search shows availability
- **When** I call `seerr_search(query="<a movie already in Jellyfin>")`
- **Then** that movie's `status` is "available"
- **And** a title you've never requested shows "not requested"

### Test: list requests
- **When** I call `seerr_list_requests(filter="all", limit=10)`
- **Then** the requests match Seerr's **Requests** page: titles, `request_status`, `media_status` and `requested_by`
- **When** I call `seerr_list_requests(requested_by="<a user's display name>")`
- **Then** only that user's requests come back

### Test: request status for something already available
- **Given** an older request whose title is now in Jellyfin
- **When** I call `seerr_request_status(request_id=<id>)`
- **Then** `in_jellyfin` is true, `jellyfin_item_id` opens that title in Jellyfin, and `summary` says "Available in Jellyfin."

### Test: issues
- **When** I call `seerr_list_issues(filter="all")`
- **Then** the issues match Seerr's **Issues** page, with type, status, reporter and latest comment

---

## Suite: requesting (test title)

### Test: request, then approve
- **When** I call `seerr_search(query="<test title>")`, then `seerr_request(media_type=<type>, tmdb_id=<id>)`
- **Then** the request appears in Seerr. Its status is "pending approval", or "approved" if your account auto-approves.
- **If it's pending, when** I call `seerr_decide_request(request_id=<id>, action="approve")`
- **Then** `request_status` is "approved", and the title appears in Radarr or Sonarr

### Test: follow it to download
- **When** I call `seerr_request_status(request_id=<id>)` a few times as it progresses
- **Then** `summary` moves through "Approved; not downloading yet", then "Downloading N%", and, if you let it finish, "Available in Jellyfin."
- **And** `downloading` matches the entry in Radarr's or Sonarr's queue

### Test: request for another user
- **When** I call `seerr_request(..., user="<another Seerr user>")` for a second test title
- **Then** Seerr shows that user as the requester
- **Cleanup:** decline it with `seerr_decide_request(..., action="decline")`, then delete it in Seerr

### Test: duplicate request
- **When** I request the first test title again
- **Then** an error comes back with Seerr's reason (for example, that a request already exists), and no second request is created

---

## Suite: issues (if you have a test issue)

### Test: comment and resolve
- **Given** a test issue reported on any title in Seerr
- **When** I call `seerr_update_issue(issue_id=<id>, action="resolve", message="[TEST] fixed")`
- **Then** the issue shows the comment and is resolved
- **When** I call `seerr_update_issue(issue_id=<id>, action="reopen")`
- **Then** it's open again
- **Cleanup:** resolve or delete the test issue in Seerr
