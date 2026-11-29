"""Async Jellyfin HTTP client with readable errors and cached user lookup."""

from __future__ import annotations

import contextlib
import logging
import re
import time
from collections.abc import AsyncIterator, Iterator
from typing import Any

import httpx
from fastmcp.exceptions import ToolError

from .config import Settings
from .links import Link, LinkStore, current_link

log = logging.getLogger("jellyfin_mcp")

# How a personal link's Quick Connect sign-in shows up in the user's Jellyfin devices.
LINK_DEVICE = "Jellyfin MCP link"

# Oldest Jellyfin release these tools are written against.
MIN_SUPPORTED_VERSION = (10, 8)
_USERS_TTL_SECONDS = 300


CLIENT_NAME = "JellyfinMCP"
DEVICE_ID = "jellyfin-mcp"


def auth_header(
    token: str | None,
    device_id: str = DEVICE_ID,
    device: str = "Jellyfin MCP Server",
) -> str:
    """Jellyfin's MediaBrowser auth header. Without a token it only identifies the client."""
    fields = {"Token": token} if token else {}
    fields.update(Client=CLIENT_NAME, Version="1.0.0", DeviceId=device_id, Device=device)
    return "MediaBrowser " + ", ".join(f'{k}="{v}"' for k, v in fields.items())


def same_id(a: str | None, b: str | None) -> bool:
    """Compare Jellyfin GUIDs, which appear both with and without dashes."""
    return bool(a and b) and a.replace("-", "").lower() == b.replace("-", "").lower()


def parse_version(version: str | None) -> tuple[int, ...]:
    """'10.10.3' -> (10, 10, 3); '10.9.0-rc1' -> (10, 9, 0). Unparseable parts become 0."""
    parts: list[int] = []
    for piece in (version or "").split("."):
        digits = re.match(r"\d+", piece)
        parts.append(int(digits.group()) if digits else 0)
    return tuple(parts)


def tool_error(message: str) -> ToolError:
    """Build a ToolError for an expected failure, logging it here as one readable line.

    FastMCP 4 logs ToolErrors with no traceback but also without their message, so the
    message is logged here and FastMCP's own line is demoted to DEBUG.
    """
    log.warning("Tool failed: %s", message)
    return ToolError(message, log_level=logging.DEBUG)


def _body_snippet(response: httpx.Response, limit: int = 200) -> str:
    text = response.text.strip().replace("\n", " ")
    return text[:limit] + ("..." if len(text) > limit else "")


def error_for_response(response: httpx.Response, method: str, path: str) -> ToolError:
    """Turn a failed Jellyfin response into a message an LLM (and a human) can act on."""
    code = response.status_code
    where = f"{method} {path}"
    if code == 401:
        return tool_error(
            "Jellyfin rejected the API key (401 Unauthorized). Check JELLYFIN_API_KEY."
        )
    if code == 403:
        return tool_error(
            f"Jellyfin refused {where} (403 Forbidden). The API key or user lacks "
            "permission for this action."
        )
    if code == 404:
        return tool_error(
            f"Not found (404) for {where}. The ID is probably wrong or the item was "
            "deleted; look it up again with a search or list tool."
        )
    if 400 <= code < 500:
        detail = _body_snippet(response)
        return tool_error(
            f"Jellyfin rejected {where} ({code}). {detail or 'Check the arguments.'}"
        )
    return tool_error(
        f"Jellyfin server error ({code}) on {where}. {_body_snippet(response)}".rstrip()
    )


