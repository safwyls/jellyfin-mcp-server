"""Server status."""

from __future__ import annotations

from typing import Any

from ..client import JellyfinClient
from ..registry import ToolRegistrar
from ..summarize import split_csv, summarize_item


def register(tool: ToolRegistrar, jf: JellyfinClient) -> None:
    @tool("read")
    async def server_status(include: str = "info") -> dict:
        """Get Jellyfin server status information.

        Args:
            include: Comma-separated sections to include — any combination of "info", "sessions", "tasks", "activity".
                     Defaults to "info" if not specified.
        """
        sections = split_csv(include) or ["info"]
        result: dict[str, Any] = {}

        if "info" in sections:
            info = await jf.get("/System/Info")
            result["info"] = {
                "server_name": info.get("ServerName"),
                "version": info.get("Version"),
                "os": info.get("OperatingSystem"),
                "has_pending_restart": info.get("HasPendingRestart", False),
                "local_address": info.get("LocalAddress"),
            }

        if "sessions" in sections:
            sessions = await jf.get("/Sessions")
            result["sessions"] = [
                {
                    "id": s.get("Id", ""),
                    "user": s.get("UserName", ""),
                    "client": s.get("Client", ""),
                    "device": s.get("DeviceName", ""),
                    "last_activity": s.get("LastActivityDate", ""),
                    "now_playing": (
                        summarize_item(s["NowPlayingItem"]) if s.get("NowPlayingItem") else None
                    ),
                }
                for s in sessions
            ]

        if "tasks" in sections:
            tasks = await jf.get("/ScheduledTasks")
            result["tasks"] = [
                {
                    "id": t["Id"],
                    "name": t["Name"],
                    "state": t["State"],
                    "last_execution": (t.get("LastExecutionResult") or {}).get("EndTimeUtc"),
                }
                for t in tasks
            ]

        if "activity" in sections:
            log = await jf.get("/System/ActivityLog/Entries", params={"Limit": 20})
            result["activity"] = [
                {
                    "date": e.get("Date", ""),
                    "type": e.get("Type", ""),
                    "overview": e.get("Overview", e.get("ShortOverview", "")),
                    "user": e.get("UserName", ""),
                }
                for e in log.get("Items", [])
            ]

        return result
