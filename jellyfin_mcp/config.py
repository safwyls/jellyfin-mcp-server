"""Settings, read from environment variables (and an optional .env file)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv

Mode = Literal["read-only", "standard", "admin"]
Level = Literal["read", "write", "admin"]

# Which tool levels each mode turns on.
MODE_LEVELS: dict[str, frozenset[str]] = {
    "read-only": frozenset({"read"}),
    "standard": frozenset({"read", "write"}),
    "admin": frozenset({"read", "write", "admin"}),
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

    @property
    def enabled_levels(self) -> frozenset[str]:
        return MODE_LEVELS[self.mode]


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
    missing = [
        name
        for name, value in (
            ("JELLYFIN_URL", url),
            ("JELLYFIN_API_KEY", api_key),
            ("JELLYFIN_USERNAME", username),
        )
        if not value
    ]
    if missing:
        raise ConfigError(f"Missing required environment variable(s): {', '.join(missing)}")
    if not url.startswith(("http://", "https://")):
        raise ConfigError(f"JELLYFIN_URL must start with http:// or https:// (got '{url}')")

    mode = env.get("JELLYFIN_MCP_MODE", "standard").strip().lower()
    if mode not in MODE_LEVELS:
        raise ConfigError(
            f"JELLYFIN_MCP_MODE must be one of {', '.join(MODE_LEVELS)} (got '{mode}')"
        )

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
        auth_token=env.get("MCP_AUTH_TOKEN", ""),
    )
