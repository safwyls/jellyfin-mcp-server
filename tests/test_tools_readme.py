"""jellyfin_mcp/tools/README.md lists every tool the server can register, and nothing else."""

import re
from pathlib import Path

from fastmcp import Client

from jellyfin_mcp.server import create_server

from .conftest import make_settings

README = Path(__file__).resolve().parent.parent / "jellyfin_mcp" / "tools" / "README.md"
SERVICES = {
    "RADARR_URL": "http://radarr.test", "RADARR_API_KEY": "k",
    "SONARR_URL": "http://sonarr.test", "SONARR_API_KEY": "k",
    "SEERR_URL": "http://seerr.test", "SEERR_API_KEY": "k",
    "TUNARR_URL": "http://tunarr.test",
}


async def test_tools_readme_lists_every_tool():
    async with Client(create_server(make_settings(JELLYFIN_MCP_MODE="admin", **SERVICES))) as c:
        registered = {t.name for t in await c.list_tools()}
    listed = set(re.findall(r"^\| `(\w+)` \|", README.read_text(encoding="utf-8"), re.M))
    assert not registered - listed, f"add to {README.name}: {sorted(registered - listed)}"
    assert not listed - registered, f"no longer registered, remove from {README.name}: {sorted(listed - registered)}"