class JellyfinClient:
    """Talks to Jellyfin with the API key, or in user mode with the caller's own token.

    In user mode there is no API key: every request uses the Jellyfin token of the link
    the MCP request came in on, and fails if there is none.
    """

    def __init__(
        self,
        settings: Settings,
        transport: httpx.AsyncBaseTransport | None = None,
        links: LinkStore | None = None,
    ):
        self.settings = settings
        self._transport = transport
        self._http: httpx.AsyncClient | None = None
        self._users: list[dict] | None = None
        self._users_fetched_at = 0.0
        self._default_user_id: str | None = None
        self._version: tuple[int, ...] | None = None
        self.links = links
        if settings.user_mode and links is None:
            raise ValueError("User mode needs a LinkStore.")

    @property
    def user_mode(self) -> bool:
        return self.settings.user_mode

    # -- low-level -----------------------------------------------------------

    def _client(self) -> httpx.AsyncClient:
        if self._http is None:
            # User mode sets no default credentials, so nothing can fall back to an admin key.
            headers = {} if self.user_mode else {"Authorization": auth_header(self.settings.jellyfin_api_key)}
            self._http = httpx.AsyncClient(
                base_url=self.settings.jellyfin_url,
                headers=headers,
                timeout=30.0,
                verify=self.settings.jellyfin_verify_ssl,
                transport=self._transport,
            )
        return self._http

    def caller(self) -> Link:
        """User mode: the link (and so the Jellyfin user) this tool call runs as."""
        link = current_link(self.links) if self.links else None
        if link is None:
            raise tool_error(
                "This connection isn't signed in to Jellyfin. Get a personal link at "
                f"{self.settings.public_url}/connect and connect with that."
            )
        return link

    def _request_headers(self) -> tuple[dict[str, str] | None, Link | None]:
        if not self.user_mode:
            return None, None
        link = self.caller()
        return {"Authorization": auth_header(link.token, device_id=link.device_id, device=LINK_DEVICE)}, link

    def _revoked(self, link: Link) -> ToolError:
        """Jellyfin stopped accepting a link's token (signed out or device removed)."""
        if self.links:
            self.links.remove(link.id)
        return tool_error(
            "Jellyfin no longer accepts this link's sign-in (it was signed out or the device was "
            f"removed). Get a new link at {self.settings.public_url}/connect."
        )

    async def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: Any = None,
        timeout: float | None = None,
    ) -> Any:
        """Send a request. ``timeout`` overrides the 30 s default for slow calls."""
        headers, link = self._request_headers()
        with self._transport_errors(method, path):
            r = await self._client().request(
                method,
                path,
                params=params,
                json=json,
                headers=headers,
                timeout=timeout if timeout is not None else httpx.USE_CLIENT_DEFAULT,
            )

        if r.is_error:
            if r.status_code == 401 and link is not None:
                raise self._revoked(link)
            raise error_for_response(r, method, path)
        if r.status_code == 204 or not r.content:
            return None
        try:
            return r.json()
        except ValueError as e:
            raise tool_error(
                f"Jellyfin returned a non-JSON response for {method} {path}. Is "
                "JELLYFIN_URL pointing at Jellyfin (and not a login page or proxy)?"
            ) from e

    @contextlib.contextmanager
    def _transport_errors(self, method: str, path: str) -> Iterator[None]:
        """Turn httpx connection/timeout errors into readable ToolErrors."""
        try:
            yield
        except httpx.ConnectError as e:
            raise tool_error(
                f"Can't reach Jellyfin at {self.settings.jellyfin_url} ({e}). Check "
                "JELLYFIN_URL and that the server is running and reachable from here."
            ) from e
        except httpx.TimeoutException as e:
            raise tool_error(
                f"Jellyfin at {self.settings.jellyfin_url} didn't respond in time "
                f"({method} {path}). Try again, or use a smaller limit."
            ) from e
        except httpx.HTTPError as e:
            raise tool_error(f"Request to Jellyfin failed ({method} {path}): {e}") from e

    async def stream_lines(
        self, path: str, params: dict[str, Any] | None = None, timeout: float = 120.0
    ) -> AsyncIterator[str]:
        """Yield a text response line by line without holding the whole body in memory."""
        headers, link = self._request_headers()
        with self._transport_errors("GET", path):
            async with self._client().stream("GET", path, params=params, headers=headers, timeout=timeout) as r:
                if r.is_error:
                    await r.aread()
                    if r.status_code == 401 and link is not None:
                        raise self._revoked(link)
                    raise error_for_response(r, "GET", path)
                async for line in r.aiter_lines():
                    yield line

    async def get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        return await self.request("GET", path, params=params)

    async def post(
        self,
        path: str,
        json: Any = None,
        params: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> Any:
        return await self.request("POST", path, params=params, json=json, timeout=timeout)

    async def delete(self, path: str, params: dict[str, Any] | None = None) -> Any:
        return await self.request("DELETE", path, params=params)

    async def server_version(self) -> tuple[int, ...]:
        """Jellyfin version as a tuple, fetched once. Used to pick version-specific routes."""
        if self._version is None:
            # The public route needs no admin rights, which user mode doesn't have.
            info = await self.get("/System/Info/Public" if self.user_mode else "/System/Info")
            self._version = parse_version(info.get("Version"))
        return self._version

    async def uses_user_query_routes(self) -> bool:
        """True on Jellyfin 10.9+, which moved per-user routes from /Users/{id}/... to ?userId=."""
        return await self.server_version() >= (10, 9)

    async def get_item(
        self, item_id: str, user: str | None = None, fields: str | None = None
    ) -> dict:
        """Fetch one item as seen by a user, using the route this server version supports."""
        user_id = await self.user_id(user)
        params: dict[str, Any] = {"Fields": fields} if fields else {}
        if await self.uses_user_query_routes():
            return await self.get(f"/Items/{item_id}", params={"userId": user_id, **params})
        return await self.get(f"/Users/{user_id}/Items/{item_id}", params=params)

    async def items(self, params: dict[str, Any], user: str | None = None) -> dict:
        """GET /Items as a user. Use this for every item listing, never a bare GET /Items.

        Without userId, Jellyfin 12 answers /Items with the wrong set (top-level folders and
        collections) and ignores IncludeItemTypes, so listings silently come back short.
        An explicit userId in ``params`` wins over ``user``.
        """
        return await self.get("/Items", params={"userId": await self.user_id(user), **params})

    async def require_type(self, item_id: str, expected: str, what: str) -> dict:
        """Fetch an item and refuse to continue unless its Type is ``expected``.

        Guards destructive calls like DELETE /Items/{id}, which would otherwise delete
        whatever the ID points at, including media files on disk.
        """
        item = await self.get_item(item_id)
        actual = item.get("Type", "unknown")
        if actual != expected:
            raise tool_error(
                f"Refusing: {item_id} is a {actual} ('{item.get('Name', '')}'), not a {what}. "
                f"Check the ID."
            )
        return item

    # -- users ---------------------------------------------------------------

    async def _list_users(self) -> list[dict]:
        if self._users is None or time.monotonic() - self._users_fetched_at > _USERS_TTL_SECONDS:
            self._users = await self.get("/Users") or []
            self._users_fetched_at = time.monotonic()
        return self._users

    async def user_id(self, username: str | None = None) -> str:
        """Resolve a Jellyfin username to its ID (defaults to JELLYFIN_USERNAME).

        API-key auth doesn't support /Users/Me, so users are looked up by name.
        In user mode it is always the caller, and naming anyone else is refused.
        """
        if self.user_mode:
            link = self.caller()
            if username and username.strip().lower() != link.user_name.lower():
                raise tool_error(f"This connection belongs to {link.user_name}; it can't act for '{username}'.")
            return link.user_id

        wanted = (username or self.settings.jellyfin_username).strip()
        is_default = not username or wanted.lower() == self.settings.jellyfin_username.lower()
        if is_default and self._default_user_id:
            return self._default_user_id

        users = await self._list_users()
        match = next((u for u in users if u.get("Name", "").lower() == wanted.lower()), None)
        if not match:
            available = ", ".join(u.get("Name", "") for u in users) or "none"
            raise tool_error(f"Jellyfin user '{wanted}' not found. Available users: {available}")
        if is_default:
            self._default_user_id = match["Id"]
        return match["Id"]

    async def aclose(self) -> None:
        if self._http is not None:
            await self._http.aclose()
            self._http = None


def check_connection(settings: Settings) -> None:
    """Log whether Jellyfin is reachable and which version it runs. Never raises.

    Uses a short-lived sync request so it can run before the server's event loop starts.
    """
    # User mode has no API key; the public route still reports the version.
    route = "/System/Info/Public" if settings.user_mode else "/System/Info"
    try:
        r = httpx.get(
            f"{settings.jellyfin_url}{route}",
            headers={"Authorization": auth_header(settings.jellyfin_api_key or None)},
            timeout=10.0,
            verify=settings.jellyfin_verify_ssl,
        )
    except httpx.HTTPError as e:
        log.warning(
            "Can't reach Jellyfin at %s (%s). Tools will fail until it is reachable.",
            settings.jellyfin_url,
            e,
        )
        return
    if r.status_code == 401:
        log.warning("Jellyfin at %s rejected the API key (401).", settings.jellyfin_url)
        return
    if r.is_error:
        log.warning("Jellyfin at %s returned %s for %s.", settings.jellyfin_url, r.status_code, route)
        return
    try:
        info = r.json()
    except ValueError:
        log.warning("%s%s did not return JSON. Is JELLYFIN_URL correct?", settings.jellyfin_url, route)
        return
    version = info.get("Version", "unknown")
    log.info(
        "Connected to Jellyfin %s (%s) at %s",
        version,
        info.get("ServerName", "?"),
        settings.jellyfin_url,
    )
    if parse_version(version)[:2] < MIN_SUPPORTED_VERSION:
        log.warning(
            "Jellyfin %s is older than %s; some tools may not work.",
            version,
            ".".join(map(str, MIN_SUPPORTED_VERSION)),
        )
