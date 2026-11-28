"""File tools: real temporary library folders on disk, Jellyfin mocked with respx."""

import json
import os

import pytest
from fastmcp import Client

from jellyfin_mcp import files as fs
from jellyfin_mcp.files import FileToolError, LibraryRoot, PathMapper, find_root, sanitize_name
from jellyfin_mcp.server import create_server

from .conftest import call, call_error, make_settings


def touch(path, text="x"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)


@pytest.fixture
def library(tmp_path):
    """movies/ (flat + per-movie folders) and shows/ library folders with messy names."""
    m, s = tmp_path / "movies", tmp_path / "shows"
    for rel in [
        "Alien.1979.1080p.mkv", "Alien.1979.1080p.en.srt", "Alien.1979.1080p.nfo", "Other.Movie.mkv",
        "Blade Runner/BR.mkv", "Blade Runner/BR-trailer.mkv", "Blade Runner/BR.nfo", "Blade Runner/poster.jpg",
        "Dup/Alien copy.mkv", "Dup/Alien copy.en.srt",
        "Taken (2008)/Taken (2008).mkv",
    ]:
        touch(str(m / rel))
    touch(str(s / "Show" / "Season 01" / "show.s01e02.mkv"))
    touch(str(s / "Show" / "Season 01" / "show.s01e02.en.srt"))
    touch(str(tmp_path / "outside" / "secret.mkv"))
    return tmp_path


ITEMS = {
    "alien": {"Type": "Movie", "Name": "Alien", "ProductionYear": 1979, "Path": "/media/movies/Alien.1979.1080p.mkv",
              "ProviderIds": {"Imdb": "tt0078748"}, "UserData": {"Played": True, "IsFavorite": True}},
    "dup": {"Type": "Movie", "Name": "Alien", "ProductionYear": 1979, "Path": "/media/movies/Dup/Alien copy.mkv",
            "ProviderIds": {"Imdb": "tt0078748"}},
    "br": {"Type": "Movie", "Name": "Blade Runner", "ProductionYear": 1982, "Path": "/media/movies/Blade Runner/BR.mkv",
           "ProviderIds": {"Imdb": "tt0083658", "Tmdb": "78"}},
    "taken": {"Type": "Movie", "Name": "Taken", "ProductionYear": 2008, "Path": "/media/movies/Taken (2008)/Taken (2008).mkv"},
    "ep": {"Type": "Episode", "Name": "Pilot", "SeriesName": "Show", "SeriesId": "s1", "ParentIndexNumber": 1,
           "IndexNumber": 2, "Path": "/media/shows/Show/Season 01/show.s01e02.mkv"},
    "multi": {"Type": "Movie", "Name": "Two Versions", "Path": "/media/movies/Taken (2008)/Taken (2008).mkv",
              "MediaSources": [{"Path": "/a.mkv"}, {"Path": "/b.mkv"}]},
    "outside": {"Type": "Movie", "Name": "Secret", "ProductionYear": 2000, "Path": "/media/outside/secret.mkv"},
    "series": {"Type": "Series", "Name": "Show", "Path": "/media/shows/Show"},
}


@pytest.fixture
def jf_files(jf, library):
    jf.get("/Library/VirtualFolders").respond(json=[
        {"Name": "Movies", "Locations": ["/media/movies"]},
        {"Name": "Shows", "Locations": ["/media/shows"]},
    ])
    for item_id, item in ITEMS.items():
        jf.get(f"/Items/{item_id}").respond(json={"Id": item_id, **item})
    jf.updates = jf.post("/Library/Media/Updated").respond(204)
    return jf


@pytest.fixture
async def admin(library):
    path_map = ";".join(f"/media/{d}={library / d}" for d in ("movies", "shows", "outside"))
    settings = make_settings(JELLYFIN_MCP_MODE="admin", JELLYFIN_MCP_PATH_MAP=path_map)
    async with Client(create_server(settings)) as client:
        yield client


def updates_of(jf):
    return [(u["Path"], u["UpdateType"]) for u in json.loads(jf.updates.calls[-1].request.content)["Updates"]]


