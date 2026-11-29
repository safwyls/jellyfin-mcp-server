"""Seerr tools: search, request movies/shows, review requests, follow a request to Jellyfin, issues.

Registered only when SEERR_URL and SEERR_API_KEY are set. seerr_request_status follows a
request from approval through the Radarr/Sonarr download queue (when those are configured)
to Jellyfin, answering "is it downloaded yet?".
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any, Literal

from fastmcp.exceptions import ToolError

from ..arr import ArrClient, summarize_queue_entry
from ..client import JellyfinClient, same_id, tool_error
from ..registry import ToolRegistrar
from ..summarize import split_csv

# From Seerr's API spec (MediaRequest.status / MediaInfo.status). 4 and 5 for requests come
# from Seerr's source (MediaRequestStatus); unknown codes are shown as "status N".
REQUEST_STATUS = {1: "pending approval", 2: "approved", 3: "declined", 4: "failed", 5: "completed"}
MEDIA_STATUS = {1: "unknown", 2: "pending", 3: "processing", 4: "partially available", 5: "available", 6: "deleted"}
ISSUE_TYPE = {1: "video", 2: "audio", 3: "subtitles", 4: "other"}
ISSUE_STATUS = {1: "open", 2: "resolved"}


def _label(table: dict[int, str], code: Any) -> str | None:
    if code is None:
        return None
    return table.get(code, f"status {code}")


def _year(date: str | None) -> int | None:
    return int(date[:4]) if date and date[:4].isdigit() else None


class SeerrAsCaller:
    """User mode: Seerr calls made as the caller, with Seerr's X-API-User header.

    Seerr then applies that user's own permissions, quotas and approval rules. Without the
    header the API key acts as Seerr's admin, which auto-approves every request it makes,
    even one made on someone else's behalf.
    """

    def __init__(self, seerr: ArrClient, caller_id: Callable[[], Awaitable[int]]):
        self._seerr = seerr
        self._caller_id = caller_id

    async def request(self, method: str, path: str, **kwargs: Any) -> Any:
        headers = {"X-API-User": str(await self._caller_id())}
        return await self._seerr.request(method, path, headers=headers, **kwargs)

    async def get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        return await self.request("GET", path, params=params)

    async def post(self, path: str, json: Any = None, params: dict[str, Any] | None = None) -> Any:
        return await self.request("POST", path, params=params, json=json)


def register(
    tool: ToolRegistrar,
    jf: JellyfinClient,
    seerr: ArrClient,
    radarr: ArrClient | None = None,
    sonarr: ArrClient | None = None,
) -> None:
    # Only the lookups of Seerr accounts use the API key's own (admin) user. In user mode, every
    # other call goes out as the caller, so Seerr itself enforces what they may do.
    admin_seerr = seerr
    if jf.user_mode:
        seerr = SeerrAsCaller(admin_seerr, lambda: caller_seerr_id())

    async def media_title(media_type: str | None, tmdb_id: int | None, cache: dict) -> dict:
        """Title and year for a TMDb ID (requests only carry IDs). Never raises."""
        key = (media_type, tmdb_id)
        if not tmdb_id or media_type not in ("movie", "tv"):
            return {}
        if key not in cache:
            try:
                d = await seerr.get(f"/api/v1/{media_type}/{tmdb_id}") or {}
                cache[key] = {"title": d.get("title") or d.get("name") or "",
                              "year": _year(d.get("releaseDate") or d.get("firstAirDate"))}
            except ToolError:
                cache[key] = {}
        return cache[key]

    def request_type(r: dict) -> str | None:
        return r.get("type") or (r.get("media") or {}).get("mediaType")

    async def summarize_request(r: dict, cache: dict) -> dict:
        media = r.get("media") or {}
        kind = request_type(r)
        out: dict[str, Any] = {"id": r.get("id"), "type": kind, **await media_title(kind, media.get("tmdbId"), cache)}
        out["request_status"] = _label(REQUEST_STATUS, r.get("status"))
        if media.get("status") is not None:
            out["media_status"] = _label(MEDIA_STATUS, media.get("status"))
        if r.get("is4k"):
            out["is_4k"] = True
        if seasons := r.get("seasons"):
            out["seasons"] = [s.get("seasonNumber") for s in seasons if isinstance(s, dict)]
        user = r.get("requestedBy") or {}
        if name := user.get("displayName") or user.get("username") or user.get("email"):
            out["requested_by"] = name
        out["requested_at"] = (r.get("createdAt") or "")[:10]
        out["tmdb_id"] = media.get("tmdbId")
        return out

    async def find_user(name: str) -> dict:
        data = await admin_seerr.get("/api/v1/user", params={"take": 100, "q": name}) or {}
        wanted = name.strip().lower()
        users = data.get("results", [])
        for u in users:
            names = {str(u.get(k) or "").lower() for k in ("displayName", "username", "email", "jellyfinUsername", "plexUsername")}
            if wanted in names:
                return u
        listed = ", ".join(str(u.get("displayName") or u.get("username") or u.get("email")) for u in users[:10]) or "none"
        raise tool_error(f"No Seerr user '{name}'. Matching users: {listed}.")

    caller_ids: dict[str, int] = {}

    async def caller_seerr_id() -> int:
        """User mode: the Seerr user linked to the caller's Jellyfin account."""
        link = jf.caller()
        if link.user_id not in caller_ids:
            match: dict | None = None
            try:
                match = await admin_seerr.get(f"/api/v1/user/jellyfin/{link.user_id.replace('-', '')}")
            except ToolError:
                pass  # Older Seerr has no such route, or no such user; search by name instead.
            if not match:
                data = await admin_seerr.get("/api/v1/user", params={"take": 100, "q": link.user_name}) or {}
                match = next(
                    (u for u in data.get("results", [])
                     if same_id(u.get("jellyfinUserId"), link.user_id)
                     or str(u.get("jellyfinUsername") or "").lower() == link.user_name.lower()),
                    None,
                )
            if not match:
                raise tool_error(
                    f"{link.user_name} has no Seerr account yet. Sign in to Seerr once with your "
                    "Jellyfin account, then try again."
                )
            caller_ids[link.user_id] = match["id"]
        return caller_ids[link.user_id]

    @tool("read", user_safe=True)
    async def seerr_search(query: str, limit: int = 10) -> list[dict]:
        """Search Seerr for movies and shows, with whether each is already available or requested.

        Args:
            query: Title to search for.
            limit: Max results (default 10).
        """
        data = await seerr.get("/api/v1/search", params={"query": query, "page": 1}) or {}
        out = []
        for r in data.get("results", []):
            if r.get("mediaType") not in ("movie", "tv"):
                continue
            info = r.get("mediaInfo") or {}
            entry: dict[str, Any] = {
                "type": r["mediaType"],
                "tmdb_id": r.get("id"),
                "title": r.get("title") or r.get("name") or "",
                "year": _year(r.get("releaseDate") or r.get("firstAirDate")),
                "status": _label(MEDIA_STATUS, info.get("status")) or "not requested",
            }
            if requests := info.get("requests"):
                entry["requests"] = len(requests)
            if r.get("overview"):
                entry["overview"] = r["overview"][:160] + ("..." if len(r["overview"]) > 160 else "")
            out.append(entry)
            if len(out) >= limit:
                break
        return out

    @tool("read", user_safe=True, caller_args=("requested_by",))
    async def seerr_list_requests(
        filter: Literal["all", "pending", "approved", "processing", "available", "unavailable", "failed", "completed"] = "pending",
        media_type: Literal["all", "movie", "tv"] = "all",
        requested_by: str | None = None,
        sort: Literal["added", "modified"] = "added",
        limit: int = 20,
        skip: int = 0,
    ) -> dict:
        """List Seerr requests — by default the ones waiting for approval — newest first.

        Args:
            filter: pending (default), approved, processing, available, unavailable, failed, completed, or all.
            media_type: all (default), movie, or tv.
            requested_by: Only requests by this Seerr user (name, username or email).
            sort: added (default) or modified.
            limit: Max results (default 20).
            skip: Offset for pagination.
        """
        params: dict[str, Any] = {"take": limit, "skip": skip, "filter": filter, "sort": sort,
                                  "sortDirection": "desc", "mediaType": media_type}
        if jf.user_mode:
            params["requestedBy"] = await caller_seerr_id()
        elif requested_by:
            params["requestedBy"] = (await find_user(requested_by))["id"]
        data = await seerr.get("/api/v1/request", params=params) or {}
        cache: dict = {}
        requests = await asyncio.gather(*(summarize_request(r, cache) for r in data.get("results", [])))
        return {"total_count": (data.get("pageInfo") or {}).get("results", len(requests)), "requests": list(requests)}

    @tool("read", user_safe=True)
    async def seerr_request_status(request_id: int) -> dict:
        """Where a request is now: approval, Radarr/Sonarr download progress, and whether it's in Jellyfin.

        Radarr/Sonarr details appear only if those are configured here.

        Args:
            request_id: Seerr request ID (from seerr_list_requests).
        """
        r = await seerr.get(f"/api/v1/request/{request_id}")
        if jf.user_mode and (r.get("requestedBy") or {}).get("id") != await caller_seerr_id():
            raise tool_error(f"Request {request_id} isn't one of yours; see seerr_list_requests for yours.")
        out = await summarize_request(r, {})
        media = r.get("media") or {}
        kind, tmdb, tvdb = request_type(r), media.get("tmdbId"), media.get("tvdbId")
        notes: list[str] = []

        downloads: list[dict] = []
        try:
            if kind == "movie" and radarr:
                movies = await radarr.get("/api/v3/movie", params={"tmdbId": tmdb}) or []
                if movies:
                    out["radarr"] = {"movie_id": movies[0]["id"], "monitored": bool(movies[0].get("monitored")),
                                     "has_file": bool(movies[0].get("hasFile"))}
                queue = await radarr.get("/api/v3/queue", params={"page": 1, "pageSize": 200, "includeMovie": True}) or {}
                downloads = [summarize_queue_entry(q) for q in queue.get("records", [])
                             if (q.get("movie") or {}).get("tmdbId") == tmdb]
            elif kind == "tv" and sonarr:
                series = await sonarr.get("/api/v3/series", params={"tvdbId": tvdb}) if tvdb else []
                if series:
                    stats = series[0].get("statistics") or {}
                    out["sonarr"] = {"series_id": series[0]["id"],
                                     "episodes": f"{stats.get('episodeFileCount', 0)}/{stats.get('episodeCount', 0)}"}
                queue = await sonarr.get("/api/v3/queue", params={
                    "page": 1, "pageSize": 200, "includeSeries": True, "includeEpisode": True}) or {}
                downloads = [summarize_queue_entry(q) for q in queue.get("records", [])
                             if (q.get("series") or {}).get("tvdbId") == tvdb
                             or (tmdb and (q.get("series") or {}).get("tmdbId") == tmdb)]
        except ToolError as e:
            notes.append(f"Couldn't check the download queue: {e}")
        if downloads:
            out["downloading"] = downloads

        if out.get("title"):
            try:
                found = await jf.items({
                    "SearchTerm": out["title"], "IncludeItemTypes": "Movie" if kind == "movie" else "Series",
                    "Recursive": True, "Fields": "ProviderIds", "Limit": 20})
                provider = ("Tmdb", str(tmdb)) if kind == "movie" else ("Tvdb", str(tvdb))
                match = next((i for i in found.get("Items", [])
                              if str((i.get("ProviderIds") or {}).get(provider[0])) == provider[1]), None)
                out["in_jellyfin"] = bool(match)
                if match:
                    out["jellyfin_item_id"] = match["Id"]
            except ToolError as e:
                notes.append(f"Couldn't check Jellyfin: {e}")

        out["summary"] = _stage(out)
        if notes:
            out["notes"] = notes
        return out

    @tool("read")
    async def seerr_list_issues(filter: Literal["open", "resolved", "all"] = "open", limit: int = 20) -> dict:
        """List problems users reported in Seerr (bad video/audio/subtitles…), with the latest comment.

        Args:
            filter: open (default), resolved, or all.
            limit: Max results (default 20).
        """
        data = await seerr.get("/api/v1/issue", params={"take": limit, "skip": 0, "filter": filter,
                                                        "sort": "added"}) or {}
        cache: dict = {}

        async def summarize(i: dict) -> dict:
            media = i.get("media") or {}
            comments = i.get("comments") or []
            entry: dict[str, Any] = {
                "id": i.get("id"),
                **await media_title(media.get("mediaType"), media.get("tmdbId"), cache),
                "issue_type": _label(ISSUE_TYPE, i.get("issueType")),
                "status": _label(ISSUE_STATUS, i.get("status")),
                "reported_by": (i.get("createdBy") or {}).get("displayName") or (i.get("createdBy") or {}).get("username"),
                "reported_at": (i.get("createdAt") or "")[:10],
                "comments": len(comments),
            }
            if i.get("problemSeason"):
                entry["season"] = i["problemSeason"]
            if i.get("problemEpisode"):
                entry["episode"] = i["problemEpisode"]
            if comments:
                entry["latest_comment"] = (comments[-1].get("message") or "")[:300]
            return entry

        issues = await asyncio.gather(*(summarize(i) for i in data.get("results", [])))
        return {"total_count": (data.get("pageInfo") or {}).get("results", len(issues)), "issues": list(issues)}

    @tool("write", user_safe=True)
    async def seerr_request(
        media_type: Literal["movie", "tv"],
        tmdb_id: int,
        seasons: str = "all",
        is_4k: bool = False,
        user: str | None = None,
    ) -> dict:
        """Request a movie or show in Seerr (find tmdb_id with seerr_search). This is the way to add
        new titles: prefer it over radarr_add_movie/sonarr_add_series. Depending on Seerr's settings
        it is auto-approved and sent to Radarr/Sonarr with Seerr's defaults, or waits for approval.

        Args:
            media_type: "movie" or "tv".
            tmdb_id: TMDb ID from seerr_search.
            seasons: For tv: "all" (default) or comma-separated season numbers, e.g. "1,2".
            is_4k: Request the 4K version (needs a 4K Radarr/Sonarr set up in Seerr).
            user: Request on behalf of this Seerr user (default: the API key's user).
        """
        body: dict[str, Any] = {"mediaType": media_type, "mediaId": tmdb_id, "is4k": is_4k}
        if media_type == "tv":
            if seasons.strip().lower() == "all":
                body["seasons"] = "all"
            else:
                try:
                    body["seasons"] = [int(s) for s in split_csv(seasons)]
                except ValueError as e:
                    raise tool_error(f"seasons must be 'all' or numbers like '1,2' (got '{seasons}').") from e
                if not body["seasons"]:
                    raise tool_error("seasons is empty; pass 'all' or season numbers.")
        # In user mode the request is sent as the caller (SeerrAsCaller), so it's in their name
        # already. Seerr refuses userId from anyone who can't manage requests.
        if user and not jf.user_mode:
            body["userId"] = (await find_user(user))["id"]
        created = await seerr.post("/api/v1/request", json=body)
        return await summarize_request(created or {}, {})

    @tool("write", idempotent=True)
    async def seerr_decide_request(request_id: int, action: Literal["approve", "decline"]) -> dict:
        """Approve or decline a pending Seerr request. Approving sends it to Radarr/Sonarr.

        Args:
            request_id: Seerr request ID (from seerr_list_requests).
            action: "approve" or "decline".
        """
        updated = await seerr.post(f"/api/v1/request/{request_id}/{action}")
        return await summarize_request(updated or {"id": request_id}, {})

    @tool("write")
    async def seerr_update_issue(
        issue_id: int,
        action: Literal["comment", "resolve", "reopen"],
        message: str | None = None,
    ) -> dict:
        """Comment on, resolve, or reopen a Seerr issue. A message with resolve/reopen is posted first.

        Args:
            issue_id: Seerr issue ID (from seerr_list_issues).
            action: "comment", "resolve", or "reopen".
            message: Comment text (required for "comment").
        """
        if action == "comment" and not (message and message.strip()):
            raise tool_error("A comment needs a message.")
        result: dict[str, Any] = {"issue_id": issue_id}
        if message and message.strip():
            await seerr.post(f"/api/v1/issue/{issue_id}/comment", json={"message": message.strip()})
            result["commented"] = True
        if action != "comment":
            issue = await seerr.post(f"/api/v1/issue/{issue_id}/{'resolved' if action == 'resolve' else 'open'}") or {}
            result["status"] = _label(ISSUE_STATUS, issue.get("status")) or ("resolved" if action == "resolve" else "open")
        return result


def _stage(s: dict) -> str:
    """One line on where the request is."""
    status = s.get("request_status")
    if status == "pending approval":
        return "Waiting for approval in Seerr."
    if status == "declined":
        return "Declined in Seerr."
    if s.get("in_jellyfin"):
        return "Available in Jellyfin."
    if downloads := s.get("downloading"):
        d = downloads[0]
        progress = f" {d['progress_percent']}%" if "progress_percent" in d else ""
        problems = f" (problem: {d['problems'][0]})" if d.get("problems") else ""
        return f"Downloading{progress}{problems}."
    if s.get("media_status") == "available":
        return "Seerr reports it available; it may still be importing into Jellyfin."
    if status == "failed":
        return "The request failed in Seerr (Radarr/Sonarr may have rejected it)."
    return "Approved; not downloading yet (Radarr/Sonarr may still be searching)."
