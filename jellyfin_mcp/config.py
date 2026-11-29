"""Settings, read from environment variables (and an optional .env file)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse

from dotenv import load_dotenv

Mode = Literal["read-only", "standard", "admin", "user"]
Level = Literal["read", "write", "admin"]

# Which tool levels each mode turns on. "user" mode also keeps only tools marked
# user_safe, and runs each call as the Jellyfin user who owns the connection link.
MODE_LEVELS: dict[str, frozenset[str]] = {
    "read-only": frozenset({"read"}),
    "standard": frozenset({"read", "write"}),
    "admin": frozenset({"read", "write", "admin"}),
    "user": frozenset({"read", "write"}),
}

_TRUTHY_OFF = ("0", "false", "no", "off")


class ConfigError(RuntimeError):
    """Raised when required settings are missing or invalid."""


@dataclass(frozen=True)
class Settings:
    jellyfin_url: str
    jellyfin_api_key: str
    jellyfin_username: str
    jellyfin_verify_ssl: bool = True
    mode: Mode = "standard"
    transport: str = "stdio"
    host: str = "0.0.0.0"
    port: int = 8000
    path: str = "/mcp"
    auth_token: str = ""
    # (jellyfin_prefix, local_prefix) pairs for the file tools; empty = same paths.
    path_map: tuple[tuple[str, str], ...] = ()
    # Optional Radarr / Sonarr connections; their tools exist only when configured.
    radarr: ArrService | None = None
    sonarr: ArrService | None = None
    seerr: ArrService | None = None
    # User mode: the public base URL people reach this server at (links are built from it),
    # and where personal links are stored.
    public_url: str = ""
    data_dir: str = "data"
    # Request header that carries the visitor's address, set by a proxy that overwrites it
    # (Cloudflare: CF-Connecting-IP). Empty = the connection's address (see FORWARDED_ALLOW_IPS).
    client_ip_header: str = ""
    # Serve HTTPS directly with this certificate and key (PEM files); empty = plain HTTP.
    tls_cert: str = ""
    tls_key: str = ""

    @property
    def enabled_levels(self) -> frozenset[str]:
        return MODE_LEVELS[self.mode]

    @property
    def user_mode(self) -> bool:
        return self.mode == "user"


@dataclass(frozen=True)
class ArrService:
    name: str  # "Radarr" / "Sonarr" / "Seerr"
    url: str
    api_key: str
    verify_ssl: bool = True
    status_path: str = "/api/v3/system/status"  # Seerr: /api/v1/status


def parse_arr_service(env: dict[str, str], name: str) -> ArrService | None:
    """Read <NAME>_URL / <NAME>_API_KEY; both or neither must be set."""
    prefix = name.upper()
    url = env.get(f"{prefix}_URL", "").strip().rstrip("/")
    key = env.get(f"{prefix}_API_KEY", "").strip()
    if not url and not key:
        return None
    if not url or not key:
        missing = f"{prefix}_URL" if not url else f"{prefix}_API_KEY"
        raise ConfigError(f"{name} is half configured: set {missing} too, or unset both.")
    if not url.startswith(("http://", "https://")):
        raise ConfigError(f"{prefix}_URL must start with http:// or https:// (got '{url}')")
    verify = env.get("ARR_VERIFY_SSL", "true").strip().lower() not in _TRUTHY_OFF
    status_path = "/api/v1/status" if name == "Seerr" else "/api/v3/system/status"
    return ArrService(name=name, url=url, api_key=key, verify_ssl=verify, status_path=status_path)


def load_dotenv_files() -> None:
    """Load .env from the repo root (when running from source) and the working directory.

    Real environment variables always win over values in a .env file.
    """
    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
    load_dotenv(Path.cwd() / ".env")


def parse_path_map(value: str) -> tuple[tuple[str, str], ...]:
    """'/media/movies=/mnt/movies;/media/tv=/mnt/tv' -> (('/media/movies', '/mnt/movies'), ...).

    Maps the paths Jellyfin reports to where the same folders are mounted in this
    container. Entries are separated by ';' (paths may contain commas).
    """
    pairs = []
    for entry in (part.strip() for part in value.split(";")):
        if not entry:
            continue
        if "=" not in entry:
            raise ConfigError(
                f"JELLYFIN_MCP_PATH_MAP entry '{entry}' needs the form jellyfin_path=local_path"
            )
        jellyfin_prefix, local_prefix = (p.strip() for p in entry.split("=", 1))
        if not jellyfin_prefix or not local_prefix:
            raise ConfigError(f"JELLYFIN_MCP_PATH_MAP entry '{entry}' has an empty side")
        pairs.append((jellyfin_prefix.replace("\\", "/").rstrip("/") or "/", local_prefix))
    return tuple(pairs)


def load_settings(env: dict[str, str] | None = None) -> Settings:
    """Build Settings from ``env`` (defaults to ``os.environ``)."""
    env = dict(os.environ if env is None else env)

    url = env.get("JELLYFIN_URL", "").strip().rstrip("/")
    api_key = env.get("JELLYFIN_API_KEY", "").strip()
    username = env.get("JELLYFIN_USERNAME", "").strip()

    mode = env.get("JELLYFIN_MCP_MODE", "standard").strip().lower()
    if mode not in MODE_LEVELS:
        raise ConfigError(
            f"JELLYFIN_MCP_MODE must be one of {', '.join(MODE_LEVELS)} (got '{mode}')"
        )

    # User mode acts with each person's own Jellyfin sign-in, so it needs no API key.
    required = [("JELLYFIN_URL", url)]
    if mode != "user":
        required += [("JELLYFIN_API_KEY", api_key), ("JELLYFIN_USERNAME", username)]
    missing = [name for name, value in required if not value]
    if missing:
        raise ConfigError(f"Missing required environment variable(s): {', '.join(missing)}")
    if not url.startswith(("http://", "https://")):
        raise ConfigError(f"JELLYFIN_URL must start with http:// or https:// (got '{url}')")

    transport = env.get("MCP_TRANSPORT", "stdio").strip().lower()
    if transport not in ("stdio", "http", "streamable-http", "sse"):
        raise ConfigError(
            f"MCP_TRANSPORT must be stdio, http, or sse (got '{transport}')"
        )

    try:
        port = int(env.get("MCP_PORT", "8000"))
    except ValueError as e:
        raise ConfigError(f"MCP_PORT must be a number (got '{env.get('MCP_PORT')}')") from e

    path_map = parse_path_map(env.get("JELLYFIN_MCP_PATH_MAP", ""))

    tls_cert = env.get("MCP_TLS_CERT", "").strip()
    tls_key = env.get("MCP_TLS_KEY", "").strip()
    if bool(tls_cert) != bool(tls_key):
        raise ConfigError("Set both MCP_TLS_CERT and MCP_TLS_KEY to serve HTTPS, or neither.")
    if tls_cert and transport == "stdio":
        raise ConfigError("MCP_TLS_CERT/MCP_TLS_KEY need MCP_TRANSPORT=http.")

    public_url = env.get("MCP_PUBLIC_URL", "").strip().rstrip("/")
    auth_token = env.get("MCP_AUTH_TOKEN", "")
    if mode == "user":
        _check_user_mode(transport, public_url, auth_token)

    return Settings(
        path_map=path_map,
        radarr=parse_arr_service(env, "Radarr"),
        sonarr=parse_arr_service(env, "Sonarr"),
        seerr=parse_arr_service(env, "Seerr"),
        jellyfin_url=url,
        jellyfin_api_key=api_key,
        jellyfin_username=username,
        jellyfin_verify_ssl=env.get("JELLYFIN_VERIFY_SSL", "true").strip().lower()
        not in _TRUTHY_OFF,
        mode=mode,  # type: ignore[arg-type]
        transport=transport,
        host=env.get("MCP_HOST", "0.0.0.0"),
        port=port,
        path=env.get("MCP_PATH", "/mcp"),
        auth_token=auth_token,
        public_url=public_url,
        data_dir=env.get("JELLYFIN_MCP_DATA_DIR", "data").strip() or "data",
        client_ip_header=env.get("MCP_CLIENT_IP_HEADER", "").strip(),
        tls_cert=tls_cert,
        tls_key=tls_key,
    )


def _check_user_mode(transport: str, public_url: str, auth_token: str) -> None:
    """User mode serves many people over the network: HTTP only, a public URL, no shared token."""
    if transport == "stdio":
        raise ConfigError("JELLYFIN_MCP_MODE=user needs MCP_TRANSPORT=http.")
    if auth_token:
        raise ConfigError(
            "MCP_AUTH_TOKEN doesn't apply in user mode: each person connects with their own "
            "link from /connect. Unset it."
        )
    if not public_url:
        raise ConfigError(
            "JELLYFIN_MCP_MODE=user needs MCP_PUBLIC_URL, the https:// address people reach "
            "this server at (e.g. https://mcp.example.com)."
        )
    parsed = urlparse(public_url)
    local = parsed.hostname in ("localhost", "127.0.0.1", "::1")
    if parsed.scheme != "https" and not (parsed.scheme == "http" and local):
        raise ConfigError(
            f"MCP_PUBLIC_URL must start with https:// (got '{public_url}'). Personal links "
            "work like passwords, so they're only handed out over HTTPS."
        )