# -- pure helpers ------------------------------------------------------------


def test_path_mapper_round_trip(tmp_path):
    mapper = PathMapper((("/media", str(tmp_path / "m")), ("/media/movies", str(tmp_path / "mv"))))
    local = mapper.to_local("/media/movies/A (1)/A (1).mkv")
    assert local == os.path.normpath(str(tmp_path / "mv" / "A (1)" / "A (1).mkv"))  # longest prefix wins
    assert mapper.to_jellyfin(local) == "/media/movies/A (1)/A (1).mkv"
    assert mapper.to_local("/media/tv/x.mkv") == os.path.normpath(str(tmp_path / "m" / "tv" / "x.mkv"))
    assert PathMapper().to_local("/same/path") == os.path.normpath("/same/path")


def test_sanitize_name():
    assert sanitize_name('Mission: Impossible / "Ghost" Protocol?') == "Mission Impossible Ghost Protocol"
    assert sanitize_name("Trailing dots...  ") == "Trailing dots"
    with pytest.raises(FileToolError):
        sanitize_name(" ?? ")


def test_find_root_refuses_outside_and_symlink_escape(library):
    root = LibraryRoot("Movies", "/media/movies", os.path.realpath(library / "movies"))
    assert find_root(str(library / "movies" / "Dup" / "Alien copy.mkv"), [root]) == root
    with pytest.raises(FileToolError, match="outside every Jellyfin library"):
        find_root(str(library / "outside" / "secret.mkv"), [root])
    link = library / "movies" / "escape.mkv"
    try:
        os.symlink(library / "outside" / "secret.mkv", link)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks not permitted here")
    with pytest.raises(FileToolError, match="outside every Jellyfin library"):
        find_root(str(link), [root])


# -- list_item_files ---------------------------------------------------------


async def test_list_item_files_classifies_folder(jf_files, admin, library):
    data = await call(admin, "list_item_files", item_id="alien")
    kinds = {f["name"]: f["kind"] for f in data["files"]}
    assert kinds["Alien.1979.1080p.mkv"] == "main"
    assert kinds["Alien.1979.1080p.en.srt"] == kinds["Alien.1979.1080p.nfo"] == "companion"
    assert kinds["Other.Movie.mkv"] == "other_video"
    assert kinds["Blade Runner"] == "folder"
    assert data["suggested_name"] == "Alien (1979)"
    assert data["library"] == "Movies" and data["visible"] is True
    assert "own folder" in data["note"]


# -- rename_item_files -------------------------------------------------------


async def test_rename_dry_run_changes_nothing(jf_files, admin, library):
    data = await call(admin, "rename_item_files", item_id="br")
    folder = library / "movies" / "Blade Runner"
    assert data["dry_run"] is True and data["new_name"] == "Blade Runner (1982)"
    assert [(os.path.basename(m["from"]), os.path.basename(m["to"])) for m in data["moves"]] == [
        ("BR.mkv", "Blade Runner (1982).mkv"),
        ("BR-trailer.mkv", "Blade Runner (1982)-trailer.mkv"),
        ("BR.nfo", "Blade Runner (1982).nfo"),
        ("Blade Runner", "Blade Runner (1982)"),
    ]
    assert data["moves"][-1]["kind"] == "folder"
    assert any("poster.jpg" in n for n in data["notes"])
    assert sorted(os.listdir(folder)) == ["BR-trailer.mkv", "BR.mkv", "BR.nfo", "poster.jpg"]
    assert not jf_files.updates.called


async def test_rename_own_folder_applies_and_notifies(jf_files, admin, library):
    data = await call(admin, "rename_item_files", item_id="br", include_provider_id=True, dry_run=False)
    new = library / "movies" / "Blade Runner (1982) [imdbid-tt0083658]"
    assert data["applied"] is True
    assert not (library / "movies" / "Blade Runner").exists()
    assert sorted(os.listdir(new)) == sorted([
        "Blade Runner (1982) [imdbid-tt0083658].mkv", "Blade Runner (1982) [imdbid-tt0083658]-trailer.mkv",
        "Blade Runner (1982) [imdbid-tt0083658].nfo", "poster.jpg"])
    assert updates_of(jf_files) == [("/media/movies/Blade Runner", "Deleted"),
                                    ("/media/movies/Blade Runner (1982) [imdbid-tt0083658]", "Created")]


