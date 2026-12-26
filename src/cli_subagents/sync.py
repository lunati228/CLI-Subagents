"""Point an account folder at the primary setup, so every login uses one shared pool.

Nothing is duplicated where the filesystem allows it:

* whole folders (agents, commands, ...) become one link (junction on Windows,
  symlink elsewhere) to the primary folder;
* folders whose top level the CLI also fills per account (skills, which holds
  `skills/synced`) get one link per entry instead;
* single files (CLAUDE.md) become hard links to the primary file, so an edit
  through any login changes the one shared file.

Copies are only a fallback (a hard link across drives, a folder link refused by
the OS). Every entry the sync creates is recorded in a manifest inside the
account folder so later runs can update or remove exactly those entries.

Safety rules, because the account folder is writable by the worker it serves:
* manifest keys must match the plan's shape; anything else is ignored;
* nothing is touched unless its parent is a real folder inside the account folder;
* links are only ever unlinked, never followed for deletion;
* copies are only deleted if they still match what was copied.
"""

from __future__ import annotations

import contextlib
from dataclasses import dataclass
import glob
import hashlib
import os
from pathlib import Path
import re
import shutil
import time
from typing import Any, Callable

from cli_subagents.fsutil import (
    copy_exclusive,
    is_link,
    link_target,
    make_dir_link,
    make_private_dir,
    read_json,
    remove_link,
    same_path,
    sha256_file,
    temp_sibling,
    tree_signature,
    write_json,
    write_private,
)

MANIFEST = ".cli-subagents-managed.json"


@dataclass(frozen=True)
class SyncPlan:
    whole: tuple[str, ...] = ()  # folders linked as a whole
    folders: tuple[str, ...] = ()  # folders mirrored entry by entry
    files: tuple[str, ...] = ()  # top-level files, hard-linked
    skip: frozenset[tuple[str, str]] = frozenset()  # (folder, name) the account owns


def new_report() -> dict[str, Any]:
    return {"linked": [], "copied": [], "removed": [], "conflicts": [], "warnings": []}


def _valid_name(name: str) -> bool:
    return (
        bool(name)
        and name not in (".", "..")
        and not name.startswith(".")
        and not any(char in name for char in "/\\:")
    )


def _valid_key(key: str, plan: SyncPlan) -> bool:
    if key in plan.files or key in plan.whole:
        return True
    folder, _, name = key.partition("/")
    return (folder in plan.folders or folder in plan.whole) and _valid_name(name)


def _inside(target: Path, relative: str) -> bool:
    """True if `target/relative`'s parent is a real folder at the expected place."""

    root = target.resolve()
    parent = (target / relative).parent
    if parent != target and is_link(parent):
        return False
    try:
        resolved = parent.resolve()
        return resolved == (root / Path(relative).parent).resolve() and resolved.is_relative_to(root)
    except OSError:
        return False


