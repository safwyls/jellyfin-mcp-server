"""Filesystem side of the file tools: path mapping, safety checks, rename plans, trash.

Everything here works on paths inside Jellyfin's library folders only. Moves never
overwrite, never cross filesystems, and roll back if a later step fails.
"""

from __future__ import annotations

import errno
import json
import os
import re
import secrets
import time
from dataclasses import dataclass, field
from pathlib import Path

TRASH_DIR = ".jellyfin-mcp-trash"
MANIFEST = "manifest.json"

VIDEO_EXTS = {
    ".mkv", ".mp4", ".m4v", ".avi", ".mov", ".wmv", ".ts", ".m2ts", ".mts",
    ".webm", ".mpg", ".mpeg", ".flv", ".vob", ".iso", ".divx", ".ogv", ".3gp",
}
# Jellyfin "extras" naming: "Movie (2010)-trailer.mkv" belongs with "Movie (2010).mkv".
EXTRA_SUFFIXES = (
    "-trailer", "-sample", "-featurette", "-behindthescenes", "-deleted", "-deletedscene",
    "-interview", "-scene", "-short", "-other", "-clip", "-extra",
)
_FORBIDDEN = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
MAX_NAME = 200


class FileToolError(Exception):
    """A file operation was refused or failed; the message is for the user."""


# -- paths -------------------------------------------------------------------


def _jf_norm(path: str) -> str:
    return path.replace("\\", "/").rstrip("/") or "/"


@dataclass(frozen=True)
class PathMapper:
    """Translates between the paths Jellyfin reports and paths in this container."""

    pairs: tuple[tuple[str, str], ...] = ()

    def to_local(self, jellyfin_path: str) -> str:
        jf = _jf_norm(jellyfin_path)
        for jf_prefix, local_prefix in sorted(self.pairs, key=lambda p: len(p[0]), reverse=True):
            if jf == jf_prefix or jf.startswith(jf_prefix.rstrip("/") + "/"):
                rest = jf[len(jf_prefix):].lstrip("/")
                return os.path.normpath(os.path.join(local_prefix, *rest.split("/"))) if rest else os.path.normpath(local_prefix)
        return os.path.normpath(jf)

    def to_jellyfin(self, local_path: str) -> str:
        local = os.path.normpath(local_path)
        for jf_prefix, local_prefix in sorted(self.pairs, key=lambda p: len(p[1]), reverse=True):
            lp = os.path.normpath(local_prefix)
            if local == lp or local.startswith(lp.rstrip(os.sep) + os.sep):
                rel = os.path.relpath(local, lp)
                return jf_prefix if rel == "." else jf_prefix.rstrip("/") + "/" + rel.replace(os.sep, "/")
        return local.replace(os.sep, "/")


@dataclass(frozen=True)
class LibraryRoot:
    library: str
    jellyfin_path: str
    local_path: str  # resolved (realpath)


def _real(path: str) -> str:
    return os.path.realpath(path)


def _is_within(path: str, root: str) -> bool:
    path, root = os.path.normcase(path), os.path.normcase(root)
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def find_root(local_path: str, roots: list[LibraryRoot]) -> LibraryRoot:
    """The library root a path is inside, after resolving symlinks. Refuses anything else."""
    real = _real(local_path)
    for root in sorted(roots, key=lambda r: len(r.local_path), reverse=True):
        if _is_within(real, root.local_path):
            return root
    raise FileToolError(
        f"{local_path} is outside every Jellyfin library folder mounted here; refusing to touch it."
    )


def ensure_inside(local_path: str, root: LibraryRoot) -> None:
    """Refuse a path (existing or not) that resolves outside ``root``, symlinks included."""
    # A target may not exist yet: resolve its nearest existing ancestor, then re-append the rest.
    probe = local_path
    while not os.path.lexists(probe):
        parent = os.path.dirname(probe)
        if parent == probe:
            break
        probe = parent
    tail = os.path.relpath(local_path, probe)
    resolved = os.path.normpath(os.path.join(_real(probe), tail))
    if not _is_within(resolved, root.local_path):
        raise FileToolError(f"{local_path} would leave the library folder {root.local_path}; refusing.")


# -- names -------------------------------------------------------------------


def sanitize_name(name: str) -> str:
    """Make a safe single path component: no separators, reserved characters or trailing dots."""
    cleaned = _FORBIDDEN.sub(" ", name)
    cleaned = re.sub(r"\s+", " ", cleaned).strip().rstrip(". ")
    if cleaned in ("", ".", ".."):
        raise FileToolError(f"'{name}' is not usable as a file or folder name.")
    return cleaned[:MAX_NAME].rstrip(". ")


def is_video(name: str) -> bool:
    return os.path.splitext(name)[1].lower() in VIDEO_EXTS


