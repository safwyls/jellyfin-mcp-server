"""GitHub sign-in (OAuth) for Claude's web, desktop and mobile connectors."""

from __future__ import annotations

import fastmcp
import pytest
from fastmcp.server.auth import AccessToken
from fastmcp.server.auth.providers.github import GitHubProvider
from starlette.testclient import TestClient

from jellyfin_mcp.config import DEFAULT_OAUTH_REDIRECT_URIS, ConfigError
from jellyfin_mcp.github_auth import AllowedGitHubProvider, is_allowed
from jellyfin_mcp.server import create_server

from .conftest import make_settings

PUBLIC = "https://jf-admin.example.com"
GITHUB = {
    "JELLYFIN_MCP_MODE": "admin", "MCP_TRANSPORT": "http", "MCP_PUBLIC_URL": PUBLIC,
    "MCP_GITHUB_CLIENT_ID": "Ov23li-test", "MCP_GITHUB_CLIENT_SECRET": "gh-secret-for-tests",
    "MCP_GITHUB_ALLOWED_USERS": "@safwyls, 1234567",
}
INITIALIZE = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
    "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}}
MCP_HEADERS = {"Accept": "application/json, text/event-stream"}


@pytest.fixture(autouse=True)
def restore_fastmcp_home(monkeypatch):
    """github_auth points FastMCP's home at the data folder; put it back after each test."""
    monkeypatch.setattr(fastmcp.settings, "home", fastmcp.settings.home)


def github_settings(tmp_path, **extra):
    return make_settings(**{**GITHUB, "JELLYFIN_MCP_DATA_DIR": str(tmp_path), **extra})


# -- configuration -------------------------------------------------------------


def test_github_settings(tmp_path):
    github = github_settings(tmp_path).github
    assert github.client_id == "Ov23li-test"
    assert github.allowed_users == ("safwyls", "1234567")
    assert github.redirect_uris == DEFAULT_OAUTH_REDIRECT_URIS
    assert "https://claude.ai/api/mcp/auth_callback" in github.redirect_uris
    custom = github_settings(tmp_path, MCP_OAUTH_REDIRECT_URIS="https://claude.ai/api/mcp/auth_callback").github
    assert custom.redirect_uris == ("https://claude.ai/api/mcp/auth_callback",)


def test_github_is_off_by_default():
    assert make_settings().github is None


@pytest.mark.parametrize(("overrides", "message"), [
    ({"MCP_GITHUB_CLIENT_SECRET": ""}, "set MCP_GITHUB_CLIENT_SECRET too"),
    ({"MCP_GITHUB_ALLOWED_USERS": " , "}, "needs MCP_GITHUB_ALLOWED_USERS"),
    ({"MCP_TRANSPORT": "stdio"}, "needs MCP_TRANSPORT=http"),
    ({"MCP_PUBLIC_URL": ""}, "needs MCP_PUBLIC_URL"),
    ({"MCP_PUBLIC_URL": "http://jf-admin.example.com"}, "must start with https://"),
    ({"JELLYFIN_MCP_MODE": "user", "JELLYFIN_API_KEY": ""}, "doesn't apply in user mode"),
])
def test_github_config_errors(tmp_path, overrides, message):
    with pytest.raises(ConfigError, match=message):
        github_settings(tmp_path, **overrides)


def test_plain_http_is_allowed_on_localhost(tmp_path):
    assert github_settings(tmp_path, MCP_PUBLIC_URL="http://localhost:8000").github


def test_unwritable_data_folder_is_explained(tmp_path):
    not_a_folder = tmp_path / "data"
    not_a_folder.write_text("")
    with pytest.raises(ConfigError, match="can't be written"):
        create_server(github_settings(not_a_folder))


# -- who gets in ---------------------------------------------------------------


@pytest.mark.parametrize(("user_id", "login", "expected"), [
    ("99", "safwyls", True),
    ("99", "SafWyls", True),  # logins are case-insensitive
    ("1234567", "renamed", True),  # numeric entries match the account ID
    ("99", "someone-else", False),
    ("99", "1234567", False),  # a numeric entry never matches a login
    (None, None, False),
])
def test_is_allowed(user_id, login, expected):
    assert is_allowed(("safwyls", "1234567"), user_id, login) is expected


@pytest.mark.parametrize(("login", "allowed"), [("safwyls", True), ("mallory", False)])
async def test_only_allowed_accounts_get_in(tmp_path, monkeypatch, login, allowed):
    signed_in = AccessToken(token="t", client_id="c", scopes=["read:user"], subject="42",
                            claims={"login": login})

    async def upstream(self, token):
        return signed_in

    monkeypatch.setattr(GitHubProvider, "load_access_token", upstream)
    server = create_server(github_settings(tmp_path))
    assert isinstance(server.auth, AllowedGitHubProvider)
    result = await server.auth.verify_token("fastmcp-jwt")
    assert (result is signed_in) is allowed
    assert (tmp_path / "oauth").is_dir()


# -- over HTTP -----------------------------------------------------------------


def test_oauth_discovery_and_401(tmp_path):
    app = create_server(github_settings(tmp_path)).http_app(path="/mcp")
    with TestClient(app) as web:
        meta = web.get("/.well-known/oauth-authorization-server").json()
        assert meta["issuer"].rstrip("/") == PUBLIC
        assert meta["authorization_endpoint"] == f"{PUBLIC}/authorize"
        resource = web.get("/.well-known/oauth-protected-resource/mcp").json()
        assert resource["resource"] == f"{PUBLIC}/mcp"
        r = web.post("/mcp", json=INITIALIZE, headers=MCP_HEADERS)
        assert r.status_code == 401
        assert "resource_metadata" in r.headers["WWW-Authenticate"]


def test_clients_may_only_return_to_claude(tmp_path):
    app = create_server(github_settings(tmp_path)).http_app(path="/mcp")
    registration = {"client_name": "x", "grant_types": ["authorization_code", "refresh_token"],
                    "response_types": ["code"], "token_endpoint_auth_method": "none"}
    with TestClient(app) as web:
        claude = web.post("/register", json={**registration,
                                             "redirect_uris": ["https://claude.ai/api/mcp/auth_callback"]})
        assert claude.status_code == 201
        local = web.post("/register", json={**registration, "redirect_uris": ["http://localhost:53682/callback"]})
        assert local.status_code == 201
        evil = web.post("/register", json={**registration, "redirect_uris": ["https://evil.example/callback"]})
        assert evil.status_code == 400


def test_bearer_token_still_works_alongside(tmp_path):
    app = create_server(github_settings(tmp_path, MCP_AUTH_TOKEN="lan-token")).http_app(path="/mcp")
    with TestClient(app) as web:
        ok = web.post("/mcp", json=INITIALIZE, headers={**MCP_HEADERS, "Authorization": "Bearer lan-token"})
        assert ok.status_code == 200
        bad = web.post("/mcp", json=INITIALIZE, headers={**MCP_HEADERS, "Authorization": "Bearer wrong"})
        assert bad.status_code == 401
        # The GitHub sign-in endpoints are still offered.
        assert web.get("/.well-known/oauth-authorization-server").status_code == 200