def sync(primary: Path, target: Path, plan: SyncPlan, report: dict[str, Any], *,
         generated: dict[str, bytes | None] | None = None) -> None:
    """A generated file replaces a source file. None withdraws only an unchanged managed file."""
    generated = generated or {}
    if not all(_valid_name(name) for name in generated):
        raise ValueError("generated files must have a plain top-level name")
    if is_link(target):
        report["conflicts"].append("the account folder itself is a link; not syncing into it")
        return
    make_private_dir(target)  # the account folder holds a login
    manifest_path = target / MANIFEST
    if is_link(manifest_path):
        report["conflicts"].append(f"{MANIFEST} is a link; not syncing")
        return
    manifest = read_json(manifest_path, {}) or {}
    raw_items = manifest.get("items") if isinstance(manifest, dict) else None
    if not isinstance(manifest, dict) or (raw_items is not None and not isinstance(raw_items, dict)):
        # Damaged record: trust none of it, so nothing here counts as a managed
        # (removable) entry and existing account files are left alone.
        report["warnings"].append(f"{MANIFEST}: damaged record; existing files left in place")
        raw_items = None
    items: dict[str, dict[str, Any]] = {
        key: value
        for key, value in (raw_items or {}).items()
        if isinstance(key, str) and isinstance(value, dict)
        and (value.get("kind") == "generated" if key in generated else _valid_key(key, plan))
    }

    desired: dict[str, Path | bytes] = {}
    per_entry = list(plan.folders)
    for folder in plan.whole:
        source = primary / folder
        if not source.is_dir():
            continue
        try:
            whole = _can_link_whole(source, target, folder, items, report)
        except OSError as exc:
            report["warnings"].append(f"could not make room for {folder}: {exc}")
            whole = False
        if whole:
            desired[folder] = source
        else:
            per_entry.append(folder)  # the account has its own content here; share entry by entry
    for folder in per_entry:
        source_dir = primary / folder
        if not source_dir.is_dir():
            continue
        for entry in source_dir.iterdir():
            if not _valid_name(entry.name) or (folder, entry.name) in plan.skip:
                continue
            desired[f"{folder}/{entry.name}"] = entry
    for name in plan.files:
        if name not in generated and (primary / name).is_file():
            desired[name] = primary / name
    desired.update((name, data) for name, data in generated.items() if data is not None)

    for relative in sorted(set(items) - set(desired), key=len, reverse=True):
        info = items[relative]
        try:
            if _remove(target, relative, info, report):
                # Drop the manifest entry only once cleanup succeeded; on failure it
                # stays, so the next sync retries instead of losing track of the file.
                items.pop(relative)
                report["removed"].append(relative)
        except OSError as exc:
            report["warnings"].append(f"could not remove {relative}: {exc}")

    def save_manifest() -> None:
        # Saved again right after each staged tree lands (CLI-14), so a crash
        # between the swap and the end-of-sync write cannot strand the new
        # tree against the old signature.
        write_json(manifest_path, {"version": 2, "primary": str(primary), "items": items})

    for relative, source in sorted(desired.items()):
        if not _inside(target, relative):
            report["conflicts"].append(f"{relative}: its folder in the account is a link or outside it; left alone")
            continue
        try:
            if isinstance(source, bytes):
                _sync_generated(target / relative, relative, source, items, report)
            elif source.is_dir():
                _sync_dir(source, target / relative, relative, items, report, save_manifest)
            else:
                _sync_file(source, target / relative, relative, items, report)
        except OSError as exc:
            report["warnings"].append(f"could not sync {relative}: {exc}")

    write_json(manifest_path, {"version": 2, "primary": str(primary), "items": items})


def fallback_copies(target: Path) -> list[str]:
    """Shared entries in an account folder that fell back to copies (no link was possible)."""

    if is_link(target / MANIFEST):
        return []
    manifest = read_json(target / MANIFEST, {}) or {}
    items = manifest.get("items") if isinstance(manifest, dict) else None
    if not isinstance(items, dict):
        return []
    return sorted(
        key for key, info in items.items()
        if isinstance(key, str) and isinstance(info, dict) and info.get("kind") in ("copy", "copydir")
    )


def _can_link_whole(source: Path, target: Path, folder: str, items: dict, report: dict) -> bool:
    """Make room for a whole-folder link; False if the account keeps its own content there."""

    destination = target / folder
    if is_link(destination) or not destination.exists():
        return True
    if not destination.is_dir():
        report["conflicts"].append(f"{folder}: account has a file with this name, left in place")
        return False
    if folder in items and _removal_conflict(target, folder, items[folder]) is None:
        return True  # our own copy of the whole folder, made where a link was refused
    # Take over the folder only if everything in it came from an earlier per-entry sync. Checked before
    # anything is removed: otherwise every sync would take the shared entries out and put them back.
    keys = [f"{folder}/{entry.name}" for entry in destination.iterdir()]
    if any(key not in items or _removal_conflict(target, key, items[key]) for key in keys):
        # A whole copy that a crash left newer than its manifest entry is adopted by _sync_dir.
        return items.get(folder, {}).get("kind") == "copydir" and _matching_signatures(source, destination) is not None
    for key in keys:
        if _remove(target, key, items[key], report):
            items.pop(key)
    destination.rmdir()
    return True


def _file_identity(path: Path) -> dict[str, int]:
    st = path.stat()
    return {"dev": int(st.st_dev), "ino": int(st.st_ino)}


def _matches_identity(path: Path, info: dict[str, Any]) -> bool:
    dev, ino = info.get("dev"), info.get("ino")
    if not isinstance(dev, int) or not isinstance(ino, int) or ino == 0:
        return False
    try:
        st = path.stat()
    except OSError:
        return False
    return int(st.st_dev) == dev and int(st.st_ino) == ino