async def test_rename_flat_movie_moves_into_own_folder(jf_files, admin, library):
    data = await call(admin, "rename_item_files", item_id="alien", dry_run=False)
    new = library / "movies" / "Alien (1979)"
    assert sorted(os.listdir(new)) == ["Alien (1979).en.srt", "Alien (1979).mkv", "Alien (1979).nfo"]
    assert (library / "movies" / "Other.Movie.mkv").exists()  # the other video stays
    assert data["watch_state_before"] == {"played": True, "favorite": True}
    assert ("/media/movies/Alien (1979)", "Created") in updates_of(jf_files)
    assert ("/media/movies/Alien.1979.1080p.mkv", "Deleted") in updates_of(jf_files)


async def test_rename_episode(jf_files, admin, library):
    await call(admin, "rename_item_files", item_id="ep", dry_run=False)
    assert sorted(os.listdir(library / "shows" / "Show" / "Season 01")) == [
        "Show S01E02 - Pilot.en.srt", "Show S01E02 - Pilot.mkv"]


async def test_rename_already_named_is_a_noop(jf_files, admin):
    data = await call(admin, "rename_item_files", item_id="taken", dry_run=False)
    assert data["moves"] == [] and "already have this name" in data["note"]


async def test_rename_refuses_to_overwrite(jf_files, admin, library):
    touch(str(library / "movies" / "Blade Runner" / "Blade Runner (1982).nfo"))
    message = await call_error(admin, "rename_item_files", item_id="br", dry_run=False)
    assert "already exists; refusing to overwrite" in message
    assert (library / "movies" / "Blade Runner" / "BR.mkv").exists()


async def test_rename_rolls_back_on_failure(jf_files, admin, library, monkeypatch):
    real_rename, calls = os.rename, []

    def flaky(src, dst):
        calls.append(src)
        if len(calls) == 3:
            raise OSError(13, "Permission denied")
        real_rename(src, dst)

    monkeypatch.setattr(fs.os, "rename", flaky)
    message = await call_error(admin, "rename_item_files", item_id="br", dry_run=False)
    assert "Permission denied" in message and "Nothing was changed" in message
    assert sorted(os.listdir(library / "movies" / "Blade Runner")) == ["BR-trailer.mkv", "BR.mkv", "BR.nfo", "poster.jpg"]


@pytest.mark.parametrize(
    ("item_id", "expected"),
    [
        ("multi", "has 2 versions merged"),
        ("series", "works on movies and episodes"),
        ("outside", "outside every Jellyfin library folder"),
    ],
)
async def test_rename_refusals(jf_files, admin, item_id, expected):
    assert expected in await call_error(admin, "rename_item_files", item_id=item_id)


async def test_rename_custom_name_is_sanitized(jf_files, admin, library):
    data = await call(admin, "rename_item_files", item_id="br", new_name="Blade Runner: Final Cut (1982)")
    assert data["moves"][-1]["to"].endswith("Blade Runner Final Cut (1982)")


# -- trash / restore ---------------------------------------------------------


