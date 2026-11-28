"""Admin tools, registered only when JELLYFIN_MCP_MODE=admin: logs, plugins, users/devices, restart."""

from __future__ import annotations

import re
from collections import deque
from typing import Any, Literal

from fastmcp.exceptions import ToolError

from ..client import JellyfinClient, parse_version, tool_error
from ..registry import ToolRegistrar
from ..summarize import split_csv

MAX_LOG_LINES = 1000
# "[2025-01-31 12:00:00.123 +00:00] [ERR] [12] Category: message"
_LOG_HEADER = re.compile(r"^\[[^\]]+\]\s+\[(?P<level>[A-Z]{3})\]")
_LEVELS = {"debug": "DBG", "info": "INF", "warning": "WRN", "error": "ERR", "fatal": "FTL"}
_LEVEL_ORDER = ["VRB", "DBG", "INF", "WRN", "ERR", "FTL"]


def _version4(version: str | tuple[int, ...] | None) -> tuple[int, ...]:
    """Pad to four parts so '10.10.3' and '10.10.3.0' compare equal."""
    parts = parse_version(version) if isinstance(version, str) or version is None else version
    return (tuple(parts) + (0, 0, 0, 0))[:4]


def _norm_guid(guid: str | None) -> str:
    return (guid or "").replace("-", "").lower()


def _log_entry_matches(lines: list[str], min_level: str | None, contains: str | None) -> bool:
    if min_level:
        header = _LOG_HEADER.match(lines[0])
        level = header.group("level") if header else None
        if level not in _LEVEL_ORDER or _LEVEL_ORDER.index(level) < _LEVEL_ORDER.index(min_level):
            return False
    if contains:
        needle = contains.lower()
        if not any(needle in line.lower() for line in lines):
            return False
    return True