def _copydir_unchanged(destination: Path, info: dict[str, Any]) -> bool:
    """True only when `destination` matches a content-verified v2 tree signature."""

    recorded = info.get("signature")
    return isinstance(recorded, str) and recorded.startswith("v2:") and tree_signature(destination) == recorded


def _is_managed_link(destination: Path, info: dict[str, Any]) -> bool:
    """False when the link points somewhere the sync never linked: then it is the account's own."""

    source, current = info.get("source"), link_target(destination)
    return not isinstance(source, str) or current is None or same_path(current, source)


def _removal_conflict(target: Path, relative: str, info: dict[str, Any]) -> str | None:
    """Why a managed entry must stay in the account folder, or None when it is still what the sync put there."""

    if not _inside(target, relative):
        return "its folder in the account is a link or outside it; left alone"
    destination = target / relative
    kind = info.get("kind")
    if is_link(destination):
        if kind == "generated":
            return "account has its own link, left in place"
        return None if _is_managed_link(destination, info) else "account has its own link, left in place"
    if not destination.exists():
        return None
    if kind == "hardlink" and destination.is_file():
        # Only if the file still matches the managed digest or is still linked to another name.
        recorded = info.get("sha256")
        try:
            st = destination.stat()
        except OSError:
            st = None
        unchanged = (recorded is not None and sha256_file(destination) == recorded) or (
            st is not None and st.st_nlink > 1 and _matches_identity(destination, info)
        )
        return None if unchanged else "edited in the account folder, left in place"
    if kind == "generated" and not _matches_identity(destination, info):
        return "replaced in the account folder, left in place"
    if kind in ("copy", "generated") and destination.is_file():
        return None if sha256_file(destination) == info.get("sha256") else "edited in the account folder, left in place"
    if kind == "copydir" and destination.is_dir():
        return None if _copydir_unchanged(destination, info) else "changed in the account folder, left in place"
    return "unexpected entry, left in place"


def _remove(target: Path, relative: str, info: dict[str, Any], report: dict[str, Any]) -> bool:
    conflict = _removal_conflict(target, relative, info)
    if conflict:
        report["conflicts"].append(f"{relative}: {conflict}")
        return False
    destination = target / relative
    if info.get("kind") == "copydir":
        _sweep_stale_siblings(destination, relative, report)
    if is_link(destination):
        remove_link(destination)
    elif destination.is_dir():
        # Out of the way first: a tree deleted halfway in place would look edited from then on and stay.
        # The entry stays in the manifest until the tree is gone, so a later sync sweeps what is left.
        doomed = _fresh_sibling(destination)
        _rename_dir(destination, doomed)
        shutil.rmtree(doomed)
    elif destination.exists():
        destination.unlink()
    return True


def _rename_dir(source_dir: Path, destination_dir: Path) -> None:
    for attempt in range(20):
        try:
            os.rename(source_dir, destination_dir)
            return
        except PermissionError:
            # Windows: a momentary lock (indexer, antivirus) refuses the rename, like write_private.
            if attempt == 19:
                raise
            time.sleep(0.05)


def _fresh_sibling(destination: Path) -> Path:
    staged = temp_sibling(destination)
    while os.path.lexists(staged):
        staged = temp_sibling(destination)
    return staged


def _remove_staged(path: Path) -> None:
    """Remove a staged sibling we created: a link is unlinked, never followed."""
    if is_link(path):
        with contextlib.suppress(OSError):
            remove_link(path)
    else:
        shutil.rmtree(path, ignore_errors=True)


def _sweep_stale_siblings(destination: Path, relative: str, report: dict) -> None:
    """Remove staging/backup leftovers of a dead refresh next to `destination`.

    Only names this code generates (temp_sibling: `.<name>.<12 hex>.tmp`) and
    only real directories are removed; anything else is left alone. A failure
    warns, never crashes the sync.
    """
    pattern = re.compile(rf"^\.{re.escape(destination.name)}\.[0-9a-f]{{12}}\.tmp$")
    try:
        siblings = list(destination.parent.iterdir())
    except OSError:
        return
    for sibling in siblings:
        if not pattern.match(sibling.name) or is_link(sibling) or not sibling.is_dir():
            continue
        try:
            shutil.rmtree(sibling)
        except OSError as exc:
            report["warnings"].append(f"could not remove stale staging for {relative}: {exc}")


