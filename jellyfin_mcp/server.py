"""Build the FastMCP server and run it over stdio or HTTP."""

from __future__ import annotations

import hmac
import logging
import sys

import httpx
from fastmcp import FastMCP
from fastmcp.server.auth import AccessToken, AuthProvider, MultiAuth, TokenVerifier
from starlette.requests import Request
from starlette.responses import JSONResponse

from . import connect
from .arr import ArrClient, check_arr_connection
from .client import JellyfinClient, check_connection
from .config import ConfigError, Settings, load_dotenv_files, load_settings
from .github_auth import github_auth
from .links import LinkStore, LinkVerifier, RedactLinkSecrets
from .registry import ToolRegistrar
from .tools import (
    admin,
    boxsets,
    browse,
    files,
    images,
    library,
    metadata,
    playlists,
    radarr,
    seerr,
    sessions,
    shows,
    sonarr,
    status,
    subtitles,
    tasks,
    userdata,
)

log = logging.getLogger("jellyfin_mcp")

INSTRUCTIONS = """\
Tools for one Jellyfin media server. IDs come from list/search/browse tools; never guess them.
Use browse_library for filtered listings (genre, person, studio, year, watched, favorites),
search_media for keyword lookups, and the shows tools for seasons, episodes and next-up.
Per-user tools default to the server's configured user; pass `user` to act for another one.
To play or control something on a device, call list_sessions first and use its session ID or device name.
"""
_ARR_INSTRUCTIONS = """\
Radarr/Sonarr tools accept Jellyfin item IDs directly (jellyfin_item_id). Files they manage must be
renamed or removed through radarr_*/sonarr_* tools, not the file tools.
"""
_SEERR_INSTRUCTIONS = """\
To add a new movie or show, request it with seerr_search then seerr_request: Seerr applies its approval
rules and quotas, records who asked, and sends it to Radarr/Sonarr with its own defaults.
Use seerr_request_status to answer "is my request ready yet?".
"""
_SEERR_AND_ARR_INSTRUCTIONS = """\
Seerr is configured, so do not add titles with radarr_add_movie/sonarr_add_series unless the user
explicitly asks to bypass Seerr (those tools are admin-only here). Searching, profile changes and
other Radarr/Sonarr tools are fine for titles that are already added.
"""


_USER_MODE_INSTRUCTIONS = """\
Tools for one Jellyfin media server, acting as the signed-in user who owns this connection: their
libraries, watch history, favorites, playlists and devices. IDs come from list/search/browse tools;
never guess them. Use browse_library for filtered listings (genre, person, studio, year, watched,
favorites), search_media for keyword lookups, and the shows tools for seasons, episodes and next-up.
To play or control something on one of the user's devices, call list_sessions first and use its
session ID or device name.
"""
_USER_MODE_SEERR = """\
To get a movie or show that isn't in the library, find it with seerr_search and request it with
seerr_request; the request is made in the user's name. Use seerr_request_status or
seerr_list_requests to answer "is my request ready yet?".
"""


def build_instructions(settings: Settings) -> str:
    """Server instructions for the model, including routing rules for the configured services."""
    if settings.user_mode:
        return _USER_MODE_INSTRUCTIONS + (_USER_MODE_SEERR if settings.seerr else "")
    parts = [INSTRUCTIONS]
    has_arr = bool(settings.radarr or settings.sonarr)
    if has_arr:
        parts.append(_ARR_INSTRUCTIONS)
    if settings.seerr:
        parts.append(_SEERR_INSTRUCTIONS)
        if has_arr:
            parts.append(_SEERR_AND_ARR_INSTRUCTIONS)
    return "".join(parts)


class StaticBearerVerifier(TokenVerifier):
    """Accepts a single shared bearer token, compared in constant time."""

    def __init__(self, token: str):
        super().__init__()
        self._token = token

    async def verify_token(self, token: str) -> AccessToken | None:
        if hmac.compare_digest(token.encode(), self._token.encode()):
            return AccessToken(token=token, client_id="jellyfin-mcp-client", scopes=[])
        return None


