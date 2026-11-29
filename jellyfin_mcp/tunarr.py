"""Client for Tunarr (https://github.com/chrisbenincasa/tunarr), which builds live-TV channels.

Tunarr has no API key. Its API is open unless Tunarr runs with TUNARR_BASIC_AUTH_USER /
TUNARR_BASIC_AUTH_PASSWORD, which protects every route with HTTP Basic auth. Errors use
ArrClient's readable messages.
"""

from __future__ import annotations

import logging
from typing import Any

import httpx

from .arr import ArrClient
from .client import tool_error
from .config import TunarrService

log = logging.getLogger("jellyfin_mcp")


class TunarrClient(ArrClient):
    def __init__(self, service: TunarrService, transport: httpx.AsyncBaseTransport | None = None):
        super().__init__(service, transport=transport)  # type: ignore[arg-type]
        self._jellyfin_sources: list[dict] | None = None

    def _auth(self) -> dict[str, Any]:
        options: dict[str, Any] = {"headers": {"Accept": "application/json"}}
        if self.service.username:
            options["auth"] = httpx.BasicAuth(self.service.username, self.service.password)
        return options

    def _unauthorized_message(self) -> str:
        if self.service.username:
            return "Tunarr rejected the sign-in (401). Check TUNARR_USERNAME and TUNARR_PASSWORD."
        return (
            "Tunarr asks for a sign-in (401). Set TUNARR_USERNAME and TUNARR_PASSWORD to Tunarr's "
            "TUNARR_BASIC_AUTH_USER and TUNARR_BASIC_AUTH_PASSWORD."
        )

    async def channels(self) -> list[dict]:
        return await self.get("/api/channels") or []

    async def find_channel(self, wanted: str | int) -> dict:
        """A channel by number, ID, or name (case-insensitive), from GET /api/channels."""
        return _match_channel(await self.channels(), wanted)

    async def find_channels(self, wanted: str) -> list[dict]:
        """Channels from a comma-separated list of numbers, names or IDs, or "all"."""
        channels = await self.channels()
        if str(wanted).strip().lower() == "all":
            return sorted(channels, key=lambda c: c.get("number") or 0)
        parts = [p.strip() for p in str(wanted).split(",") if p.strip()]
        if not parts:
            raise tool_error('Name at least one channel, or "all".')
        found: dict[str, dict] = {}
        for part in parts:
            c = _match_channel(channels, part)
            found.setdefault(c["id"], c)
        return list(found.values())

    async def jellyfin_sources(self) -> list[dict]:
        """Tunarr's Jellyfin media sources (id, name, uri). Never includes their access tokens."""
        if self._jellyfin_sources is None:
            sources = await self.get("/api/media-sources") or []
            self._jellyfin_sources = [
                {"id": s["id"], "name": s.get("name", ""), "uri": s.get("uri", "")}
                for s in sources
                if s.get("type") == "jellyfin" and s.get("id")
            ]
        return self._jellyfin_sources

    async def lookup_jellyfin_items(self, item_ids: list[str]) -> dict[str, dict]:
        """Tunarr programs for Jellyfin item IDs, keyed by the Jellyfin ID.

        Tunarr knows only the items its library scans have imported, so IDs from libraries
        Tunarr doesn't sync are missing from the result.
        """
        sources = await self.jellyfin_sources()
        if not sources:
            raise tool_error(
                "Tunarr has no Jellyfin media source. Add this Jellyfin server under "
                "Settings → Media Sources in Tunarr, enable its libraries, and let it scan."
            )
        found: dict[str, dict] = {}
        wanted = [plain_id(i) for i in item_ids]
        for start in range(0, len(wanted), 200):
            chunk = wanted[start:start + 200]
            keys = [f"jellyfin|{s['id']}|{i}" for s in sources for i in chunk]
            result = await self.post("/api/programming/batch/lookup", json={"externalIds": keys}) or {}
            for program in result.values():
                key = plain_id(program.get("externalId"))
                if key and key not in found:
                    found[key] = program
        return found


def _match_channel(channels: list[dict], wanted: str | int) -> dict:
    needle = str(wanted).strip()
    lowered = needle.lower()
    match = (
        next((c for c in channels if str(c.get("number")) == needle), None)
        or next((c for c in channels if str(c.get("id", "")).lower() == lowered), None)
        or next((c for c in channels if str(c.get("name", "")).strip().lower() == lowered), None)
    )
    if match is None:
        listed = ", ".join(f"{c.get('number')} {c.get('name')}" for c in channels[:30]) or "none"
        raise tool_error(f"No Tunarr channel '{wanted}'. Channels: {listed}.")
    return match


def plain_id(item_id: str | None) -> str:
    """Jellyfin IDs as Tunarr stores them: 32 hex digits, no dashes, lower case."""
    return (item_id or "").replace("-", "").strip().lower()


def check_tunarr_connection(service: TunarrService) -> None:
    """Log whether Tunarr is reachable and its version. Never raises."""
    auth = httpx.BasicAuth(service.username, service.password) if service.username else None
    try:
        r = httpx.get(f"{service.url}{service.status_path}", auth=auth, timeout=10.0, verify=service.verify_ssl)
    except httpx.HTTPError as e:
        log.warning("Can't reach Tunarr at %s (%s). Its tools will fail until it is reachable.", service.url, e)
        return
    if r.status_code == 401:
        log.warning("Tunarr at %s wants a sign-in (401). Check TUNARR_USERNAME/TUNARR_PASSWORD.", service.url)
        return
    if r.is_error:
        log.warning("Tunarr at %s returned %s for %s.", service.url, r.status_code, service.status_path)
        return
    try:
        version = r.json().get("tunarr", "unknown")
    except (ValueError, AttributeError):
        log.warning("Tunarr at %s didn't return JSON for %s. Is TUNARR_URL right?", service.url, service.status_path)
        return
    log.info("Connected to Tunarr %s at %s", version, service.url)
