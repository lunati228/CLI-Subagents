"""Find the checkouts of a git repository by reading git's own metadata files.

A nested helper may work in a linked worktree of a repository its parent job runs in (and in that
repository's main checkout when the parent runs in a linked worktree). This module lists those
checkouts without running `git`, since repository config can run programs. Every entry is checked
both ways: the repository's `worktrees/<name>/gitdir` must point at `<checkout>/.git`, and that
`.git` file must point back at the same entry. Links, missing folders, network paths and anything
that doesn't match grant nothing.
"""

from __future__ import annotations

import os
from pathlib import Path

from cli_subagents.fsutil import is_link


def _network(text: str) -> bool:
    return text.startswith(("\\\\", "//"))


def _real_dir(path: Path) -> Path | None:
    """The resolved folder, or None when it's missing, a link or not a plain folder."""

    try:
        if is_link(path) or not path.is_dir():
            return None
        return path.resolve(strict=True)
    except (OSError, RuntimeError):
        return None


def _read_pointer(path: Path, prefix: str = "") -> str | None:
    """One line from a small metadata file that is a plain file (not a link)."""

    try:
        if is_link(path) or not path.is_file() or path.stat().st_size > 4096:
            return None
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    for line in text.splitlines():
        line = line.strip()
        if not prefix:
            value = line
        elif line.lower().startswith(prefix):
            value = line[len(prefix):].strip()
        else:
            continue
        if value and "\0" not in value and not _network(value):
            return value
        return None
    return None


def _resolve_pointer(value: str, base: Path) -> Path | None:
    target = Path(value)
    if not target.is_absolute():
        target = base / target
    if _network(str(target)):
        return None
    return _real_dir(target)


def _linked_gitdir(checkout: Path) -> Path | None:
    """For a checkout whose `.git` is a file: the resolved `worktrees/<name>` folder it names."""

    value = _read_pointer(checkout / ".git", "gitdir:")
    if value is None:
        return None
    return _resolve_pointer(value, checkout)


def _common_dir(checkout: Path) -> tuple[Path, bool] | None:
    """The repository's common git dir for a checkout root, and whether the checkout is a linked worktree."""

    marker = checkout / ".git"
    try:
        if is_link(marker):
            return None
        if marker.is_dir():
            common = _real_dir(marker)
            if common is None or common != (checkout / ".git") or not (common / "HEAD").is_file():
                return None
            return common, False
    except OSError:
        return None
    gitdir = _linked_gitdir(checkout)
    if gitdir is None:
        return None
    common_value = _read_pointer(gitdir / "commondir")
    if common_value is None:
        return None
    common = _resolve_pointer(common_value, gitdir)
    if common is None or gitdir.parent != common / "worktrees" or not (common / "HEAD").is_file():
        return None
    if _registered_checkout(common, gitdir) != checkout:
        return None
    return common, True


def _registered_checkout(common: Path, entry: Path) -> Path | None:
    """The checkout a `worktrees/<name>` entry belongs to, verified both ways, or None."""

    if _real_dir(entry) != entry or entry.parent != common / "worktrees":
        return None
    value = _read_pointer(entry / "gitdir")
    if value is None:
        return None
    dotgit = Path(value)
    if not dotgit.is_absolute():
        dotgit = entry / dotgit
    if dotgit.name.lower() != ".git":
        return None
    checkout = _real_dir(dotgit.parent)
    if checkout is None or _linked_gitdir(checkout) != entry:
        return None
    return checkout


def _verified_main(common: Path, linked: bool) -> Path | None:
    """Map a linked checkout to the main checkout only if its metadata points back to the same repository."""

    if not linked or common.name.lower() != ".git":
        return None
    main = _real_dir(common.parent)
    if main is None or _common_dir(main) != (common, False):
        return None
    return main


def repository_checkouts(root: Path) -> list[Path]:
    """Every checkout of the repository whose checkout root is `root` (resolved), `root` included.

    Returns [] when `root` isn't the root of a git checkout or its metadata doesn't check out.
    """

    root = _real_dir(root)
    if root is None:
        return []
    found = _common_dir(root)
    if found is None:
        return []
    common, linked = found
    checkouts = [root]
    main = _verified_main(common, linked)
    if main is not None:
        checkouts.append(main)
    worktrees = common / "worktrees"
    if _real_dir(worktrees) == worktrees:
        try:
            entries = sorted(worktrees.iterdir())
        except OSError:
            entries = []
        for entry in entries:
            checkout = _registered_checkout(common, entry)
            if checkout is not None and checkout not in checkouts:
                checkouts.append(checkout)
    return checkouts



def main_checkout(folder: Path) -> Path | None:
    """The main checkout of the git repository holding `folder` (resolved), or None outside git.

    A linked worktree maps to its repository's main checkout, as Claude Code's per-repository
    folders do. Metadata that doesn't check out maps to the checkout root itself.
    """

    start = _real_dir(folder)
    if start is None:
        return None
    for candidate in (start, *start.parents):
        try:
            if not os.path.lexists(candidate / ".git"):
                continue
        except OSError:
            return None
        found = _common_dir(candidate)
        if found is None:
            return candidate
        return _verified_main(*found) or candidate
    return None
