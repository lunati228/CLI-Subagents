"""`csa scratch`: a throwaway copy of a checkout, for work that must not touch the original yet.

A copy is a detached git worktree at the checkout's HEAD, plus its uncommitted and untracked files.
Each state (the start, the copy now, the checkout now) is a git tree written through a temporary
index, so the user's own index, stash and branches are never used. The start tree and the last landed
one are kept as refs that belong to the worktree and go with it.

csa's own record of a copy, in its state folder, says where the copy came from. git runs with the
folders from that record, never with a `.git` file from the copy, which a worker could have changed.

How to use it: docs/scratch.md.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Collection, Iterable, Iterator
import contextlib
from dataclasses import asdict, dataclass, field
import hashlib
import os
from pathlib import Path, PurePosixPath
import shutil
import stat
import subprocess
import sys
import tempfile
from typing import Any

from cli_subagents.config import NAME_RE, config_path, load_config, state_dir
from cli_subagents.fsutil import (
    file_lock, find_program, is_link, make_dir_link, no_window_kwargs, read_json, remove_link, same_path, write_json,
)
from cli_subagents.worktrees import _linked_gitdir, main_checkout

START_REF, LANDED_REF = "refs/worktree/csa-start", "refs/worktree/csa-landed"
SUBMODULE, LINK, PLAIN, PROGRAM = "160000", "120000", "100644", "100755"
SHOWN = 20
Entry = tuple[str, str] | None  # (mode, blob) of one path in a tree; None: the tree doesn't have it


class ScratchError(ValueError):
    """The command was refused or failed; the message says what to do."""


# git -------------------------------------------------------------------------


@dataclass
class Checkout:
    """A folder with files and the git directory that belongs to it."""

    root: Path
    gitdir: Path

    def git(self, *args: str, index: Path | None = None, stdin: bytes = b"", check: bool = True) -> bytes:
        return _git(f"--git-dir={self.gitdir}", f"--work-tree={self.root}", *args,
                    cwd=self.root, index=index, stdin=stdin, check=check)

    def setting(self, name: str) -> bool:
        return self.git("config", "--type=bool", "--default=true", "--get", name).strip() == b"true"


def _git(*args: str, cwd: Path, index: Path | None = None, stdin: bytes = b"", check: bool = True) -> bytes:
    program = find_program("git")
    if program is None:
        raise ScratchError("csa scratch needs git on PATH")
    # A git hook or an agent's shell may point these at another repository or index.
    env = {key: value for key, value in os.environ.items()
           if not key.startswith("GIT_") or key.startswith(("GIT_CONFIG_", "GIT_SSH", "GIT_TRACE"))}
    env.update(LC_ALL="C", GIT_TERMINAL_PROMPT="0")
    if index is not None:
        env["GIT_INDEX_FILE"] = str(index)
    # No hooks: a copy is exactly the files of the checkout, and landing writes exactly the changes.
    options = ["-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", "-c", "core.safecrlf=false",
               "-c", "advice.addEmbeddedRepo=false"]
    if os.name == "nt":
        options += ["-c", "core.longpaths=true"]
    done = subprocess.run([program, *options, *args], cwd=cwd, env=env, input=stdin, capture_output=True, **no_window_kwargs())
    if done.returncode and check:
        said = done.stderr.decode("utf-8", "replace").strip() or f"exit code {done.returncode}"
        raise ScratchError(f"git {next(arg for arg in args if not arg.startswith('-'))} failed: {said}")
    return done.stdout if not done.returncode else b""


def _names(output: bytes) -> list[str]:
    return [os.fsdecode(name) for name in output.split(b"\0") if name]


def _nul(names: Iterable[str]) -> bytes:
    return b"".join(os.fsencode(name) + b"\0" for name in names)


def _nested(checkout: Checkout, skip: Collection[str]) -> list[str]:
    """Untracked git repositories inside the checkout. git can't put their files into a tree of this one."""

    listed = checkout.git("ls-files", "--others", "--exclude-standard", "-z", "--", ".", *_without(skip))
    return [name.rstrip("/") for name in _names(listed) if name.endswith("/")]


