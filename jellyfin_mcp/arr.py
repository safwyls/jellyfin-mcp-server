"""Shared async client for Radarr and Sonarr (both speak the v3 API with an X-Api-Key header)."""

from __future__ import annotations

import logging
from typing import Any

import httpx

from .client import tool_error
from .config import ArrService

log = logging.getLogger("jellyfin_mcp")


def _error_detail(response: httpx.Response, limit: int = 300) -> str:
    """Radarr/Sonarr validation errors are a JSON list of {propertyName, errorMessage}."""
    try:
        body = response.json()
    except ValueError:
        text = response.text.strip().replace("\n", " ")
        return text[:limit]
    if isinstance(body, list):
        messages = [
            f"{e.get('propertyName')}: {e.get('errorMessage')}" if e.get("propertyName") else str(e.get("errorMessage", e))
            for e in body
            if isinstance(e, dict)
        ]
        return "; ".join(messages)[:limit]
    if isinstance(body, dict):
        return str(body.get("message") or body.get("error") or body)[:limit]
    return str(body)[:limit]


class ArrClient:
    def __init__(self, service: ArrService, transport: httpx.AsyncBaseTransport | None = None):
        self.service = service
        self.name = service.name
        self._transport = transport
        self._http: httpx.AsyncClient | None = None

    def _auth(self) -> dict[str, Any]:
        """httpx.AsyncClient options that sign requests in (Tunarr's client overrides this)."""
        return {"headers": {"X-Api-Key": self.service.api_key, "Accept": "application/json"}}

    def _unauthorized_message(self) -> str:
        return f"{self.name} rejected the API key (401). Check {self.name.upper()}_API_KEY."

    def _client(self) -> httpx.AsyncClient:
        if self._http is None:
            self._http = httpx.AsyncClient(
                base_url=self.service.url,
                timeout=30.0,
                verify=self.service.verify_ssl,
                transport=self._transport,
                **self._auth(),
            )
        return self._http

    async def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: Any = None,
        timeout: float | None = None,
        headers: dict[str, str] | None = None,
    ) -> Any:
        where = f"{method} {path}"
        try:
            r = await self._client().request(
                method, path, params=params, json=json, headers=headers,
                timeout=timeout if timeout is not None else httpx.USE_CLIENT_DEFAULT,
            )
        except httpx.ConnectError as e:
            raise tool_error(
                f"Can't reach {self.name} at {self.service.url} ({e}). Check {self.name.upper()}_URL "
                "and that it's running and reachable from here."
            ) from e
        except httpx.TimeoutException as e:
            raise tool_error(f"{self.name} didn't respond in time ({where}).") from e
        except httpx.HTTPError as e:
            raise tool_error(f"Request to {self.name} failed ({where}): {e}") from e

        if r.status_code == 401:
            raise tool_error(self._unauthorized_message())
        if r.status_code == 404:
            raise tool_error(f"Not found in {self.name} (404) for {where}. The ID is probably wrong.")
        if r.is_error:
            raise tool_error(f"{self.name} rejected {where} ({r.status_code}). {_error_detail(r)}".rstrip())
        if r.status_code == 204 or not r.content:
            return None
        try:
            return r.json()
        except ValueError as e:
            raise tool_error(
                f"{self.name} returned a non-JSON response for {where}. Is {self.name.upper()}_URL "
                "pointing at the app (including any URL base like /radarr)?"
            ) from e

    async def get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        return await self.request("GET", path, params=params)

    async def post(self, path: str, json: Any = None, params: dict[str, Any] | None = None) -> Any:
        return await self.request("POST", path, params=params, json=json)

    async def put(self, path: str, json: Any = None, params: dict[str, Any] | None = None) -> Any:
        return await self.request("PUT", path, params=params, json=json)

    async def delete(self, path: str, params: dict[str, Any] | None = None) -> Any:
        return await self.request("DELETE", path, params=params)

    async def command(self, name: str, **body: Any) -> dict:
        """Queue a Radarr/Sonarr command (searches, renames) and summarize the queued job."""
        job = await self.post("/api/v3/command", json={"name": name, **body}) or {}
        return {"command": name, "command_id": job.get("id"), "status": job.get("status", "queued")}

    async def options(self) -> dict:
        """Quality profiles, root folders and tags, needed to add items."""
        profiles = await self.get("/api/v3/qualityprofile") or []
        folders = await self.get("/api/v3/rootfolder") or []
        tags = await self.get("/api/v3/tag") or []
        return {
            "quality_profiles": [{"id": p["id"], "name": p.get("name", "")} for p in profiles],
            "root_folders": [
                {
                    "path": f.get("path", ""),
                    "free_space_gb": round((f.get("freeSpace") or 0) / 1e9, 1),
                    "accessible": f.get("accessible", True),
                }
                for f in folders
            ],
            "tags": [{"id": t["id"], "label": t.get("label", "")} for t in tags],
        }

    async def pick_profile(self, wanted: str | int | None) -> dict:
        """Resolve a quality profile by ID or (case-insensitive) name; the only one if unset."""
        profiles = await self.get("/api/v3/qualityprofile") or []
        return _pick(profiles, wanted, "quality profile", lambda p: [str(p.get("id")), (p.get("name") or "").lower()],
                     lambda p: p.get("name", ""), self.name)

    async def pick_root_folder(self, wanted: str | None) -> dict:
        folders = await self.get("/api/v3/rootfolder") or []
        return _pick(folders, wanted, "root folder", lambda f: [str(f.get("id")), (f.get("path") or "").rstrip("/").lower()],
                     lambda f: f.get("path", ""), self.name)

    async def profile_names(self) -> dict[int, str]:
        return {p["id"]: p.get("name", "") for p in await self.get("/api/v3/qualityprofile") or []}

    # -- queue -------------------------------------------------------------

    async def queue_records(self, **include: bool) -> list[dict]:
        data = await self.get("/api/v3/queue", params={"page": 1, "pageSize": 500, **include}) or {}
        return data.get("records", [])

    async def queue_entries_by_id(self, ids: list[int], **include: bool) -> list[dict]:
        """The queue entries with these IDs; refuses if any ID isn't in the queue."""
        records = {q.get("id"): q for q in await self.queue_records(**include)}
        if missing := [i for i in ids if i not in records]:
            raise tool_error(
                f"Queue entr{'y' if len(missing) == 1 else 'ies'} {missing} aren't in {self.name}'s queue "
                f"(it may have finished or been removed). See {self.name.lower()}_activity for current IDs."
            )
        return [records[i] for i in ids]

    async def remove_from_queue(
        self, ids: list[int], remove_from_client: bool, blocklist: bool, skip_redownload: bool
    ) -> None:
        params = {
            "removeFromClient": remove_from_client,
            "blocklist": blocklist,
            "skipRedownload": skip_redownload,
            "changeCategory": False,
        }
        if len(ids) == 1:
            await self.delete(f"/api/v3/queue/{ids[0]}", params=params)
        else:
            await self.request("DELETE", "/api/v3/queue/bulk", params=params, json={"ids": ids})

    async def download_id_for(self, queue_id: int) -> str:
        entry = (await self.queue_entries_by_id([queue_id]))[0]
        if not entry.get("downloadId"):
            raise tool_error(f"{self.name} queue entry {queue_id} has no download ID; pass folder instead.")
        return entry["downloadId"]