def register(tool: ToolRegistrar, jf: JellyfinClient) -> None:
    @tool("admin", read_only=True)
    async def read_server_log(
        name: str | None = None,
        lines: int = 100,
        min_level: Literal["debug", "info", "warning", "error", "fatal"] | None = None,
        contains: str | None = None,
    ) -> dict:
        """Read the end of a Jellyfin server log, optionally filtered — for troubleshooting
        ("why did the last scan fail?", "any errors since the update?").

        Multi-line entries (stack traces) are kept together. Also lists recent log files.

        Args:
            name: Log file name from available_logs (defaults to the newest log).
            lines: Max lines to return from the end of the matching output (default 100, max 1000).
            min_level: Only entries at this level or above, e.g. "warning" or "error".
            contains: Only entries containing this text (case-insensitive), e.g. a library or file name.
        """
        if not 1 <= lines <= MAX_LOG_LINES:
            raise tool_error(f"lines must be between 1 and {MAX_LOG_LINES}.")
        logs = sorted(
            await jf.get("/System/Logs") or [],
            key=lambda f: f.get("DateModified") or "",
            reverse=True,
        )
        if not logs:
            raise tool_error("Jellyfin reports no log files.")
        chosen = logs[0] if name is None else next((f for f in logs if f.get("Name") == name), None)
        if chosen is None:
            raise tool_error(
                f"No log named '{name}'. Recent logs: {', '.join(f.get('Name', '') for f in logs[:10])}."
            )

        level_code = _LEVELS[min_level] if min_level else None
        tail: deque[str] = deque(maxlen=lines)
        matched_lines = 0
        entry: list[str] = []

        def flush() -> None:
            nonlocal matched_lines
            if entry and _log_entry_matches(entry, level_code, contains):
                tail.extend(entry)
                matched_lines += len(entry)

        async for line in jf.stream_lines("/System/Logs/Log", params={"name": chosen["Name"]}):
            if _LOG_HEADER.match(line):
                flush()
                entry = [line]
            elif entry:
                entry.append(line)
            else:
                # Text before the first header (rare) is its own entry.
                entry = [line]
        flush()

        return {
            "log": chosen["Name"],
            "size_bytes": chosen.get("Size"),
            "modified": chosen.get("DateModified"),
            "lines_returned": len(tail),
            # True when more lines matched than were returned.
            "truncated": matched_lines > len(tail),
            "text": "\n".join(tail),
            "available_logs": [
                {"name": f.get("Name"), "size_bytes": f.get("Size"), "modified": f.get("DateModified")}
                for f in logs[:10]
            ],
        }

    @tool("admin", read_only=True)
    async def list_plugins(check_updates: bool = True) -> dict:
        """List installed plugins with version and status, and whether an update is available.

        Args:
            check_updates: Compare against the plugin repositories (default True). The server
                           must be able to reach them; if not, versions are still listed.
        """
        plugins = await jf.get("/Plugins") or []
        result: dict[str, Any] = {}
        latest: dict[str, str] = {}
        if check_updates:
            try:
                server = _version4(await jf.server_version())
                for package in await jf.request("GET", "/Packages", timeout=60.0) or []:
                    compatible = [
                        v.get("version", "")
                        for v in package.get("versions") or []
                        if _version4(v.get("targetAbi")) <= server
                    ]
                    if compatible:
                        latest[_norm_guid(package.get("guid"))] = max(compatible, key=_version4)
                result["update_check"] = "ok"
            except ToolError as e:
                result["update_check"] = f"failed: {e}"

        entries = []
        for p in plugins:
            entry: dict[str, Any] = {
                "name": p.get("Name", ""),
                "version": p.get("Version", ""),
                "status": p.get("Status", ""),
                "id": p.get("Id", ""),
            }
            if description := p.get("Description"):
                entry["description"] = description[:150] + "..." if len(description) > 150 else description
            if p.get("CanUninstall") is False:
                entry["bundled"] = True
            if (newest := latest.get(_norm_guid(p.get("Id")))) and _version4(newest) > _version4(entry["version"]):
                entry["update_available"] = newest
            entries.append(entry)
        result["plugins"] = entries
        result["updates_available"] = sum(1 for e in entries if "update_available" in e)
        return result

    @tool("admin", read_only=True)
    async def list_users_and_devices(include: str = "users,devices") -> dict:
        """List Jellyfin user accounts and/or registered devices (read-only).

        Args:
            include: Comma-separated: "users", "devices", or both (default).
        """
        sections = split_csv(include) or ["users", "devices"]
        if unknown := [s for s in sections if s not in ("users", "devices")]:
            raise tool_error(f"Unknown section(s): {', '.join(unknown)}. Use users and/or devices.")
        result: dict[str, Any] = {}
        if "users" in sections:
            users = await jf.get("/Users") or []
            result["users"] = [
                {
                    "name": u.get("Name", ""),
                    "id": u.get("Id", ""),
                    "admin": bool((u.get("Policy") or {}).get("IsAdministrator")),
                    "disabled": bool((u.get("Policy") or {}).get("IsDisabled")),
                    "remote_access": bool((u.get("Policy") or {}).get("EnableRemoteAccess")),
                    "has_password": bool(u.get("HasPassword")),
                    "last_login": u.get("LastLoginDate"),
                    "last_activity": u.get("LastActivityDate"),
                }
                for u in users
            ]
        if "devices" in sections:
            data = await jf.get("/Devices") or {}
            result["devices"] = [
                {
                    "name": d.get("Name", ""),
                    "id": d.get("Id", ""),
                    "app": d.get("AppName", ""),
                    "app_version": d.get("AppVersion", ""),
                    "last_user": d.get("LastUserName", ""),
                    "last_active": d.get("DateLastActivated"),
                }
                for d in data.get("Items", [])
            ]
        return result

    @tool("admin", destructive=True)
    async def restart_server(force: bool = False) -> str:
        """Restart the Jellyfin server. Everyone's playback stops while it restarts.

        Refuses while someone is playing something, unless force is True.

        Args:
            force: Restart even if sessions are playing.
        """
        if not force:
            sessions = await jf.get("/Sessions", params={"activeWithinSeconds": 960}) or []
            playing = [
                f"{s.get('UserName') or 'someone'} on {s.get('DeviceName')} ({s['NowPlayingItem'].get('Name', '')})"
                for s in sessions
                if s.get("NowPlayingItem")
            ]
            if playing:
                raise tool_error(
                    f"Not restarting: {len(playing)} session(s) are playing: {'; '.join(playing)}. "
                    "Ask them first, or pass force=True."
                )
        await jf.post("/System/Restart")
        return "Jellyfin is restarting; it is usually back within a minute. Tools fail until it is up."