def _without(paths: Iterable[str]) -> list[str]:
    return [f":(top,exclude,literal){path}" for path in paths]


def _tree(checkout: Checkout, *, skip: Collection[str] = (), also: Collection[str] = (),
          base: str | None = None) -> tuple[str, list[str]]:
    """(tree of all tracked and untracked files as they are now, nested repositories left out).

    `also`: paths that count even when they are ignored. `base`: a tree whose files count as long as
    they exist, also when they were taken out of the index and are ignored by now.
    """

    nested = _nested(checkout, skip)
    with tempfile.TemporaryDirectory(prefix="csa-scratch-") as folder:
        index = Path(folder) / "index"
        if (checkout.gitdir / "index").exists():
            # With its time: git takes a file changed right after the index was written for unchanged otherwise.
            shutil.copy2(checkout.gitdir / "index", index)
        else:
            checkout.git("read-tree", "HEAD", index=index)
        # Someone may have added a linked folder to the index. Its files are never part of the tree.
        if staged := checkout.git("ls-files", "-z", "--", *(f":(top,literal){path}" for path in skip), index=index) if skip else b"":
            checkout.git("update-index", "--force-remove", "-z", "--stdin", index=index, stdin=staged)
        # git refuses to be told to leave out a path that it ignores already.
        named = [path for path in skip if not checkout.git("check-ignore", "--no-index", "--", path, check=False)]
        checkout.git("add", "--all", "--", ".", *_without([*named, *nested]), index=index)
        tree = _text(checkout.git("write-tree", index=index))
        extra = list(also)
        if base is not None:
            changed = _diff(checkout, base, tree)
            added = {path.lower(): path for path, (old, _) in changed.items() if old is None}
            extra += [path for path, (_, new) in changed.items() if new is None
                      and not _same_file(checkout.root, path, added.get(path.lower()))]
        extra = [path for path in extra if ((checkout.root / path).is_symlink() or (checkout.root / path).is_file())
                 and not _behind_link(checkout.root, path)]
        if extra:
            checkout.git("update-index", "--add", "--replace", "-z", "--stdin", index=index, stdin=_nul(extra))
            tree = _text(checkout.git("write-tree", index=index))
    return tree, nested


def _same_file(root: Path, old: str, new: str | None) -> bool:
    """Whether a file was only renamed to another case: Windows then still finds it under the old name."""

    try:
        return new is not None and os.path.samefile(root / old, root / new)
    except OSError:
        return False


def _text(output: bytes) -> str:
    return output.decode("utf-8", "replace").strip()


def _diff(checkout: Checkout, old: str, new: str) -> dict[str, tuple[Entry, Entry]]:
    """Every path that differs between two trees: (its entry in the old one, in the new one)."""

    fields = checkout.git("diff-tree", "-r", "-z", "--raw", "--no-renames", "--no-abbrev", old, new).split(b"\0")
    found = {}
    for head, path in zip(fields[::2], fields[1::2]):
        old_mode, new_mode, old_blob, new_blob, status = head.decode("ascii").lstrip(":").split()
        found[os.fsdecode(path)] = (None if status == "A" else (old_mode, old_blob),
                                    None if status == "D" else (new_mode, new_blob))
    return found


# Records ---------------------------------------------------------------------


@dataclass
class Copy:
    """What csa knows about a copy it made."""

    folder: str
    gitdir: str  # the copy's own, <repository>/worktrees/<id>
    source: str  # the checkout it was made from
    source_gitdir: str
    start: str  # tree of the source when the copy was made
    landed: str | None = None  # tree of the copy when it was landed last
    links: list[str] = field(default_factory=list)
    state: str = "making"  # "making", "ready" or "removing": an interrupted command leaves the first or the last

    @property
    def checkout(self) -> Checkout:
        return Checkout(Path(self.folder), Path(self.gitdir))

    @property
    def origin(self) -> Checkout:
        return Checkout(Path(self.source), Path(self.source_gitdir))

    def save(self, **values: Any) -> None:
        for name, value in values.items():
            setattr(self, name, value)
        write_json(_record(Path(self.folder)), asdict(self))