def removal_effects(remove_from_client: bool, blocklist: bool, skip_redownload: bool) -> list[str]:
    """Plain-language description of a queue removal, for dry runs and results."""
    effects = ["Removes the entry from the queue."]
    effects.append(
        "Also removes the download (and its data) from the download client."
        if remove_from_client else "Leaves the download in the download client."
    )
    if blocklist:
        effects.append("Blocklists the release so it won't be grabbed again.")
        effects.append("Does not search for a replacement." if skip_redownload
                       else "Searches for a different release automatically.")
    return effects


def summarize_rejections(c: dict) -> list[str]:
    return [f"{r.get('reason')} ({r.get('type', 'unknown')})" for r in c.get("rejections") or [] if r.get("reason")]


def has_permanent_rejection(c: dict) -> bool:
    return any((r.get("type") or "").lower() == "permanent" for r in c.get("rejections") or [])


def filter_candidates(candidates: list[dict], files: str | None) -> list[dict]:
    """Keep candidates whose path contains any of the comma-separated name fragments."""
    wanted = [f.strip().lower() for f in (files or "").split(",") if f.strip()]
    if not wanted:
        return candidates
    return [c for c in candidates if any(w in (c.get("path") or "").lower() for w in wanted)]


SEERR_ADD_NOTE = (
    "Seerr is configured: request new titles with seerr_request instead, so Seerr's approvals, "
    "quotas and request history apply. Use this only when explicitly asked to bypass Seerr."
)


