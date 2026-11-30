"""Scheduled tasks."""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, Field

from ..client import JellyfinClient, tool_error
from ..registry import ToolRegistrar

# .NET ticks: 100 ns.
TICKS_PER_MINUTE = 600_000_000
TICKS_PER_HOUR = 60 * TICKS_PER_MINUTE
_TIME = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")
Weekday = Literal["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"]
_TYPES = {
    "interval": "IntervalTrigger",
    "daily": "DailyTrigger",
    "weekly": "WeeklyTrigger",
    "startup": "StartupTrigger",
}


class TaskTrigger(BaseModel):
    """One trigger, in the shape the Jellyfin dashboard offers."""

    type: Literal["interval", "daily", "weekly", "startup"] = Field(
        description="interval: every N hours; daily/weekly: at a time of day; startup: when Jellyfin starts."
    )
    every_hours: float | None = Field(
        default=None, description="For interval: hours between runs, e.g. 6 or 0.5 (minimum 0.25)."
    )
    time: str | None = Field(
        default=None, description='For daily and weekly: time of day, "HH:MM" 24-hour, server local time.'
    )
    day: Weekday | None = Field(default=None, description="For weekly: day of the week.")
    max_runtime_hours: float | None = Field(
        default=None, description="Optional: stop the task if it runs longer than this."
    )


def _hm(ticks: int) -> str:
    minutes = ticks // TICKS_PER_MINUTE
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def _duration(ticks: int) -> str:
    minutes = round(ticks / TICKS_PER_MINUTE)
    hours, rest = divmod(minutes, 60)
    if hours and rest:
        return f"{hours}h{rest:02d}m"
    return f"{hours}h" if hours else f"{rest}m"


def describe_trigger(t: dict) -> str:
    """A Jellyfin TaskTriggerInfo as a short phrase: 'every 6h', 'daily at 03:00'..."""
    kind = t.get("Type")
    if kind == "IntervalTrigger":
        text = f"every {_duration(t.get('IntervalTicks') or 0)}"
    elif kind == "DailyTrigger":
        text = f"daily at {_hm(t.get('TimeOfDayTicks') or 0)}"
    elif kind == "WeeklyTrigger":
        text = f"weekly on {t.get('DayOfWeek')} at {_hm(t.get('TimeOfDayTicks') or 0)}"
    elif kind == "StartupTrigger":
        text = "at startup"
    else:
        text = str(kind)
    if t.get("MaxRuntimeTicks"):
        text += f" (max runtime {_duration(t['MaxRuntimeTicks'])})"
    return text


def to_jellyfin(trigger: TaskTrigger) -> dict[str, Any]:
    """Validate one trigger and build Jellyfin's TaskTriggerInfo for it."""
    kind = trigger.type
    info: dict[str, Any] = {"Type": _TYPES[kind]}
    extras = {
        "every_hours": trigger.every_hours is not None and kind != "interval",
        "time": trigger.time is not None and kind not in ("daily", "weekly"),
        "day": trigger.day is not None and kind != "weekly",
    }
    if unused := [name for name, bad in extras.items() if bad]:
        raise tool_error(f"A {kind} trigger doesn't take {', '.join(unused)}.")
    if kind == "interval":
        if trigger.every_hours is None or trigger.every_hours < 0.25:
            raise tool_error("An interval trigger needs every_hours of at least 0.25 (15 minutes).")
        info["IntervalTicks"] = round(trigger.every_hours * TICKS_PER_HOUR)
    if kind in ("daily", "weekly"):
        match = _TIME.match(trigger.time or "")
        if not match:
            raise tool_error(f'A {kind} trigger needs time as "HH:MM" (24-hour), got {trigger.time!r}.')
        hours, minutes = int(match[1]), int(match[2])
        info["TimeOfDayTicks"] = (hours * 60 + minutes) * TICKS_PER_MINUTE
    if kind == "weekly":
        if trigger.day is None:
            raise tool_error("A weekly trigger needs day, e.g. Sunday.")
        info["DayOfWeek"] = trigger.day
    if trigger.max_runtime_hours is not None:
        if trigger.max_runtime_hours <= 0:
            raise tool_error("max_runtime_hours must be more than 0.")
        info["MaxRuntimeTicks"] = round(trigger.max_runtime_hours * TICKS_PER_HOUR)
    return info


def register(tool: ToolRegistrar, jf: JellyfinClient) -> None:
    @tool("read")
    async def list_scheduled_tasks() -> list[dict]:
        """List all scheduled tasks on the Jellyfin server with their IDs, names, states and schedules."""
        tasks = await jf.get("/ScheduledTasks")
        result = []
        for t in tasks:
            last = t.get("LastExecutionResult") or {}
            entry: dict[str, Any] = {
                "id": t["Id"],
                "name": t["Name"],
                "state": t["State"],
                "triggers": [describe_trigger(tr) for tr in t.get("Triggers") or []],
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

    # Replaces the task's whole schedule, so the old triggers are lost.
    @tool("admin", destructive=True, idempotent=True)
    async def set_task_triggers(task_id: str, triggers: list[TaskTrigger]) -> dict:
        """Replace a scheduled task's triggers (when it runs on its own), like the dashboard's task page.

        The list replaces every existing trigger: include any you want to keep. An empty
        list leaves the task to run only when started by hand. Times are the server's local time.

        Args:
            task_id: The task ID from list_scheduled_tasks().
            triggers: The new triggers, e.g. [{"type": "interval", "every_hours": 6}] or
                [{"type": "daily", "time": "03:00"}, {"type": "startup"}].
        """
        infos = [to_jellyfin(t) for t in triggers]
        task = await jf.get(f"/ScheduledTasks/{task_id}")
        before = [describe_trigger(t) for t in task.get("Triggers") or []]
        await jf.post(f"/ScheduledTasks/{task['Id']}/Triggers", json=infos)
        after = await jf.get(f"/ScheduledTasks/{task['Id']}")
        return {
            "id": task["Id"],
            "name": task["Name"],
            "before": before,
            "after": [describe_trigger(t) for t in after.get("Triggers") or []],
        }