def _state(path: Path, suffix: str) -> Path:
    key = hashlib.sha256(os.path.normcase(str(path)).encode("utf-8", "surrogatepass")).hexdigest()[:32]
    return state_dir() / "scratch" / (key + suffix)


def _record(folder: Path) -> Path:
    return _state(folder, ".json")


def _load(folder: Path) -> Copy | None:
    data = read_json(_record(folder))
    try:
        return Copy(**data) if isinstance(data, dict) else None
    except TypeError:
        return None


def _find(path: str, *, unfinished: bool = False) -> Copy:
    """The copy at `path`. Refuses every folder csa didn't make, or that is something else by now."""

    folder = Path(path).expanduser().resolve()
    copy = _load(folder)
    if copy is None:
        raise ScratchError(f"csa didn't make {folder}, so it doesn't touch it. "
                           "Name the folder that csa scratch make printed.")
    if os.path.lexists(folder):
        pointer = _linked_gitdir(folder)
        same = pointer is not None and same_path(pointer, copy.gitdir)
        if copy.state == "ready":  # git can give another worktree the same name later, but not csa's ref
            same = same and _text(copy.checkout.git("rev-parse", "--verify", "--quiet", START_REF, check=False)) == copy.start
        elif not os.path.lexists(folder / ".git"):  # half removed
            same = Path(copy.gitdir).is_dir()
        if not same:
            raise ScratchError(f"{folder} isn't the copy csa made there any more, so csa doesn't touch it.")
    elif not unfinished:
        raise ScratchError(f"{folder} is gone. csa scratch remove clears what is left of it.")
    if copy.state != "ready" and not unfinished:
        raise ScratchError(f"{folder} isn't complete (csa scratch was interrupted there). Remove it with "
                           "csa scratch remove, then make a new one.")
    return copy


# Paths -----------------------------------------------------------------------


def _parents(path: str) -> list[str]:
    """The folders above a path inside the checkout, outermost first."""

    return [str(parent) for parent in reversed(PurePosixPath(path).parents) if str(parent) != "."]


def _behind_link(root: Path, path: str) -> bool:
    return any(is_link(root / parent) for parent in _parents(path))


def _entries(folder: str) -> Iterator[os.DirEntry]:
    with os.scandir(folder) as found:
        yield from list(found)


def _walk(folder: str) -> Iterator[tuple[os.DirEntry, bool]]:
    """(entry, whether it is a link) for everything in a folder, contents before their folder, never through a link."""

    for entry in _entries(folder):
        link = is_link(Path(entry.path))
        if not link and entry.is_dir(follow_symlinks=False):
            yield from _walk(entry.path)
        yield entry, link


def _long(path: Path) -> str:
    """Windows opens paths over 260 characters, common under node_modules, only in this form."""

    text = str(path)
    return "\\\\?\\" + text if os.name == "nt" and not text.startswith("\\\\") else text


def _delete(folder: Path) -> None:
    """Delete a folder: links first, as links, then the rest. What a link points to is never touched."""

    top = _long(folder)
    if not os.path.lexists(top):
        return
    if is_link(Path(top)):
        raise ScratchError(f"{folder} is a link; csa made a folder there. It wasn't touched.")
    for entry, link in list(_walk(top)):
        if link:
            remove_link(Path(entry.path))
    for entry, link in _walk(top):
        if link:  # made meanwhile, by something that still runs there
            remove_link(Path(entry.path))
            continue
        _unlink(entry.path, folder=entry.is_dir(follow_symlinks=False))
    os.rmdir(top)


def _unlink(path: str, *, folder: bool = False) -> None:
    """Delete one file or empty folder, also a read-only one."""

    drop = os.rmdir if folder else os.unlink
    try:
        drop(path)
    except PermissionError:  # on Windows the entry itself is read-only, elsewhere the folder it is in
        os.chmod(path if os.name == "nt" else os.path.dirname(path), stat.S_IRWXU)
        drop(path)


