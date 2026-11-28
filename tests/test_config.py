import pytest

from jellyfin_mcp.config import ConfigError, load_settings

BASE = {
    "JELLYFIN_URL": "http://jf.test:8096/",
    "JELLYFIN_API_KEY": "k",
    "JELLYFIN_USERNAME": "alice",
}


def test_defaults():
    s = load_settings(BASE)
    assert s.jellyfin_url == "http://jf.test:8096"  # trailing slash stripped
    assert s.mode == "standard"
    assert s.transport == "stdio"
    assert (s.host, s.port, s.path) == ("0.0.0.0", 8000, "/mcp")
    assert s.jellyfin_verify_ssl is True
    assert s.enabled_levels == {"read", "write"}


def test_missing_required_vars_are_named():
    with pytest.raises(ConfigError, match="JELLYFIN_API_KEY, JELLYFIN_USERNAME"):
        load_settings({"JELLYFIN_URL": "http://x"})


def test_url_needs_scheme():
    with pytest.raises(ConfigError, match="http://"):
        load_settings({**BASE, "JELLYFIN_URL": "192.168.1.5:8096"})


@pytest.mark.parametrize("bad", [("JELLYFIN_MCP_MODE", "god"), ("MCP_TRANSPORT", "ws"), ("MCP_PORT", "abc")])
def test_invalid_values_rejected(bad):
    key, value = bad
    with pytest.raises(ConfigError, match=key):
        load_settings({**BASE, key: value})


def test_path_map_parsing():
    s = load_settings({**BASE, "JELLYFIN_MCP_PATH_MAP": " /media/movies/ = /mnt/a, b ; \\data\\tv=/mnt/tv ;"})
    assert s.path_map == (("/media/movies", "/mnt/a, b"), ("/data/tv", "/mnt/tv"))
    assert load_settings(BASE).path_map == ()
    with pytest.raises(ConfigError, match="jellyfin_path=local_path"):
        load_settings({**BASE, "JELLYFIN_MCP_PATH_MAP": "/media/movies"})
    with pytest.raises(ConfigError, match="empty side"):
        load_settings({**BASE, "JELLYFIN_MCP_PATH_MAP": "=/mnt/x"})


def test_mode_and_ssl_parsing():
    s = load_settings({**BASE, "JELLYFIN_MCP_MODE": "READ-ONLY", "JELLYFIN_VERIFY_SSL": "false"})
    assert s.mode == "read-only"
    assert s.enabled_levels == {"read"}
    assert s.jellyfin_verify_ssl is False