def companion_files(directory: str, basename: str, main_file: str) -> list[str]:
    """Files that belong to a video by name: subtitles, .nfo, images, and extras like -trailer."""
    out = []
    for entry in sorted(os.listdir(directory)):
        if entry == main_file or not os.path.isfile(os.path.join(directory, entry)):
            continue
        if not entry.startswith(basename):
            continue
        rest = entry[len(basename):]
        if not rest.startswith((".", "-")):
            continue
        if is_video(entry) and not rest.lower().startswith(EXTRA_SUFFIXES):
            continue  # another video that merely shares a prefix
        out.append(entry)
    return out


def other_videos(directory: str, main_file: str, companions: list[str]) -> list[str]:
    return [
        e for e in sorted(os.listdir(directory))
        if e != main_file and e not in companions and is_video(e) and os.path.isfile(os.path.join(directory, e))
    ]


# -- moves -------------------------------------------------------------------


@dataclass
class Move:
    src: str
    dst: str
    kind: str = "file"  # "file" | "folder"


@dataclass
class Plan:
    moves: list[Move] = field(default_factory=list)
    make_dirs: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def check_plan(plan: Plan, root: LibraryRoot) -> None:
    """Refuse plans that overwrite, collide, or leave the library folder."""
    targets: set[str] = set()
    for m in plan.moves:
        for p in (m.src, m.dst):
            ensure_inside(p, root)
        if not os.path.lexists(m.src):
            raise FileToolError(f"{m.src} doesn't exist.")
        key = os.path.normcase(m.dst)
        if key in targets:
            raise FileToolError(f"Two files would be moved to {m.dst}.")
        targets.add(key)
        same_entry = os.path.normcase(m.src) == key
        if os.path.lexists(m.dst) and not same_entry and not _case_only_rename(m.src, m.dst):
            raise FileToolError(f"{m.dst} already exists; refusing to overwrite it.")
    for d in plan.make_dirs:
        ensure_inside(d, root)


def _case_only_rename(src: str, dst: str) -> bool:
    return src != dst and os.path.normcase(src) == os.path.normcase(dst) and os.path.samefile(src, dst)


def _rename(src: str, dst: str) -> None:
    if os.path.lexists(dst) and not _case_only_rename(src, dst):
        raise FileToolError(f"{dst} appeared while moving; stopped without overwriting it.")
    try:
        os.rename(src, dst)
    except OSError as e:
        if e.errno == errno.EXDEV:
            raise FileToolError(
                f"Can't move {src} to {dst}: they are on different filesystems (no copying is done)."
            ) from e
        raise FileToolError(f"Moving {src} to {dst} failed: {e.strerror or e}.") from e


def apply_plan(plan: Plan) -> None:
    """Run the moves in order; on any failure, undo the completed ones in reverse."""
    created: list[str] = []
    done: list[Move] = []
    try:
        for d in plan.make_dirs:
            if not os.path.isdir(d):
                os.makedirs(d)
                created.append(d)
        for m in plan.moves:
            if m.src == m.dst:
                continue
            _rename(m.src, m.dst)
            done.append(m)
    except Exception as e:
        errors = []
        for m in reversed(done):
            try:
                os.rename(m.dst, m.src)
            except OSError as undo_error:
                errors.append(f"{m.dst} -> {m.src}: {undo_error}")
        for d in reversed(created):
            try:
                os.rmdir(d)
            except OSError:
                pass
        message = str(e) if isinstance(e, FileToolError) else f"File operation failed: {e}"
        if errors:
            message += " Undo was incomplete, check these by hand: " + "; ".join(errors)
        else:
            message += " Nothing was changed (completed steps were undone)."
        raise FileToolError(message) from e


def plan_rename(main_local: str, new_name: str, item_type: str, root: LibraryRoot) -> Plan:
    """Rename a video (and its companion files) to ``new_name``; for movies, also its folder.

    Movies in their own folder get the folder renamed too. Movies sharing a folder with
    other videos (or sitting in the library root) are moved into a new folder of their own.
    """
    new_name = sanitize_name(new_name)
    directory, main_file = os.path.split(main_local)
    basename, ext = os.path.splitext(main_file)
    companions = companion_files(directory, basename, main_file)
    files = [main_file, *companions]

    def renamed(entry: str) -> str:
        return new_name + entry[len(basename):]

    plan = Plan()
    if item_type != "Movie":
        for entry in files:
            plan.moves.append(Move(os.path.join(directory, entry), os.path.join(directory, renamed(entry))))
        return _drop_noops(plan)

    in_library_root = os.path.normcase(_real(directory)) == os.path.normcase(root.local_path)
    if in_library_root or other_videos(directory, main_file, companions):
        target_dir = os.path.join(directory, new_name)
        plan.make_dirs.append(target_dir)
        plan.notes.append(f"{main_file} shares its folder with other videos, so it moves into its own folder '{new_name}'.")
        for entry in files:
            plan.moves.append(Move(os.path.join(directory, entry), os.path.join(target_dir, renamed(entry))))
        return plan

    for entry in files:
        plan.moves.append(Move(os.path.join(directory, entry), os.path.join(directory, renamed(entry))))
    parent, folder = os.path.split(directory)
    if folder != new_name:
        plan.moves.append(Move(directory, os.path.join(parent, new_name), kind="folder"))
    leftovers = [e for e in os.listdir(directory) if e not in files]
    if leftovers:
        plan.notes.append(f"Other files in the folder keep their names: {', '.join(sorted(leftovers)[:10])}.")
    return _drop_noops(plan)