def _listed(paths: Collection[str]) -> str:
    paths = sorted(paths)
    more = f"\n  and {len(paths) - SHOWN} more" if len(paths) > SHOWN else ""
    return "".join(f"\n  {path}" for path in paths[:SHOWN]) + more


def _note(text: str) -> None:
    print(f"csa: {text}", file=sys.stderr)


# make ------------------------------------------------------------------------


def _here() -> Checkout:
    cwd = Path.cwd()
    found = _git("rev-parse", "--show-toplevel", "--absolute-git-dir", cwd=cwd, check=False)
    found = os.fsdecode(found).splitlines()
    if len(found) != 2:
        raise ScratchError(f"{cwd} isn't inside a git checkout. Run this in the checkout you want a copy of.")
    return Checkout(Path(found[0]).resolve(), Path(found[1]).resolve())


def _destination(source: Checkout, name: str, folder: str | None) -> Path:
    if not NAME_RE.match(name) or name.endswith("."):
        raise ScratchError("the name may hold letters, digits, '.', '_' and '-', and starts with a letter or digit")
    if folder:
        target = Path(folder).expanduser()
    else:
        main = main_checkout(source.root) or source.root
        place = load_config(config_path()).scratch_folder
        if place is not None:  # {parent}: the folder the repository lies in, so work and private copies can stay apart
            place = Path(str(place).replace("{parent}", main.parent.name))
        target = (place or main.parent / ".worktrees") / f"{main.name}-{name}"
    target = Path(os.path.abspath(target)).resolve()
    if os.path.lexists(target):
        raise ScratchError(f"{target} exists already. Take another name, or remove it with csa scratch remove.")
    for parent in target.parents:
        if os.path.lexists(parent / ".git"):
            raise ScratchError(f"{target} would lie inside the git checkout {parent}. Name another folder with --folder, "
                               "or set folder under [scratch] in config.toml.")
    return target


def _links(source: Checkout, wanted: Iterable[str], known: Collection[str]) -> dict[str, Path]:
    """The folders to link, by their path in the checkout. Only ignored ones: everything else is copied."""

    links: dict[str, Path] = {}
    for item in wanted:
        path = PurePosixPath(item.replace("\\", "/") if os.name == "nt" else item)
        text = str(path)
        if path.is_absolute() or Path(item).is_absolute() or Path(item).drive or ".." in path.parts or text == ".":
            raise ScratchError(f"--link {item}: name a folder inside the checkout, relative to its top folder")
        if not (source.root / text).is_dir():
            raise ScratchError(f"--link {item}: there is no folder {source.root / text}")
        if _behind_link(source.root, text):
            raise ScratchError(f"--link {item}: a folder above it is a link itself; link that one")
        # git takes a symlink for a file, so "node_modules/" doesn't ignore one. It has no files to copy either way.
        if text not in known and not (source.root / text).is_symlink() and not any(
                source.git("check-ignore", "--no-index", "--", form, check=False) for form in (text, text + "/")):
            raise ScratchError(f"--link {item}: git doesn't ignore this folder, so its files are copied already. "
                               "Only ignored folders can be linked.")
        if text not in known and source.git("ls-files", "-z", "--", f":(top,literal){text}"):
            raise ScratchError(f"--link {item}: git tracks files in it, and the copy gets those as its own files")
        links[text] = (source.root / text).resolve()
    for path in links:
        if set(_parents(path)) & set(links):
            raise ScratchError(f"--link {path}: a folder above it is linked too, so it is there already")
    return links


def _known_links(checkout: Checkout) -> list[str]:
    """The links csa made in a checkout that is a copy itself."""

    made = _load(checkout.root)
    return made.links if made is not None and same_path(made.gitdir, checkout.gitdir) else []


