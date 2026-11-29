"""Active sessions and remote control: list, play on a device, playback/volume control, messages."""

from __future__ import annotations

from typing import Any, Literal

from ..client import CLIENT_NAME, JellyfinClient, same_id, tool_error
from ..registry import ToolRegistrar
from ..summarize import TICKS_PER_SECOND, split_csv, summarize_item

# Sessions idle longer than this are hidden by default (the web dashboard uses 960 s).
_DEFAULT_ACTIVE_MINUTES = 16

# General commands our tools send, shown in list_sessions so the LLM knows what works.
_RELEVANT_COMMANDS = ("VolumeUp", "VolumeDown", "Mute", "Unmute", "SetVolume", "DisplayMessage")

# control_session actions -> ("playstate" | "general", Jellyfin command name)
_ACTIONS: dict[str, tuple[str, str]] = {
    "pause": ("playstate", "Pause"),
    "resume": ("playstate", "Unpause"),
    "toggle_pause": ("playstate", "PlayPause"),
    "stop": ("playstate", "Stop"),
    "next": ("playstate", "NextTrack"),
    "previous": ("playstate", "PreviousTrack"),
    "seek": ("playstate", "Seek"),
    "volume_up": ("general", "VolumeUp"),
    "volume_down": ("general", "VolumeDown"),
    "mute": ("general", "Mute"),
    "unmute": ("general", "Unmute"),
    "set_volume": ("general", "SetVolume"),
}

_PLAY_MODES = {
    "now": "PlayNow",
    "next": "PlayNext",
    "last": "PlayLast",
    "shuffle": "PlayShuffle",
    "instant_mix": "PlayInstantMix",
}
_PLAY_VERBS = {
    "now": "Playing",
    "next": "Queued next:",
    "last": "Queued at the end:",
    "shuffle": "Shuffling",
    "instant_mix": "Playing an instant mix of",
}


def supported_commands(session: dict) -> list[str]:
    """General commands a client supports (10.9+ nests them under Capabilities)."""
    caps = session.get("Capabilities") or {}
    return list(caps.get("SupportedCommands") or session.get("SupportedCommands") or [])


def _ticks_to_seconds(ticks: int | None) -> int | None:
    return round(ticks / TICKS_PER_SECOND) if ticks else None


def summarize_session(s: dict) -> dict:
    out: dict[str, Any] = {
        "id": s.get("Id", ""),
        "user": s.get("UserName", ""),
        "client": s.get("Client", ""),
        "device": s.get("DeviceName", ""),
        "remote_control": bool(s.get("SupportsRemoteControl")),
        "last_activity": s.get("LastActivityDate", ""),
    }
    if media_types := s.get("PlayableMediaTypes"):
        out["playable_media_types"] = media_types
    if commands := [c for c in supported_commands(s) if c in _RELEVANT_COMMANDS]:
        out["commands"] = commands
    state = s.get("PlayState") or {}
    if item := s.get("NowPlayingItem"):
        playing = summarize_item(item)
        playing.pop("overview", None)
        if (pos := _ticks_to_seconds(state.get("PositionTicks"))) is not None:
            playing["position_seconds"] = pos
            if duration := playing.get("duration_seconds"):
                playing["progress_percent"] = round(100 * pos / duration, 1)
        playing["paused"] = bool(state.get("IsPaused"))
        out["now_playing"] = playing
        if (volume := state.get("VolumeLevel")) is not None:
            out["volume"] = volume
        if state.get("IsMuted"):
            out["muted"] = True
    if queue := s.get("NowPlayingQueue"):
        out["queue_length"] = len(queue)
    return out


async def get_sessions(jf: JellyfinClient, active_within_minutes: int = _DEFAULT_ACTIVE_MINUTES) -> list[dict]:
    """Active sessions, without this server's own connections.

    In user mode, only the caller's own sessions: Jellyfin shows other people's sessions to
    admins and to users allowed to control shared devices, so filter here as well.
    """
    sessions = await jf.get("/Sessions", params={"activeWithinSeconds": active_within_minutes * 60}) or []
    sessions = [s for s in sessions if s.get("Client") != CLIENT_NAME]
    if jf.user_mode:
        user_id = await jf.user_id()
        sessions = [s for s in sessions if same_id(s.get("UserId"), user_id)]
    return sessions


async def resolve_session(jf: JellyfinClient, session: str, need_remote_control: bool = True) -> dict:
    """Find a session by ID, exact device name, or a unique part of the device/client name."""
    wanted = session.strip()
    if not wanted:
        raise tool_error("session is empty; pass a session ID or device name from list_sessions.")
    sessions = await get_sessions(jf)

    match = next((s for s in sessions if s.get("Id") == wanted), None)
    if match is None:
        lowered = wanted.lower()
        exact = [s for s in sessions if (s.get("DeviceName") or "").lower() == lowered]
        partial = [
            s
            for s in sessions
            if lowered in (s.get("DeviceName") or "").lower() or lowered in (s.get("Client") or "").lower()
        ]
        candidates = exact or partial
        if len(candidates) > 1:
            options = "; ".join(f"{s.get('DeviceName')} ({s.get('Client')}, id {s.get('Id')})" for s in candidates)
            raise tool_error(f"'{wanted}' matches several sessions: {options}. Pass the session ID.")
        match = candidates[0] if candidates else None
    if match is None:
        active = "; ".join(f"{s.get('DeviceName')} ({s.get('Client')})" for s in sessions) or "none"
        raise tool_error(f"No active session matches '{wanted}'. Active sessions: {active}.")
    if need_remote_control and not match.get("SupportsRemoteControl"):
        raise tool_error(
            f"{match.get('DeviceName')} ({match.get('Client')}) doesn't accept remote control. "
            "Use a TV, phone or web client that has remote control enabled."
        )
    return match