def create_server(
    settings: Settings,
    *,
    http_transport: httpx.AsyncBaseTransport | None = None,
) -> FastMCP:
    """Create the MCP server. ``http_transport`` lets tests swap in a mock Jellyfin.

    In user mode, people connect with personal links from /connect (Jellyfin Quick Connect)
    and every tool call runs as the link's Jellyfin user.
    """
    links = LinkStore(settings.data_dir) if settings.user_mode else None
    auth: AuthProvider | None
    if links is not None:
        auth = LinkVerifier(links, mcp_path=settings.path)
    elif settings.github:
        # Claude's connectors sign in with GitHub. MCP_AUTH_TOKEN, if set, keeps working
        # alongside for clients that send a bearer token (Claude Code). The GitHub side checks
        # its own scopes, so the combination requires none (a static token carries none).
        github = github_auth(settings)
        auth = MultiAuth(server=github, verifiers=[StaticBearerVerifier(settings.auth_token)],
                         required_scopes=[]) if settings.auth_token else github
    elif settings.transport != "stdio" and settings.auth_token:
        auth = StaticBearerVerifier(settings.auth_token)
    else:
        auth = None
    mcp = FastMCP("jellyfin", instructions=build_instructions(settings), auth=auth)

    @mcp.custom_route("/health", methods=["GET"])
    async def health(_request: Request) -> JSONResponse:
        """Unauthenticated liveness check for Docker / TrueNAS health checks."""
        return JSONResponse({"status": "ok"})

    if links is not None:
        connect.register_routes(mcp, connect.QuickConnectFlow(settings, links, transport=http_transport))

    jf = JellyfinClient(settings, transport=http_transport, links=links)
    tool = ToolRegistrar(mcp, settings)
    for module in (
        library,
        browse,
        shows,
        userdata,
        playlists,
        boxsets,
        metadata,
        images,
        subtitles,
        sessions,
        tasks,
        status,
        admin,
    ):
        module.register(tool, jf)

    # Radarr / Sonarr tools exist only when configured; the file tools use them to avoid
    # renaming or trashing files those apps track.
    radarr_client = ArrClient(settings.radarr, transport=http_transport) if settings.radarr else None
    sonarr_client = ArrClient(settings.sonarr, transport=http_transport) if settings.sonarr else None
    # With Seerr configured, adding titles goes through Seerr; direct adds become admin-only.
    via_seerr = settings.seerr is not None
    if radarr_client:
        radarr.register(tool, jf, radarr_client, seerr_configured=via_seerr)
    if sonarr_client:
        sonarr.register(tool, jf, sonarr_client, seerr_configured=via_seerr)
    files.register(tool, jf, radarr=radarr_client, sonarr=sonarr_client)
    if settings.seerr:
        seerr.register(tool, jf, ArrClient(settings.seerr, transport=http_transport),
                       radarr=radarr_client, sonarr=sonarr_client)

    if links is not None:
        log.info("User mode: %d personal link(s); new ones at %s/connect", len(links), settings.public_url)
    if settings.github:
        log.info("GitHub sign-in on for %s at %s%s", ", ".join(settings.github.allowed_users),
                 settings.public_url, settings.path)
    services = [s.name for s in (settings.radarr, settings.sonarr, settings.seerr) if s]
    log.info(
        "Mode '%s': %d tools enabled%s%s",
        settings.mode,
        len(tool.registered),
        f" (with {', '.join(services)})" if services else "",
        f", {len(tool.skipped)} hidden ({', '.join(tool.skipped)})" if tool.skipped else "",
    )
    return mcp


def main() -> None:
    # Logs go to stderr: in stdio mode, stdout carries the MCP protocol.
    logging.basicConfig(
        level=logging.INFO, stream=sys.stderr, format="%(levelname)s %(name)s: %(message)s"
    )
    load_dotenv_files()
    try:
        settings = load_settings()
    except ConfigError as e:
        sys.exit(f"Configuration error: {e}")

    try:
        mcp = create_server(settings)
    except ConfigError as e:
        sys.exit(f"Configuration error: {e}")

    if settings.transport == "stdio":
        mcp.run(show_banner=False)
        return

    if not settings.auth_token and not settings.user_mode and not settings.github:
        log.warning(
            "MCP_AUTH_TOKEN is not set; the MCP endpoint is open to anyone who can reach it."
        )
    check_connection(settings)
    for service in (settings.radarr, settings.sonarr, settings.seerr):
        if service:
            check_arr_connection(service)
    if settings.mode == "admin":
        files.log_mount_status(settings)
    # Link secrets travel in request paths; keep them out of the access log.
    logging.getLogger("uvicorn.access").addFilter(RedactLinkSecrets())
    mcp.run(
        transport=settings.transport,  # type: ignore[arg-type]
        host=settings.host,
        port=settings.port,
        path=settings.path,
        show_banner=False,
        **http_options(settings),
    )


def http_options(settings: Settings) -> dict:
    """Extra run() options for HTTP: TLS when a certificate is configured."""
    options: dict = {}
    if settings.tls_cert:
        options["uvicorn_config"] = {"ssl_certfile": settings.tls_cert, "ssl_keyfile": settings.tls_key}
        log.info("Serving HTTPS with %s", settings.tls_cert)
    return options
