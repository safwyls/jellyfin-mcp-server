"""GitHub sign-in, so Claude's web, desktop and mobile connectors can reach the server.

Those connectors can't send a bearer token; they sign in with OAuth instead. FastMCP's
GitHubProvider runs that side: client registration, a consent page on this server, the GitHub
sign-in, and swapping GitHub's token for one of its own. This adds the part it leaves out: only
the GitHub accounts in MCP_GITHUB_ALLOWED_USERS get in. Everyone else who signs in is refused
on every request.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

import fastmcp
from fastmcp.server.auth import AccessToken
from fastmcp.server.auth.providers.github import GitHubProvider

from .config import ConfigError, Settings

log = logging.getLogger("jellyfin_mcp")

# Reading the profile is all that's needed to know who signed in.
GITHUB_SCOPES = ["read:user"]
# GitHub is asked who a token belongs to at most this often (it's otherwise two API calls per request).
VERIFY_CACHE_SECONDS = 300


def is_allowed(allowed: tuple[str, ...], user_id: str | None, login: str | None) -> bool:
    """Entries are numeric GitHub user IDs or logins (case-insensitive)."""
    for entry in allowed:
        if entry.isdigit():
            if user_id is not None and entry == str(user_id):
                return True
        elif login and entry.lower() == login.lower():
            return True
    return False


class AllowedGitHubProvider(GitHubProvider):
    """GitHubProvider that accepts only the listed GitHub accounts."""

    def __init__(self, *, allowed_users: tuple[str, ...], **kwargs):
        super().__init__(**kwargs)
        self.allowed_users = allowed_users
        self._seen: set[str] = set()

    async def load_access_token(self, token: str) -> AccessToken | None:  # type: ignore[override]
        access = await super().load_access_token(token)
        if access is None:
            return None
        login = (access.claims or {}).get("login")
        user_id = access.subject
        allowed = is_allowed(self.allowed_users, user_id, login)
        if f"{user_id}:{allowed}" not in self._seen:  # log each account once, not every request
            self._seen.add(f"{user_id}:{allowed}")
            if allowed:
                log.info("GitHub user %s (ID %s) signed in", login, user_id)
            else:
                log.warning("Refused GitHub user %s (ID %s): not in MCP_GITHUB_ALLOWED_USERS", login, user_id)
        return access if allowed else None


def oauth_storage_dir(settings: Settings) -> Path:
    """Where sign-ins and client registrations are kept (encrypted), so restarts keep them."""
    return Path(settings.data_dir) / "oauth"


def github_auth(settings: Settings) -> AllowedGitHubProvider:
    github = settings.github
    assert github is not None
    storage = oauth_storage_dir(settings)
    try:
        storage.mkdir(parents=True, exist_ok=True)
        if not os.access(storage, os.W_OK):
            raise PermissionError(f"{storage} isn't writable")
    except OSError as e:
        raise ConfigError(
            f"GitHub sign-in keeps its sign-ins in {storage}, which can't be written ({e}). Mount a "
            "volume at JELLYFIN_MCP_DATA_DIR (/data in Docker) that this container's user can write."
        ) from e
    # FastMCP keeps OAuth state under its home folder (FASTMCP_HOME); point it at our data folder.
    fastmcp.settings.home = storage
    return AllowedGitHubProvider(
        allowed_users=github.allowed_users,
        client_id=github.client_id,
        client_secret=github.client_secret,
        base_url=settings.public_url,
        required_scopes=GITHUB_SCOPES,
        cache_ttl_seconds=VERIFY_CACHE_SECONDS,
        allowed_client_redirect_uris=list(github.redirect_uris),
    )
