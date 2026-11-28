"""Scheduled tasks."""

from __future__ import annotations

from typing import Any

from ..client import JellyfinClient
from ..registry import ToolRegistrar


def register(tool: ToolRegistrar, jf: JellyfinClient) -> None:
    @tool("read")
    async def list_scheduled_tasks() -> list[dict]:
        """List all scheduled tasks on the Jellyfin server with their IDs, names, and states."""
        tasks = await jf.get("/ScheduledTasks")
        result = []
        for t in tasks:
            last = t.get("LastExecutionResult") or {}
            entry: dict[str, Any] = {
                "id": t["Id"],
                "name": t["Name"],
                "state": t["State"],
                "last_execution": last.get("EndTimeUtc"),
                "last_result": last.get("Status"),
            }
            if (pct := t.get("CurrentProgressPercentage")) is not None:
                entry["progress_percent"] = round(pct, 1)
            result.append(entry)
        return result

    # Some tasks clean up caches, logs or transcodes, so treat them as destructive.
    @tool("write", destructive=True)
    async def run_scheduled_task(task_id: str) -> str:
        """Trigger a scheduled task to run immediately.

        Args:
            task_id: The task ID from list_scheduled_tasks().
        """
        await jf.post(f"/ScheduledTasks/Running/{task_id}")
        return f"Scheduled task {task_id} triggered."