def with_note(fn, note: str):
    """Insert a note after a tool docstring's summary line, keeping its Args section parseable."""
    first, _, rest = (fn.__doc__ or "").partition("\n")
    fn.__doc__ = f"{first}\n\n        {note}\n{rest}"
    return fn


def summarize_queue_entry(q: dict) -> dict:
    """One download in Radarr's/Sonarr's queue: progress, state and any warnings."""
    size, left = q.get("size") or 0, q.get("sizeleft") or 0
    out: dict[str, Any] = {"id": q.get("id"), "title": q.get("title", ""), "status": q.get("status")}
    if q.get("downloadId"):
        out["download_id"] = q["downloadId"]
    if size:
        out["progress_percent"] = round(100 * (size - left) / size, 1)
        out["size_gb"] = round(size / 1e9, 2)
    for key, label in (("trackedDownloadState", "state"), ("trackedDownloadStatus", "health"),
                       ("timeleft", "time_left"), ("estimatedCompletionTime", "eta"),
                       ("downloadClient", "client"), ("protocol", "protocol")):
        if q.get(key):
            out[label] = q[key]
    if quality := ((q.get("quality") or {}).get("quality") or {}).get("name"):
        out["quality"] = quality
    problems = [m for sm in q.get("statusMessages") or [] for m in sm.get("messages") or []]
    if q.get("errorMessage"):
        problems.insert(0, q["errorMessage"])
    if problems:
        out["problems"] = problems[:5]
    if q.get("outputPath") and q.get("trackedDownloadState") in ("importBlocked", "importPending", "failedPending"):
        out["output_path"] = q["outputPath"]
    return out


def file_quality(file: dict | None) -> str | None:
    return (((file or {}).get("quality") or {}).get("quality") or {}).get("name")


def summarize_media_info(file: dict | None) -> dict:
    info = (file or {}).get("mediaInfo") or {}
    out = {}
    for key, label in (("resolution", "resolution"), ("videoCodec", "video_codec"),
                       ("videoDynamicRangeType", "hdr"), ("audioCodec", "audio_codec"),
                       ("audioChannels", "audio_channels"), ("audioLanguages", "audio_languages"),
                       ("subtitles", "subtitles")):
        if info.get(key) not in (None, "", 0):
            out[label] = info[key]
    return out


def _pick(options: list[dict], wanted, what: str, keys, label, service: str) -> dict:
    if wanted is None or str(wanted).strip() == "":
        if len(options) == 1:
            return options[0]
        names = ", ".join(label(o) for o in options) or "none"
        raise tool_error(f"Choose a {what}: {service} has {len(options)} ({names}).")
    needle = str(wanted).strip().rstrip("/").lower()
    match = next((o for o in options if needle in keys(o)), None)
    if match is None:
        names = ", ".join(label(o) for o in options) or "none"
        raise tool_error(f"No {service} {what} '{wanted}'. Available: {names}.")
    return match


def check_arr_connection(service: ArrService) -> None:
    """Log whether Radarr/Sonarr is reachable and its version. Never raises."""
    try:
        r = httpx.get(
            f"{service.url}{service.status_path}",
            headers={"X-Api-Key": service.api_key},
            timeout=10.0,
            verify=service.verify_ssl,
        )
    except httpx.HTTPError as e:
        log.warning("Can't reach %s at %s (%s). Its tools will fail until it is reachable.", service.name, service.url, e)
        return
    if r.status_code == 401:
        log.warning("%s at %s rejected the API key (401).", service.name, service.url)
        return
    if r.is_error:
        log.warning("%s at %s returned %s for %s.", service.name, service.url, r.status_code, service.status_path)
        return
    try:
        version = r.json().get("version", "unknown")
    except ValueError:
        log.warning("%s at %s didn't return JSON. Is the URL (and any URL base) right?", service.name, service.url)
        return
    log.info("Connected to %s %s at %s", service.name, version, service.url)
