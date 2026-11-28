"""Phase 4 tools: sessions, remote playback, playback/volume control, messages."""

import json

import pytest

from .conftest import call, call_error, params_of

TICKS = 10_000_000
SESSIONS = [
    {
        "Id": "s-tv",
        "UserName": "alice",
        "Client": "Jellyfin Android TV",
        "DeviceName": "Living Room TV",
        "SupportsRemoteControl": True,
        "PlayableMediaTypes": ["Audio", "Video"],
        "Capabilities": {"SupportedCommands": ["VolumeUp", "VolumeDown", "Mute", "Unmute", "SetVolume",
                                               "DisplayMessage", "GoHome"]},
        "NowPlayingItem": {"Id": "e1", "Name": "Pilot", "Type": "Episode", "SeriesName": "Show",
                           "RunTimeTicks": 1800 * TICKS, "Overview": "long text"},
        "PlayState": {"PositionTicks": 900 * TICKS, "IsPaused": True, "VolumeLevel": 40},
        "NowPlayingQueue": [{"Id": "e1"}, {"Id": "e2"}],
    },
    {
        # Older servers put SupportedCommands at the top level.
        "Id": "s-web",
        "UserName": "bob",
        "Client": "Jellyfin Web",
        "DeviceName": "Firefox",
        "SupportsRemoteControl": True,
        "SupportedCommands": ["DisplayMessage"],
    },
    {
        "Id": "s-ipad",
        "UserName": "alice",
        "Client": "Infuse",
        "DeviceName": "Living Room iPad",
        "SupportsRemoteControl": False,
    },
]


@pytest.fixture
def sessions(jf):
    return jf.get("/Sessions").respond(json=SESSIONS)


def body_of(route) -> dict:
    return json.loads(route.calls[-1].request.content)


# -- list_sessions -----------------------------------------------------------


async def test_list_sessions_summary(sessions, mcp_client):
    data = await call(mcp_client, "list_sessions")
    assert params_of(sessions) == {"activeWithinSeconds": "960"}
    tv = data[0]
    assert tv == {
        "id": "s-tv",
        "user": "alice",
        "client": "Jellyfin Android TV",
        "device": "Living Room TV",
        "remote_control": True,
        "last_activity": "",
        "playable_media_types": ["Audio", "Video"],
        "commands": ["VolumeUp", "VolumeDown", "Mute", "Unmute", "SetVolume", "DisplayMessage"],
        "now_playing": {"id": "e1", "name": "Pilot", "type": "Episode", "series": "Show",
                        "duration_seconds": 1800, "position_seconds": 900, "progress_percent": 50.0,
                        "paused": True},
        "volume": 40,
        "queue_length": 2,
    }
    assert data[1]["commands"] == ["DisplayMessage"]


async def test_list_sessions_controllable_only(sessions, mcp_client):
    data = await call(mcp_client, "list_sessions", controllable_only=True, active_within_minutes=60)
    assert [s["id"] for s in data] == ["s-tv", "s-web"]
    assert params_of(sessions) == {"activeWithinSeconds": "3600"}


# -- session lookup ----------------------------------------------------------


@pytest.mark.parametrize("name", ["s-tv", "living room tv", "LIVING ROOM TV"])
async def test_session_lookup_by_id_or_device(sessions, jf, mcp_client, name):
    route = jf.post("/Sessions/s-tv/Playing/Pause").respond(204)
    assert await call(mcp_client, "control_session", session=name, action="pause") == "Sent 'pause' to Living Room TV."
    assert route.called


async def test_session_lookup_partial_client_name(sessions, jf, mcp_client):
    jf.post("/Sessions/s-web/Message").respond(204)
    assert await call(mcp_client, "send_message", session="web", text="hi") == "Message shown on Firefox."


async def test_session_lookup_errors(sessions, mcp_client):
    ambiguous = await call_error(mcp_client, "control_session", session="living room", action="pause")
    assert "matches several sessions" in ambiguous and "s-tv" in ambiguous and "s-ipad" in ambiguous
    missing = await call_error(mcp_client, "control_session", session="kitchen", action="pause")
    assert "No active session matches 'kitchen'" in missing and "Firefox (Jellyfin Web)" in missing
    no_rc = await call_error(mcp_client, "control_session", session="ipad", action="pause")
    assert "doesn't accept remote control" in no_rc