def _restore_superseded(destination: Path, info: dict[str, Any]) -> None:
    """Put the old copy back after a refresh that died between its two renames.

    The tree is then only under its backup name, where the sweep would delete it before a new copy exists.
    """

    if info.get("kind") != "copydir" or os.path.lexists(destination) or not destination.parent.is_dir():
        return
    for sibling in destination.parent.glob(f".{glob.escape(destination.name)}.*.tmp"):
        if sibling.is_dir() and not is_link(sibling) and _copydir_unchanged(sibling, info):
            _rename_dir(sibling, destination)
            return


def _refresh_copydir(
    source: Path, destination: Path, relative: str, items: dict, report: dict, signature: str,
    save_manifest: Callable[[], None] | None = None,
) -> None:
    """Replace a copied tree via a fully staged sibling, swapping only on success.

    A partway copy leaves the old tree and the manifest untouched, so the next
    sync retries the refresh instead of reporting the partial tree as edited.
    Same parent, so both renames stay on one filesystem.
    """

    _sweep_stale_siblings(destination, relative, report)
    staged = _fresh_sibling(destination)
    try:
        shutil.copytree(source, staged)
        # Signature of the staged tree, computed before anything is renamed
        # into place: after the swap only the rename and the manifest save
        # remain, so no crash window sits between placement and recording.
        staged_signature = tree_signature(staged)
    except BaseException:
        shutil.rmtree(staged, ignore_errors=True)
        raise
    backup = _fresh_sibling(destination)
    try:
        _rename_dir(destination, backup)
    except BaseException:
        shutil.rmtree(staged, ignore_errors=True)
        raise
    try:
        _rename_dir(staged, destination)
    except BaseException:
        with contextlib.suppress(OSError):
            _rename_dir(backup, destination)  # roll the old tree back into place
        shutil.rmtree(staged, ignore_errors=True)
        raise
    items[relative] = {
        "kind": "copydir",
        "source": str(source),
        "signature": staged_signature,
        "source_signature": signature,
    }
    report["copied"].append(relative)
    if save_manifest is not None:
        save_manifest()  # the new tree is in place: record it before anything else can fail
    try:
        shutil.rmtree(backup)
    except OSError as exc:
        report["warnings"].append(f"could not remove superseded copy of {relative}: {exc}")


def _place_new_dir(
    source: Path, destination: Path, relative: str, items: dict, report: dict,
    save_manifest: Callable[[], None] | None = None,
) -> None:
    """Link or copy a new folder through a staged sibling, renamed into place.

    A partway initial copy leaves no destination tree and no manifest entry,
    so the next sync retries instead of reporting the partial tree as the
    account's own copy forever. A link created at the staged name renames
    like any other entry (same parent, one filesystem).
    """

    _sweep_stale_siblings(destination, relative, report)
    destination.parent.mkdir(parents=True, exist_ok=True)
    staged = _fresh_sibling(destination)
    try:
        kind = make_dir_link(source, staged)
        # Signatures on the staged tree (and the source), computed before the
        # rename into place: only the rename and the manifest save remain.
        staged_signature = tree_signature(staged) if kind == "copy" else None
        source_signature = tree_signature(source) if kind == "copy" else None
        _rename_dir(staged, destination)
    except BaseException:
        _remove_staged(staged)
        raise
    if kind == "copy":
        items[relative] = {
            "kind": "copydir",
            "source": str(source),
            "signature": staged_signature,
            "source_signature": source_signature,
        }
        report["copied"].append(relative)
    else:
        items[relative] = {"kind": "link", "source": str(source)}
        report["linked"].append(relative)
    if save_manifest is not None:
        save_manifest()


def _matching_signatures(source: Path, destination: Path) -> tuple[str, str] | None:
    """(destination, source) signatures when a placed tree equals the source.

    Repairs a crash between renaming a staged copy into place and saving the
    manifest: the new tree sits against the old (or no) signature, which the
    checks below would otherwise report as a permanent conflict. A tree
    identical to the current source carries no account edits, so adopting it
    as the managed copy loses nothing; anything else stays a conflict.
    """

    if not destination.is_dir():
        return None
    destination_signature = tree_signature(destination)
    # Placed trees are dereferenced copies (copytree follows links), while the
    # normal source signature hashes links as L+target, so a link-containing
    # source must be compared dereferenced or it can never be adopted. The
    # recorded source_signature stays the normal one: later refresh checks
    # compare it against tree_signature(source).
    if destination_signature != tree_signature(source, follow_links=True):
        return None
    return (destination_signature, tree_signature(source))