def make(name: str, *, links: Iterable[str] = (), folder: str | None = None) -> Copy:
    source = _here()
    head = _text(source.git("rev-parse", "--verify", "--quiet", "HEAD^{commit}", check=False))
    if not head:
        raise ScratchError(f"{source.root} has no commit yet, so there is nothing to make a copy at.")
    target = _destination(source, name, folder)
    # A copy of a copy: the links csa made there aren't files of the checkout.
    known = _known_links(source)
    wanted = _links(source, links, known)
    start, nested = _tree(source, skip={*known, *wanted})
    source.git("worktree", "add", "--detach", "--no-checkout", str(target), head)
    gitdir = _linked_gitdir(target)
    if gitdir is None:
        raise ScratchError(f"git made {target}, but it isn't a worktree csa can read")
    copy = Copy(str(target), str(gitdir), str(source.root), str(source.gitdir), start)
    try:
        copy.save()
        checkout = copy.checkout
        checkout.git("update-ref", START_REF, start)  # keeps the start's files from git's cleanup
        checkout.git("read-tree", "--reset", "-u", start)
        for path, real in wanted.items():
            if _behind_link(target, path) or os.path.lexists(target / path):
                raise ScratchError(f"--link {path}: the copy has something else there")
            copy.save(links=[*copy.links, path])
            make_dir_link(real, target / path, allow_copy=False)
        copy.save(state="ready")
    except BaseException:
        with contextlib.suppress(OSError, ScratchError):
            _drop(copy)
        raise
    if nested:
        _note(f"not copied, because they are git repositories of their own:{_listed(nested)}")
    return copy


# diff and land ---------------------------------------------------------------


def _now(copy: Copy) -> tuple[str, list[str]]:
    return _tree(copy.checkout, skip=copy.links, base=copy.start)


def diff(copy: Copy) -> bytes:
    now, nested = _now(copy)
    if nested:
        _note(f"left out, because they are git repositories of their own:{_listed(nested)}")
    return copy.checkout.git("diff-tree", "-r", "-p", "-M", "--no-ext-diff", "--no-textconv", copy.start, now)


def _fold(checkout: Checkout) -> Callable[[str], str]:
    """Makes the names of one file equal: on Windows and mostly on macOS, names that differ only in case are the same file."""

    return str.lower if (checkout.gitdir / "head").exists() else str  # git's own file is called HEAD


def _in_the_way(root: Path, path: str, deleted: set[str], fold: Callable[[str], str]) -> bool:
    """Whether writing `path` would replace or go through something that landing doesn't delete itself."""

    for parent in _parents(path):
        place = root / parent
        if os.path.lexists(place) and (is_link(place) or not place.is_dir()) and fold(parent) not in deleted:
            return True
    place = root / path
    if place.is_symlink() or not place.is_dir():
        return False
    if is_link(place):  # a junction, which git takes for a folder
        return True
    top = _long(place)
    return any(link or not entry.is_dir(follow_symlinks=False) for entry, link in _walk(top)
               if fold(f"{path}/{os.path.relpath(entry.path, top)}".replace(os.sep, "/")) not in deleted)