# -- play_on_device ----------------------------------------------------------


async def test_play_on_device(sessions, jf, mcp_client):
    route = jf.post("/Sessions/s-tv/Playing").respond(204)
    msg = await call(mcp_client, "play_on_device", session="Living Room TV", item_ids="m1, m2", mode="next",
                     start_position_seconds=90)
    assert params_of(route) == {"playCommand": "PlayNext", "itemIds": "m1,m2", "startPositionTicks": str(90 * TICKS)}
    assert msg == "Queued next: 2 item(s) on Living Room TV."


async def test_play_on_device_validation(sessions, jf, mcp_client):
    route = jf.post("/Sessions/s-tv/Playing").respond(204)
    assert "item_ids is empty" in await call_error(mcp_client, "play_on_device", session="s-tv", item_ids=" ")
    assert "can't be negative" in await call_error(
        mcp_client, "play_on_device", session="s-tv", item_ids="m1", start_position_seconds=-5
    )
    assert not route.called


# -- control_session ---------------------------------------------------------


async def test_seek_and_set_volume(sessions, jf, mcp_client):
    seek = jf.post("/Sessions/s-tv/Playing/Seek").respond(204)
    assert await call(mcp_client, "control_session", session="s-tv", action="seek", position_seconds=125.5) == \
        "Seeked Living Room TV to 125.5 s."
    assert params_of(seek) == {"seekPositionTicks": str(int(125.5 * TICKS))}

    command = jf.post("/Sessions/s-tv/Command").respond(204)
    await call(mcp_client, "control_session", session="s-tv", action="set_volume", volume=25)
    assert body_of(command) == {"Name": "SetVolume", "Arguments": {"Volume": "25"}}


async def test_general_command_path(sessions, jf, mcp_client):
    mute = jf.post("/Sessions/s-tv/Command/Mute").respond(204)
    await call(mcp_client, "control_session", session="s-tv", action="mute")
    assert mute.called


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        ({"session": "s-tv", "action": "seek"}, "seek needs position_seconds"),
        ({"session": "s-tv", "action": "set_volume", "volume": 150}, "between 0 and 100"),
        ({"session": "s-web", "action": "volume_up"}, "Firefox doesn't support 'volume_up'. Supported: no volume commands"),
        ({"session": "s-web", "action": "pause"}, "Nothing is playing on Firefox"),
    ],
)
async def test_control_session_validation(sessions, mcp_client, args, expected):
    assert expected in await call_error(mcp_client, "control_session", **args)


async def test_stop_is_allowed_when_idle(sessions, jf, mcp_client):
    stop = jf.post("/Sessions/s-web/Playing/Stop").respond(204)
    await call(mcp_client, "control_session", session="s-web", action="stop")
    assert stop.called


# -- send_message ------------------------------------------------------------


async def test_send_message(sessions, jf, mcp_client):
    route = jf.post("/Sessions/s-tv/Message").respond(204)
    await call(mcp_client, "send_message", session="s-tv", text="Dinner!", header="Home", timeout_seconds=5)
    assert body_of(route) == {"Header": "Home", "Text": "Dinner!", "TimeoutMs": 5000}

    await call(mcp_client, "send_message", session="s-tv", text="Stay", timeout_seconds=None)
    assert "TimeoutMs" not in body_of(route)


async def test_send_message_validation(sessions, jf, mcp_client):
    sessions_no_msg = [{**SESSIONS[0], "Capabilities": {"SupportedCommands": ["VolumeUp"]}}]
    jf.get("/Sessions").respond(json=sessions_no_msg)
    assert "doesn't support on-screen messages" in await call_error(mcp_client, "send_message", session="s-tv", text="x")
    assert "text is empty" in await call_error(mcp_client, "send_message", session="s-tv", text="  ")


# -- server_status -----------------------------------------------------------


async def test_server_status_sessions_include_ids(sessions, mcp_client):
    data = await call(mcp_client, "server_status", include="sessions")
    assert [s["id"] for s in data["sessions"]] == ["s-tv", "s-web", "s-ipad"]