def _sync_dir(source: Path, destination: Path, relative: str, items: dict, report: dict,
              save_manifest: Callable[[], None] | None = None) -> None:
    # Sweep here too, not only at refresh/place start: a crash inside
    # _refresh_copydir's save (which precedes the backup removal) leaves the
    # backup sibling behind, and the adoption/unchanged returns below would
    # otherwise strand it forever.
    info = items.get(relative)
    _restore_superseded(destination, info or {})
    _sweep_stale_siblings(destination, relative, report)
    if is_link(destination):
        current = link_target(destination)
        if current and same_path(current, source):
            items[relative] = {"kind": "link", "source": str(source)}
            return
        if not info or not _is_managed_link(destination, info):
            report["conflicts"].append(f"{relative}: account has its own link, left in place")
            return
        remove_link(destination)
    elif destination.exists():
        if info and info.get("kind") == "copydir" and destination.is_dir():
            if not _copydir_unchanged(destination, info):
                matching = _matching_signatures(source, destination)
                if matching is None:
                    report["conflicts"].append(f"{relative}: changed in the account folder, left in place")
                    return
                items[relative] = {"kind": "copydir", "source": str(source),
                                   "signature": matching[0], "source_signature": matching[1]}
                return
            signature = tree_signature(source)
            if signature != info.get("source_signature"):
                _refresh_copydir(source, destination, relative, items, report, signature, save_manifest)
            return
        matching = _matching_signatures(source, destination)
        if matching is not None:
            items[relative] = {"kind": "copydir", "source": str(source),
                               "signature": matching[0], "source_signature": matching[1]}
            return
        report["conflicts"].append(f"{relative}: account has its own copy, left in place")
        return
    _place_new_dir(source, destination, relative, items, report, save_manifest)


def _sync_generated(path: Path, name: str, data: bytes, items: dict, report: dict) -> None:
    digest = hashlib.sha256(data).hexdigest()
    info = items.get(name, {})
    if os.path.lexists(path):
        if not info or _removal_conflict(path.parent, name, info):
            report["conflicts"].append(f"{name}: account has its own version, left in place")
            return
        if digest == info["sha256"]:
            return
    write_private(path, data)
    items[name] = {"kind": "generated", "sha256": digest, **_file_identity(path)}
    report["copied"].append(name)


def _same_file(left: Path, right: Path) -> bool:
    try:
        return os.path.samefile(left, right)
    except OSError:
        return False


def _sync_file(source: Path, destination: Path, relative: str, items: dict, report: dict) -> None:
    info = items.get(relative)
    if is_link(destination):
        report["conflicts"].append(f"{relative}: is a link in the account folder, left in place")
        return
    if destination.exists() and _same_file(source, destination):
        items[relative] = {"kind": "hardlink", "source": str(source), "sha256": sha256_file(destination),
                           **_file_identity(destination)}
        return
    wanted = sha256_file(source)
    if destination.exists():
        current = sha256_file(destination)
        recorded = info.get("sha256") if info else None
        # A managed entry may be replaced only if nobody edited it in the account folder:
        # same content as current source or last synced version, or same managed hardlink inode
        # (when the primary file was saved as a new inode).
        replaceable = info is not None and (
            current in (wanted, recorded)
            or (info.get("kind") == "hardlink" and _matches_identity(destination, info))
        )
        if not replaceable and current != wanted:
            report["conflicts"].append(f"{relative}: account has its own version, left in place")
            return
    destination.parent.mkdir(parents=True, exist_ok=True)
    # A fresh random name, created exclusively: nothing already there is followed or reused.
    temporary = temp_sibling(destination)
    try:
        try:
            os.link(source, temporary)
            kind = "hardlink"
        except OSError:
            copy_exclusive(source, temporary)  # different drive: fall back to a copy
            kind = "copy"
        os.replace(temporary, destination)
    finally:
        if os.path.lexists(temporary):
            os.unlink(temporary)
    items[relative] = {"kind": kind, "source": str(source), "sha256": wanted, **_file_identity(destination)}
    report["linked" if kind == "hardlink" else "copied"].append(relative)
