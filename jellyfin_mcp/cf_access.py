"""Accept requests that Cloudflare Access already signed in, for Claude's web and mobile connectors.

Put the server on a Cloudflare Tunnel hostname, protect it with an Access application that has
managed OAuth turned on, and Claude's connectors sign in through Access. Access then forwards each
request with a JWT it signed in the Cf-Access-Jwt-Assertion header. This module checks that JWT
against the team's public keys, its issuer and the application's AUD tag, so a forged header, for
example from the LAN, gets nowhere. MCP_AUTH_TOKEN keeps working alongside for Claude Code.
"""

from __future__ import annotations

import hmac
import logging

import httpx2
from fastmcp.server.auth import AccessToken, TokenVerifier
from fastmcp.server.auth.providers.jwt import JWTVerifier
from starlette.middleware import Middleware

from .config import CloudflareAccess

log = logging.getLogger("jellyfin_mcp")

ACCESS_HEADER = b"cf-access-jwt-assertion"


class ServerAuth(TokenVerifier):
    """MCP_AUTH_TOKEN (compared in constant time) and/or Cloudflare Access's signed JWT."""

    def __init__(self, token: str = "", access: CloudflareAccess | None = None,
                 http_client: httpx2.AsyncClient | None = None):
        super().__init__()
        self._token = token
        self._access = access
        # Fetches the team's signing keys from <team>/cdn-cgi/access/certs and caches them.
        self._jwt = JWTVerifier(
            jwks_uri=access.certs_url, issuer=access.issuer, audience=access.aud,
            algorithm="RS256", http_client=http_client,
        ) if access else None
        self._seen: set[str] = set()

    def get_middleware(self) -> list:
        extra = [Middleware(AccessHeaderMiddleware)] if self._access else []
        return [*extra, *super().get_middleware()]

    async def verify_token(self, token: str) -> AccessToken | None:
        if self._token and hmac.compare_digest(token.encode(), self._token.encode()):
            return AccessToken(token=token, client_id="jellyfin-mcp-client", scopes=[])
        if self._jwt is None or token.count(".") != 2:
            return None
        verified = await self._jwt.verify_token(token)
        if verified is None:
            return None
        claims = verified.claims or {}
        # People sign in with an email; Access service tokens carry common_name instead.
        who = claims.get("email") or claims.get("common_name") or verified.subject or "unknown"
        if who not in self._seen:  # log each identity once, not every request
            self._seen.add(who)
            log.info("Cloudflare Access sign-in: %s", who)
        return AccessToken(token=token, client_id="cloudflare-access", scopes=[],
                           subject=verified.subject, claims={"email": claims.get("email"), "via": "cloudflare-access"})


class AccessHeaderMiddleware:
    """Hand Cloudflare Access's JWT to the bearer-token check.

    When Cf-Access-Jwt-Assertion is present it replaces any Authorization header: behind Access,
    that header holds the token Claude got from Access, which only Access itself can check.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            assertion = next((v for k, v in scope["headers"] if k.lower() == ACCESS_HEADER), None)
            if assertion:
                headers = [(k, v) for k, v in scope["headers"] if k.lower() != b"authorization"]
                headers.append((b"authorization", b"Bearer " + assertion))
                scope = {**scope, "headers": headers}
        await self.app(scope, receive, send)