def register(tool: ToolRegistrar, jf: JellyfinClient) -> None:
    @tool("read", user_safe=True)
    async def list_sessions(
        active_within_minutes: int = _DEFAULT_ACTIVE_MINUTES,
        controllable_only: bool = False,
    ) -> list[dict]:
        """List connected clients/devices: who is watching what, position, paused, volume, and
        whether the device accepts remote control. Session IDs and device names from here are
        what play_on_device, control_session and send_message take.

        Args:
            active_within_minutes: Only sessions active within this many minutes (default 16).
            controllable_only: Only sessions that accept remote control.
        """
        sessions = await get_sessions(jf, active_within_minutes)
        if controllable_only:
            sessions = [s for s in sessions if s.get("SupportsRemoteControl")]
        return [summarize_session(s) for s in sessions]

    @tool("write", user_safe=True)
    async def play_on_device(
        session: str,
        item_ids: str,
        mode: Literal["now", "next", "last", "shuffle", "instant_mix"] = "now",
        start_position_seconds: float | None = None,
    ) -> str:
        """Start playing items on a device, or add them to its queue.

        Args:
            session: Session ID or device name from list_sessions (e.g. "Living Room TV").
            item_ids: Comma-separated item IDs (movie, episode, songs, album, playlist...).
            mode: "now" (default) replaces what's playing; "next"/"last" add to the queue;
                  "shuffle" plays the items shuffled; "instant_mix" plays a mix based on them.
            start_position_seconds: Optional start offset for the first item (e.g. to resume).
        """
        ids = split_csv(item_ids)
        if not ids:
            raise tool_error("item_ids is empty; pass one or more comma-separated item IDs.")
        target = await resolve_session(jf, session)
        params: dict[str, Any] = {"playCommand": _PLAY_MODES[mode], "itemIds": ",".join(ids)}
        if start_position_seconds:
            if start_position_seconds < 0:
                raise tool_error("start_position_seconds can't be negative.")
            params["startPositionTicks"] = int(start_position_seconds * TICKS_PER_SECOND)
        await jf.post(f"/Sessions/{target['Id']}/Playing", params=params)
        return f"{_PLAY_VERBS[mode]} {len(ids)} item(s) on {target.get('DeviceName')}."

    @tool("write", user_safe=True)
    async def control_session(
        session: str,
        action: Literal[
            "pause", "resume", "toggle_pause", "stop", "next", "previous", "seek",
            "volume_up", "volume_down", "mute", "unmute", "set_volume",
        ],
        position_seconds: float | None = None,
        volume: int | None = None,
    ) -> str:
        """Control playback or volume on a device.

        Args:
            session: Session ID or device name from list_sessions.
            action: pause, resume, toggle_pause, stop, next, previous, seek (needs
                    position_seconds), volume_up, volume_down, mute, unmute, set_volume (needs volume).
            position_seconds: Target position for "seek", from the start of the item.
            volume: 0-100, for "set_volume".
        """
        kind, command = _ACTIONS[action]
        target = await resolve_session(jf, session)
        device = target.get("DeviceName")

        if kind == "general" and command not in supported_commands(target):
            # Only general commands control_session sends; DisplayMessage belongs to send_message.
            volume_commands = {cmd for k, cmd in _ACTIONS.values() if k == "general"}
            available = [c for c in supported_commands(target) if c in volume_commands]
            raise tool_error(
                f"{device} doesn't support '{action}'. "
                f"Supported: {', '.join(available) if available else 'no volume commands'}."
            )
        if kind == "playstate" and action != "stop" and not target.get("NowPlayingItem"):
            raise tool_error(f"Nothing is playing on {device}.")

        if action == "seek":
            if position_seconds is None or position_seconds < 0:
                raise tool_error("seek needs position_seconds (0 or more).")
            await jf.post(
                f"/Sessions/{target['Id']}/Playing/Seek",
                params={"seekPositionTicks": int(position_seconds * TICKS_PER_SECOND)},
            )
            return f"Seeked {device} to {position_seconds:g} s."
        if action == "set_volume":
            if volume is None or not 0 <= volume <= 100:
                raise tool_error("set_volume needs volume between 0 and 100.")
            await jf.post(
                f"/Sessions/{target['Id']}/Command",
                json={"Name": "SetVolume", "Arguments": {"Volume": str(volume)}},
            )
            return f"Set volume on {device} to {volume}."
        if kind == "playstate":
            await jf.post(f"/Sessions/{target['Id']}/Playing/{command}")
        else:
            await jf.post(f"/Sessions/{target['Id']}/Command/{command}")
        return f"Sent '{action}' to {device}."

    @tool("write", user_safe=True)
    async def send_message(
        session: str,
        text: str,
        header: str = "Jellyfin",
        timeout_seconds: int | None = 10,
    ) -> str:
        """Show a message on a device's screen.

        Args:
            session: Session ID or device name from list_sessions.
            text: Message body.
            header: Message title (default "Jellyfin").
            timeout_seconds: Seconds before it disappears (default 10). None keeps it up until dismissed.
        """
        if not text.strip():
            raise tool_error("text is empty.")
        target = await resolve_session(jf, session)
        if "DisplayMessage" not in supported_commands(target):
            raise tool_error(f"{target.get('DeviceName')} doesn't support on-screen messages.")
        body: dict[str, Any] = {"Header": header, "Text": text}
        if timeout_seconds:
            body["TimeoutMs"] = int(timeout_seconds * 1000)
        await jf.post(f"/Sessions/{target['Id']}/Message", json=body)
        return f"Message shown on {target.get('DeviceName')}."
