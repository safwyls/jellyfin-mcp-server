"""Personal connection links for user mode.

Each link belongs to one Jellyfin user and carries the Jellyfin access token that user
approved through Quick Connect. People put the link (or its secret as a bearer token)
into their MCP client, and every tool call then runs as them, with Jellyfin enforcing
their own library access, parental controls and playlist ownership.

Only a SHA-256 hash of each link's secret is stored, so the file can't be turned back
into working links. It does hold the Jellyfin tokens, so keep the data folder private.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import secrets
import tempfile
import threading
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

from fastmcp.server.auth import AccessToken, TokenVerifier
from fastmcp.server.dependencies import get_access_token
from starlette.middleware import Middleware

log = logging.getLogger("jellyfin_mcp")

LINKS_FILE = "links.json"
SECRET_PREFIX = "jfmcp_"
# Personal MCP endpoints look like /u/<secret>/mcp.
LINK_PATH_PREFIX = "/u/"


@dataclass(frozen=True)
class Link:
    id: str  # short public ID, safe to log
    user_id: str
    user_name: str
    token: str  # the user's Jellyfin access token
    device_id: str
    created_at: str


def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def secret_from(value: str) -> str:
    """Accept a full link, a /u/<secret>/... path, or the bare secret."""
    value = value.strip()
    if match := re.search(r"/u/([^/?#\s]+)", value):
        return match.group(1)
    return value


class LinkStore:
    """Links keyed by the hash of their secret, saved to ``<data_dir>/links.json``."""

    def __init__(self, data_dir: str | Path):
        self.path = Path(data_dir) / LINKS_FILE
        self._lock = threading.Lock()
        self._by_hash: dict[str, Link] = {}
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            for entry in data.get("links", []):
                secret_hash = entry.pop("hash")
                self._by_hash[secret_hash] = Link(**entry)
        except (OSError, ValueError, TypeError, KeyError) as e:
            raise RuntimeError(f"Can't read {self.path}: {e}") from e
        log.info("Loaded %d personal link(s) from %s", len(self._by_hash), self.path)

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": 1,
            "links": [{"hash": h, **asdict(link)} for h, link in self._by_hash.items()],
        }
        # Write a private temp file and swap it in, so a crash never leaves half a file.
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".links-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(payload, f, indent=1)
            os.chmod(tmp, 0o600)
            os.replace(tmp, self.path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    def create(self, user_id: str, user_name: str, token: str, device_id: str) -> tuple[str, Link]:
        """Make a link and return its secret, which is shown once and never stored."""
        secret = SECRET_PREFIX + secrets.token_urlsafe(32)
        link = Link(
            id=secrets.token_hex(4),
            user_id=user_id,
            user_name=user_name,
            token=token,
            device_id=device_id,
            created_at=datetime.now(UTC).isoformat(timespec="seconds"),
        )
        with self._lock:
            self._by_hash[_hash(secret)] = link
            self._save()
        log.info("Created link %s for Jellyfin user %s", link.id, user_name)
        return secret, link

    def find(self, secret: str) -> Link | None:
        if not secret.startswith(SECRET_PREFIX):
            return None
        return self._by_hash.get(_hash(secret))

    def get(self, link_id: str | None) -> Link | None:
        if not link_id:
            return None
        return next((link for link in self._by_hash.values() if link.id == link_id), None)

    def revoke(self, secret: str) -> Link | None:
        """Remove the link with this secret. Returns it, or None if there was none."""
        with self._lock:
            link = self._by_hash.pop(_hash(secret), None)
            if link:
                self._save()
        if link:
            log.info("Revoked link %s for Jellyfin user %s", link.id, link.user_name)
        return link

    def remove(self, link_id: str) -> Link | None:
        """Remove a link by its public ID (e.g. when Jellyfin no longer accepts its token)."""
        with self._lock:
            key = next((h for h, link in self._by_hash.items() if link.id == link_id), None)
            link = self._by_hash.pop(key) if key else None
            if link:
                self._save()
        if link:
            log.info("Removed link %s for Jellyfin user %s", link.id, link.user_name)
        return link

    def __len__(self) -> int:
        return len(self._by_hash)


class LinkVerifier(TokenVerifier):
    """Accepts link secrets as bearer tokens. The access token names the link, not its secret.

    It also serves the /u/<secret>/mcp form, by putting LinkPathMiddleware in front of the
    bearer-token check (FastMCP adds an auth provider's middleware before its own).
    """

    def __init__(self, store: LinkStore, mcp_path: str = "/mcp"):
        super().__init__()
        self.store = store
        self.mcp_path = mcp_path

    def get_middleware(self) -> list:
        return [Middleware(LinkPathMiddleware, mcp_path=self.mcp_path), *super().get_middleware()]

    async def verify_token(self, token: str) -> AccessToken | None:
        link = self.store.find(token)
        if link is None:
            return None
        return AccessToken(
            token=token,
            client_id=f"link-{link.id}",
            scopes=["user"],
            subject=link.user_id,
            claims={"link_id": link.id, "jellyfin_user": link.user_name},
        )


def current_link(store: LinkStore) -> Link | None:
    """The link behind the MCP request being handled, if any."""
    token = get_access_token()
    if token is None:
        return None
    return store.get((token.claims or {}).get("link_id"))


class LinkPathMiddleware:
    """Serve personal links: /u/<secret>/mcp becomes /mcp with the secret as bearer token.

    Clients such as claude.ai's custom connectors can't send headers, so the secret rides
    in the URL path; this hands it to the normal bearer-token check.
    """

    def __init__(self, app, mcp_path: str):
        self.app = app
        self.mcp_path = "/" + mcp_path.strip("/")

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["path"].startswith(LINK_PATH_PREFIX):
            secret, _, tail = scope["path"][len(LINK_PATH_PREFIX):].partition("/")
            if secret and "/" + tail.rstrip("/") == self.mcp_path:
                headers = [(k, v) for k, v in scope["headers"] if k.lower() != b"authorization"]
                headers.append((b"authorization", f"Bearer {secret}".encode()))
                scope = {
                    **scope,
                    "path": self.mcp_path,
                    "raw_path": self.mcp_path.encode(),
                    "headers": headers,
                }
        await self.app(scope, receive, send)


class RedactLinkSecrets(logging.Filter):
    """Hide link secrets in log lines (uvicorn's access log prints request paths)."""

    _pattern = re.compile(r"/u/[^/\s\"?]+")

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(
                self._pattern.sub("/u/***", a) if isinstance(a, str) else a for a in record.args
            )
        if isinstance(record.msg, str):
            record.msg = self._pattern.sub("/u/***", record.msg)
        return True