def land(copy: Copy) -> tuple[list[str], list[str]]:
    """Apply what changed in the copy to the checkout it came from: (paths written, notes). All or nothing."""

    origin = copy.origin
    if not origin.root.is_dir() or not origin.gitdir.is_dir():
        raise ScratchError(f"the checkout this copy came from is gone: {origin.root}")
    lock = _state(origin.root, ".lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    with file_lock(lock, timeout=60):
        return _land(copy, origin)


def _land(copy: Copy, origin: Checkout) -> tuple[list[str], list[str]]:
    now, nested = _now(copy)
    if nested:
        raise ScratchError(f"nothing was landed: these are git repositories of their own, and csa can't land them. "
                           f"Move them away first:{_listed(nested)}")
    modes, symlinks = origin.setting("core.fileMode"), origin.setting("core.symlinks")

    def plain(entry: Entry) -> Entry:
        """An entry as this checkout can show it: without the executable bit or links where the system has none."""

        if entry is None or (entry[0] == PROGRAM and modes) or (entry[0] == LINK and symlinks):
            return entry
        return (PLAIN if entry[0] in (PROGRAM, LINK) else entry[0], entry[1])

    # Every state is compared with the copy as it is now, so a path missing from a comparison is the same there.
    # A file that was landed before may have either state in the checkout: landed, or taken back since.
    before = [_diff(origin, now, tree) for tree in (copy.start, copy.landed) if tree]
    changed = {path for tree in before for path in tree}
    ours = {path: tree[path][0] for tree in before for path in tree}
    if modules := {path for path in changed for tree in before if path in tree
                   and any(entry and entry[0] == SUBMODULE for entry in tree[path])}:
        raise ScratchError(f"nothing was landed: csa can't land a changed submodule:{_listed(modules)}")
    fold = _fold(origin)
    deleted = {fold(path) for path in changed if ours[path] is None}
    links = _known_links(origin)
    # A file renamed only in its case is one file there, so its new name isn't something in the way.
    recased = {path for path in changed if ours[path] is not None and fold(path) in deleted}

    def theirs(paths: Iterable[str]) -> dict[str, tuple[Entry, Entry]]:
        return _diff(origin, now, _tree(origin, skip=links, also=set(paths) - recased)[0])

    there = theirs(changed)
    todo, conflicts, notes = [], set(), []
    for path in sorted(changed):
        if path not in there:
            continue  # the checkout has this change already
        entry = there[path][1]
        if plain(entry) == plain(ours[path]):
            notes.append(f"the executable bit or link type of {path} wasn't landed: this checkout can't show it")
        elif plain(entry) not in [plain(tree[path][1]) for tree in before if path in tree]:
            if path in before[-1]:
                conflicts.add(path)
            else:  # landed before and the same in the copy since: the checkout went on from there
                notes.append(f"{path} was landed before and has changed in the checkout since; it stays as it is there")
        elif _in_the_way(origin.root, path, deleted, fold):
            conflicts.add(path)
        else:
            todo.append(path)
    if conflicts:
        raise ScratchError(f"nothing was landed: these files changed in {origin.root} since the copy was made, and in the "
                           f"copy too:{_listed(conflicts)}\nApply them by hand "
                           "(csa scratch diff shows the change), or commit the work in the copy on a branch and merge it.")
    try:
        for path in todo:
            if ours[path] is None:
                _unlink(_long(origin.root / path))
                for parent in reversed(_parents(path)):
                    try:
                        os.rmdir(origin.root / parent)
                    except OSError:
                        break  # not empty
        written = [path for path in todo if ours[path] is not None]
        if written:
            with tempfile.TemporaryDirectory(prefix="csa-scratch-") as folder:
                index = Path(folder) / "index"
                origin.git("read-tree", now, index=index)
                origin.git("checkout-index", "--force", "-z", "--stdin", index=index, stdin=_nul(written))
        left = theirs(todo) if todo else {}
        again = {fold(path) for path in recased}
        left = {path for path in todo if path in left and fold(path) not in again
                and plain(left[path][1]) != plain(ours[path])}
        problem = f"these files are not as they are in the copy:{_listed(left)}" if left else ""
    except (OSError, ScratchError) as exc:
        problem = str(exc)
    if problem:
        raise ScratchError(f"landing stopped partway in {origin.root}: {problem}\nClose what uses these files and run "
                           "the same command again; it goes on where it stopped.")
    copy.checkout.git("update-ref", LANDED_REF, now)
    copy.save(landed=now)
    return todo, notes


# remove ----------------------------------------------------------------------


def _unsaved(copy: Copy) -> list[str]:
    """What only the copy has: changed files that were neither landed nor are in a commit on a branch."""

    checkout = copy.checkout
    now, nested = _now(copy)
    unsaved = set(_diff(checkout, now, copy.start))
    if copy.landed:
        unsaved &= set(_diff(checkout, now, copy.landed))
    head = _text(checkout.git("rev-parse", "--verify", "--quiet", "HEAD^{commit}", check=False))
    if unsaved and head and checkout.git("for-each-ref", "--count=1", f"--contains={head}", "refs/heads", "refs/remotes"):
        unsaved &= set(_diff(checkout, now, f"{head}^{{tree}}"))
    return sorted(unsaved) + nested


def _drop(copy: Copy) -> None:
    """Delete the copy's folder, its entry in the repository and csa's record, then check that they are gone."""

    folder, gitdir = Path(copy.folder), Path(copy.gitdir)
    copy.save(state="removing")
    try:
        _delete(folder)
    except OSError as exc:
        raise ScratchError(f"{folder} isn't fully removed: {exc}. Something still uses it, a program or a shell in that "
                           "folder. Close it and run the same command again; no question is asked twice.") from None
    if gitdir.exists():
        common = gitdir.parent.parent
        _git(f"--git-dir={common}", "worktree", "remove", "--force", str(folder), cwd=common)
    if os.path.lexists(folder) or gitdir.exists():
        raise ScratchError(f"{folder if os.path.lexists(folder) else gitdir} is still there after removing it")
    _record(folder).unlink(missing_ok=True)


def remove(copy: Copy, *, discard: bool = False) -> None:
    folder = Path(copy.folder)
    here = Path.cwd().resolve()
    if same_path(here, folder) or any(same_path(parent, folder) for parent in here.parents):
        raise ScratchError(f"this shell is inside {folder}. Go to another folder first.")
    if (Path(copy.gitdir) / "locked").exists():
        raise ScratchError(f"{folder} is locked. Unlock it first: git worktree unlock {folder}")
    if copy.state == "ready" and folder.exists() and not discard:
        try:
            unsaved = _unsaved(copy)
        except (OSError, ScratchError) as exc:
            raise ScratchError(f"csa can't tell what changed in {folder}: {exc}\nIt wasn't removed. "
                               "--discard removes it anyway.") from None
        if unsaved:
            raise ScratchError(f"{folder} has changes that were neither landed nor committed on a branch:{_listed(unsaved)}\n"
                               "Land them (csa scratch land), commit them on a branch, or throw them away with --discard.")
    _drop(copy)


# Command ---------------------------------------------------------------------


def add_parser(subparsers: Any) -> None:
    parser = subparsers.add_parser("scratch", help="Make, compare, land and remove a throwaway copy of a checkout.")
    actions = parser.add_subparsers(dest="action", required=True)
    making = actions.add_parser("make", help="Copy the checkout you are in, uncommitted and untracked files included, "
                                "and print the copy's folder.")
    making.add_argument("name", help="A short name; it becomes part of the folder name.")
    making.add_argument("--link", action="append", default=[], metavar="FOLDER",
                        help="Link an ignored folder of the checkout, such as node_modules or .venv, into the copy "
                        "(repeatable).")
    making.add_argument("--folder", metavar="PATH", help="The copy's own folder, instead of the default place.")
    for name, text in (("diff", "Print what changed in a copy since it was made, as a patch."),
                       ("land", "Apply what changed in a copy to the checkout it came from, all or nothing."),
                       ("remove", "Remove a copy. Linked folders keep their files.")):
        action = actions.add_parser(name, help=text)
        action.add_argument("folder", help="The folder that csa scratch make printed.")
        if name == "remove":
            action.add_argument("--discard", action="store_true",
                                help="Also when it has changes that were neither landed nor committed on a branch.")


def command(args: argparse.Namespace) -> int:
    try:
        if args.action == "make":
            print(make(args.name, links=args.link, folder=args.folder).folder)
        elif args.action == "diff":
            patch = diff(_find(args.folder))
            if not patch:
                _note("nothing changed there since it was made")
            sys.stdout.flush()
            if hasattr(sys.stdout, "buffer"):  # as it is: text mode would change line ends on Windows
                sys.stdout.buffer.write(patch)
            else:
                sys.stdout.write(patch.decode("utf-8", "replace"))
        elif args.action == "land":
            copy = _find(args.folder)
            landed, notes = land(copy)
            for note in notes:
                _note(note)
            print(f"Landed in {copy.source}, not staged:{_listed(landed)}" if landed else
                  f"Nothing to land: {copy.source} has every change of the copy already.")
        else:
            copy = _find(args.folder, unfinished=True)
            remove(copy, discard=args.discard)
            print(f"Removed {copy.folder}")
    except OSError as exc:  # a locked or missing file, a lock another landing holds
        raise ScratchError(str(exc)) from exc
    return 0
