"""Cloudflare Access: accept requests Access signed in (its JWT), alongside MCP_AUTH_TOKEN."""

from __future__ import annotations

import httpx2
import pytest
from fastmcp.server.auth.providers.jwt import JWTVerifier, RSAKeyPair
from joserfc import jwk
from starlette.testclient import TestClient

from jellyfin_mcp.cf_access import ServerAuth
from jellyfin_mcp.config import CloudflareAccess, ConfigError
from jellyfin_mcp.server import create_server

from .conftest import make_settings

TEAM = "myteam.cloudflareaccess.com"
AUD = "4799bc36b6554c7f1a496786f76bb74f4602554b3e1f5a1702263d4c457ba6ed"
ACCESS = CloudflareAccess(team_domain=TEAM, aud=AUD)
CF_ENV = {"MCP_TRANSPORT": "http", "JELLYFIN_MCP_MODE": "admin",
          "MCP_CF_ACCESS_TEAM": "myteam", "MCP_CF_ACCESS_AUD": AUD}
INITIALIZE = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
    "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}}
MCP_HEADERS = {"Accept": "application/json, text/event-stream"}

KEYS = RSAKeyPair.generate()
OTHER_KEYS = RSAKeyPair.generate()


def jwks(pair: RSAKeyPair = KEYS, kid: str = "k1") -> dict:
    key = jwk.import_key(pair.public_key, "RSA").as_dict(private=False)
    return {"keys": [{**key, "kid": kid, "alg": "RS256", "use": "sig"}]}


def access_jwt(pair: RSAKeyPair = KEYS, *, issuer: str = f"https://{TEAM}", aud: str = AUD,
               email: str = "me@example.com", expires_in: int = 3600) -> str:
    """A JWT shaped like the one Access puts in Cf-Access-Jwt-Assertion."""
    return pair.create_token(subject="user-123", issuer=issuer, audience=[aud], kid="k1",
                             expires_in_seconds=expires_in,
                             additional_claims={"email": email, "type": "app", "country": "US"})


def certs_client(requests: list | None = None) -> httpx2.AsyncClient:
    def handler(request: httpx2.Request) -> httpx2.Response:
        if requests is not None:
            requests.append(str(request.url))
        return httpx2.Response(200, json=jwks())
    return httpx2.AsyncClient(transport=httpx2.MockTransport(handler))


# -- configuration -------------------------------------------------------------


@pytest.mark.parametrize("team", ["myteam", "myteam.cloudflareaccess.com",
                                  "https://MyTeam.cloudflareaccess.com/"])
def test_team_domain_forms(team):
    access = make_settings(**{**CF_ENV, "MCP_CF_ACCESS_TEAM": team}).cf_access
    assert access == ACCESS
    assert access.certs_url == f"https://{TEAM}/cdn-cgi/access/certs"
    assert access.issuer == f"https://{TEAM}"


def test_off_by_default():
    assert make_settings().cf_access is None


@pytest.mark.parametrize(("overrides", "message"), [
    ({"MCP_CF_ACCESS_AUD": ""}, "set MCP_CF_ACCESS_AUD too"),
    ({"MCP_CF_ACCESS_TEAM": "my team/x"}, "team domain"),
    ({"MCP_TRANSPORT": "stdio"}, "need MCP_TRANSPORT=http"),
    ({"JELLYFIN_MCP_MODE": "user", "JELLYFIN_API_KEY": "", "MCP_PUBLIC_URL": "https://mcp.example.com"},
     "doesn't apply in user mode"),
])
def test_config_errors(overrides, message):
    with pytest.raises(ConfigError, match=message):
        make_settings(**{**CF_ENV, **overrides})


# -- verification --------------------------------------------------------------


async def test_valid_access_jwt_is_accepted_and_keys_come_from_the_team():
    fetched: list = []
    auth = ServerAuth(access=ACCESS, http_client=certs_client(fetched))
    token = await auth.verify_token(access_jwt())
    assert token is not None and token.claims["email"] == "me@example.com"
    assert fetched == [f"https://{TEAM}/cdn-cgi/access/certs"]


@pytest.mark.parametrize("bad", [
    access_jwt(OTHER_KEYS),  # signed by someone else's key
    access_jwt(aud="another-application"),  # issued for a different Access application
    access_jwt(issuer="https://otherteam.cloudflareaccess.com"),  # another team
    access_jwt(expires_in=-60),  # expired
    "not-a-jwt",
])
async def test_bad_access_jwts_are_refused(bad):
    assert await ServerAuth(access=ACCESS, http_client=certs_client()).verify_token(bad) is None


async def test_static_token_still_works_alongside():
    auth = ServerAuth("lan-token", ACCESS, http_client=certs_client())
    assert (await auth.verify_token("lan-token")).client_id == "jellyfin-mcp-client"
    assert await auth.verify_token("wrong") is None


# -- over HTTP -----------------------------------------------------------------


@pytest.fixture
def web(monkeypatch, jf):
    async def fake_certs(self):
        return jwks()

    monkeypatch.setattr(JWTVerifier, "_fetch_jwks", fake_certs)
    settings = make_settings(**{**CF_ENV, "MCP_AUTH_TOKEN": "lan-token"})
    with TestClient(create_server(settings).http_app(path="/mcp")) as client:
        yield client


def post(web, **headers):
    return web.post("/mcp", json=INITIALIZE, headers={**MCP_HEADERS, **headers})


def test_requests_through_access_get_in(web):
    assert post(web, **{"Cf-Access-Jwt-Assertion": access_jwt()}).status_code == 200
    # Behind Access, Authorization holds the token Claude got from Access; the JWT header wins.
    both = {"Cf-Access-Jwt-Assertion": access_jwt(), "Authorization": "Bearer access-oauth-token"}
    assert post(web, **both).status_code == 200


def test_forged_access_headers_are_refused(web):
    assert post(web, **{"Cf-Access-Jwt-Assertion": access_jwt(OTHER_KEYS)}).status_code == 401
    assert post(web, **{"Cf-Access-Jwt-Assertion": "forged"}).status_code == 401


def test_bearer_token_without_access(web):
    assert post(web, Authorization="Bearer lan-token").status_code == 200
    assert post(web, Authorization="Bearer wrong").status_code == 401
    assert post(web).status_code == 401
    assert web.get("/health").status_code == 200