def _drop_noops(plan: Plan) -> Plan:
    plan.moves = [m for m in plan.moves if m.src != m.dst]
    return plan


# -- trash -------------------------------------------------------------------


def _trash_root(root: LibraryRoot) -> str:
    return os.path.join(root.local_path, TRASH_DIR)


def _ensure_trash_root(root: LibraryRoot) -> str:
    trash = _trash_root(root)
    os.makedirs(trash, exist_ok=True)
    # Jellyfin skips folders that contain a .ignore file (and dot-folders).
    marker = os.path.join(trash, ".ignore")
    if not os.path.exists(marker):
        Path(marker).write_text("Files moved here by jellyfin-mcp. Restore with restore_from_trash.\n")
    return trash


def plan_trash(paths: list[str], root: LibraryRoot, info: dict) -> tuple[str, Plan, dict]:
    """Plan moving ``paths`` into a new trash entry, keeping their path relative to the root."""
    trash_id = time.strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(3)
    entry_dir = os.path.join(_trash_root(root), trash_id)
    plan = Plan()
    entries = []
    for p in paths:
        rel = os.path.relpath(_real(p), root.local_path)
        if rel.startswith("..") or TRASH_DIR in Path(rel).parts:
            raise FileToolError(f"{p} can't be trashed from here.")
        dst = os.path.join(entry_dir, "files", rel)
        plan.make_dirs.append(os.path.dirname(dst))
        plan.moves.append(Move(p, dst, kind="folder" if os.path.isdir(p) else "file"))
        entries.append({"original": p, "trashed": dst})
    manifest = {"id": trash_id, "created": time.strftime("%Y-%m-%dT%H:%M:%S"), "library": root.library,
                "entries": entries, **info}
    return trash_id, plan, manifest


def commit_trash(root: LibraryRoot, trash_id: str, plan: Plan, manifest: dict) -> None:
    """Write the manifest first, so trashed files are never left without a restore record."""
    entry_dir = os.path.join(_ensure_trash_root(root), trash_id)
    os.makedirs(entry_dir)
    manifest_path = os.path.join(entry_dir, MANIFEST)
    Path(manifest_path).write_text(json.dumps(manifest, indent=2))
    try:
        apply_plan(plan)
    except FileToolError:
        # apply_plan undid the moves; drop the now-unneeded manifest and entry folder.
        os.remove(manifest_path)
        for dirpath, _dirs, _files in sorted(os.walk(entry_dir), key=lambda w: len(w[0]), reverse=True):
            try:
                os.rmdir(dirpath)
            except OSError:
                pass
        raise


def list_trash_entries(roots: list[LibraryRoot]) -> list[dict]:
    out = []
    for root in roots:
        trash = _trash_root(root)
        if not os.path.isdir(trash):
            continue
        for entry in sorted(os.listdir(trash), reverse=True):
            manifest_path = os.path.join(trash, entry, MANIFEST)
            if not os.path.isfile(manifest_path):
                continue
            try:
                manifest = json.loads(Path(manifest_path).read_text())
            except (OSError, ValueError):
                continue
            manifest["size_bytes"] = _tree_size(os.path.join(trash, entry, "files"))
            manifest["_root"] = root
            out.append(manifest)
    return sorted(out, key=lambda m: m.get("id", ""), reverse=True)


def _tree_size(path: str) -> int:
    total = 0
    for dirpath, _dirs, filenames in os.walk(path):
        for f in filenames:
            try:
                total += os.path.getsize(os.path.join(dirpath, f))
            except OSError:
                pass
    return total


def plan_restore(manifest: dict) -> Plan:
    root: LibraryRoot = manifest["_root"]
    plan = Plan()
    for e in manifest["entries"]:
        if os.path.lexists(e["original"]):
            raise FileToolError(f"{e['original']} exists again; restore it by hand or move that file away first.")
        if not os.path.lexists(e["trashed"]):
            raise FileToolError(f"{e['trashed']} is missing from the trash; it may have been emptied.")
        plan.make_dirs.append(os.path.dirname(e["original"]))
        plan.moves.append(Move(e["trashed"], e["original"]))
    check_plan(plan, root)
    return plan


def finish_restore(manifest: dict) -> None:
    root: LibraryRoot = manifest["_root"]
    entry_dir = os.path.join(_trash_root(root), manifest["id"])
    os.remove(os.path.join(entry_dir, MANIFEST))
    # Remove the now-empty folders left behind in the trash entry.
    for dirpath, _dirs, _files in sorted(os.walk(entry_dir), key=lambda w: len(w[0]), reverse=True):
        try:
            os.rmdir(dirpath)
        except OSError:
            pass