async def test_trash_duplicate_round_trip(jf_files, admin, library):
    preview = await call(admin, "trash_duplicate", item_id="dup", duplicate_of="alien")
    assert preview["dry_run"] is True
    assert preview["duplicate_because"] == "same Imdb ID tt0078748"
    assert preview["trashing"] == [str(library / "movies" / "Dup")]  # own folder: whole folder goes
    assert (library / "movies" / "Dup").exists()

    done = await call(admin, "trash_duplicate", item_id="dup", duplicate_of="alien", dry_run=False)
    trash = library / "movies" / ".jellyfin-mcp-trash"
    assert not (library / "movies" / "Dup").exists()
    assert (trash / ".ignore").exists()
    assert (trash / done["trash_id"] / "files" / "Dup" / "Alien copy.mkv").exists()
    assert updates_of(jf_files) == [("/media/movies/Dup", "Deleted")]

    listed = await call(admin, "list_trash")
    assert listed[0]["trash_id"] == done["trash_id"]
    assert listed[0]["kept"]["id"] == "alien" and listed[0]["size_bytes"] == 2

    restored = await call(admin, "restore_from_trash", trash_id=done["trash_id"])
    assert (library / "movies" / "Dup" / "Alien copy.mkv").exists()
    assert not (trash / done["trash_id"]).exists()
    assert restored["restored"] == [str(library / "movies" / "Dup")]
    assert updates_of(jf_files) == [("/media/movies/Dup", "Created")]


async def test_trash_flat_file_takes_companions_only(jf_files, admin, library):
    data = await call(admin, "trash_duplicate", item_id="alien", duplicate_of="dup")
    assert sorted(os.path.basename(p) for p in data["trashing"]) == [
        "Alien.1979.1080p.en.srt", "Alien.1979.1080p.mkv", "Alien.1979.1080p.nfo"]


async def test_trash_refuses_non_duplicates(jf_files, admin, library):
    message = await call_error(admin, "trash_duplicate", item_id="br", duplicate_of="alien", dry_run=False)
    assert "don't look like duplicates" in message
    assert (library / "movies" / "Blade Runner" / "BR.mkv").exists()


async def test_trash_refuses_when_kept_copy_is_missing(jf_files, admin, library):
    os.remove(library / "movies" / "Alien.1979.1080p.mkv")
    assert "isn't visible here" in await call_error(admin, "trash_duplicate", item_id="dup", duplicate_of="alien")


async def test_restore_refuses_when_original_reappeared(jf_files, admin, library):
    done = await call(admin, "trash_duplicate", item_id="dup", duplicate_of="alien", dry_run=False)
    touch(str(library / "movies" / "Dup" / "new.mkv"))
    assert "exists again" in await call_error(admin, "restore_from_trash", trash_id=done["trash_id"])
    assert "No trash entry 'nope'" in await call_error(admin, "restore_from_trash", trash_id="nope")


async def test_collection_libraries_are_not_file_roots(jf, admin, library):
    # A boxsets library pointing at a real folder must still never become a file root.
    jf.get("/Library/VirtualFolders").respond(json=[
        {"Name": "Collections", "CollectionType": "boxsets", "Locations": ["/media/movies"]},
    ])
    assert "None of Jellyfin's library folders are visible" in await call_error(admin, "list_trash")


async def test_no_mounted_libraries(jf, admin):
    jf.get("/Library/VirtualFolders").respond(json=[{"Name": "Movies", "Locations": ["/not/mounted"]}])
    jf.get("/Items/x").respond(json={"Id": "x", "Type": "Movie", "Name": "X", "Path": "/not/mounted/x.mkv"})
    assert "isn't visible here" in await call_error(admin, "rename_item_files", item_id="x")
    assert "None of Jellyfin's library folders are visible" in await call_error(admin, "list_trash")


# -- versions ----------------------------------------------------------------


async def test_manage_versions(jf_files, admin):
    merge = jf_files.post("/Videos/MergeVersions").respond(204)
    msg = await call(admin, "manage_versions", action="merge", item_ids="alien, dup")
    assert dict(merge.calls[-1].request.url.params) == {"ids": "alien,dup"}
    assert msg.startswith("Merged 2 items")
    assert "Only movies" in await call_error(admin, "manage_versions", action="merge", item_ids="alien,ep")
    split = jf_files.delete("/Videos/alien/AlternateSources").respond(204)
    await call(admin, "manage_versions", action="split", item_ids="alien")
    assert split.called
    assert "exactly one" in await call_error(admin, "manage_versions", action="split", item_ids="alien,dup")
