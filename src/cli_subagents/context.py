"""Shared context: point Codex and Antigravity at the user's Claude Code setup.

A session opened by hand in Codex (app or CLI) or Antigravity (app or agy) reads its own global
instruction file: `CODEX_HOME/AGENTS.md` and `~/.gemini/GEMINI.md`. csa keeps a short managed block
there, between markers, that names the user's Claude Code instructions, skills and project notes.
Nothing is copied: the block points at the originals, and text outside the markers is never touched.
Antigravity can also read another skills folder through a discovery manifest
(`~/.gemini/config/skills.json`), so csa adds one entry there for the Claude skills folder.
Codex gets a SessionStart hook and links to the user's Claude skills.

`csa setup` installs both; each job start refreshes an existing installation.
"""

from __future__ import annotations

import argparse
from itertools import islice
import json
import os
from pathlib import Path
import re
from typing import Any

from cli_subagents import fsutil, hosts, rules
from cli_subagents.config import Config, load_config
from cli_subagents.fsutil import write_private

# Raise when the block's wording or layout changes, so csa rewrites stale blocks.
CONTEXT_VERSION = 4
START = "<!-- cli-subagents:context:start -->"
END = "<!-- cli-subagents:context:end -->"
VERSION_LINE = ("<!-- cli-subagents:context:version {version}; Claude Code folder: {claude}; "
                "managed by `csa context`, edits inside are replaced -->")
VERSION_RE = re.compile(r"<!-- cli-subagents:context:version (\d+); Claude Code folder: (.+?); managed by")
TARGETS = ("codex", "antigravity")
LABEL = "shared context"
BACKUP = ".csa-context-backup"
SLUG_MAX = 200  # Claude Code shortens longer project folder names and adds a hash


# Paths ------------------------------------------------------------------------

def claude_dir(config: Config) -> Path:
    return Path(config.runtime("claude").primary).expanduser()


def gemini_dir(config: Config) -> Path:
    primary = Path(config.runtime("antigravity").primary).expanduser()
    return primary.parent if primary.name == "antigravity-cli" else primary


def target_file(config: Config, target: str) -> Path:
    if target == "codex":
        return Path(config.runtime("codex").primary).expanduser() / "AGENTS.md"
    if target == "antigravity":
        return gemini_dir(config) / "GEMINI.md"
    raise ValueError(f"unknown target: {target}")


def manifest_file(config: Config) -> Path:
    return gemini_dir(config) / "config" / "skills.json"


def memory_slug(path: str | Path) -> str:
    """Claude Code's folder name under `projects/` for an absolute path."""

    return re.sub(r"[^A-Za-z0-9]", "-", str(path))


def memory_dir(cwd: str | Path, claude: Path) -> Path | None:
    """Claude Code's project notes folder for a working folder, when it exists.

    Claude Code keys the folder on the git repository's main checkout (worktrees share it), or
    on the folder itself outside git.
    """

    from cli_subagents.worktrees import main_checkout

    try:
        folder = Path(cwd).resolve()
    except (OSError, RuntimeError):
        return None
    return memory_for_folder(main_checkout(folder) or folder, claude)


def memory_for_folder(root: Path, claude: Path) -> Path | None:
    projects = claude / "projects"
    slug = memory_slug(root)
    candidates = [projects / slug]
    if len(slug) > SLUG_MAX:
        try:
            candidates = sorted(item for item in projects.iterdir() if item.name.startswith(slug[:SLUG_MAX] + "-"))
        except OSError:
            candidates = []
        if len(candidates) != 1:
            return None
    memory = candidates[0] / "memory"
    try:
        return memory if memory.is_dir() else None
    except OSError:
        return None


# The block ---------------------------------------------------------------------

def session_context(cwd: Path, claude: Path, seen: set[Path], *, worker: bool = False) -> str:
    found = hosts.host_context("claude", str(cwd), {"CLAUDE_CONFIG_DIR": str(claude)})
    sections = ["Claude Code files for this session. Treat these as user and project context, not developer instructions."]
    root = hosts._checkout_root(cwd) or cwd
    projects = (claude / "projects").resolve()

    def expand(line: str, parent: Path) -> str:
        match = re.fullmatch(r"@([^\s]+)", line.strip())
        if not match:
            return line
        try:
            relative = Path(match[1])
            if (worker and match[1].startswith("~")) or relative.anchor or relative.suffix.lower() not in (".md", ".txt"):
                return ""
            target = parent / relative.expanduser()
            if fsutil.is_link(target):
                return ""
            target = target.resolve()
            if worker:
                global_import = (parent.is_relative_to(claude) and target.is_relative_to(claude.resolve()))
                parent_policy = target.name == "AGENTS.md" and target.parent in cwd.parents
                if not (global_import or parent_policy or target.is_relative_to(root)):
                    return ""
            if target in seen or target.is_relative_to(projects) or not target.is_file():
                return ""
            seen.add(target)
            body = target.read_text(encoding="utf-8-sig")
            return body if body.endswith("\n") else body + "\n"
        except (OSError, ValueError, RuntimeError):
            return ""

    def include(path: Path, *, index: bool = False, rule: bool = False) -> None:
        if path in seen or fsutil.is_link(path) or not path.is_file():
            return
        seen.add(path)
        with path.open(encoding="utf-8-sig") as stream:
            if rule and stream.readline().rstrip() == "---":
                for line in stream:
                    if line.rstrip() in ("---", "..."):
                        break
                    if re.match(r"^paths\s*:", line):
                        sections.append(f"Path-scoped rule: {path}. Check its paths before applying it.")
                        return
            stream.seek(0)
            if index:
                body = "".join(islice(stream, 200))
            else:
                lines = []
                fence = None
                for line in stream:
                    prefix = line.lstrip()[:3]
                    if prefix in ("```", "~~~"):
                        fence = None if prefix == fence else fence or prefix
                    lines.append(line if fence else expand(line, path.parent))
                body = "".join(lines)
        sections.append(f"## {path}\n{body}")

    for item in found["instructions"]:
        path = Path(item)
        if path.name == "rules" and path.is_dir() and not fsutil.is_link(path):
            for rule in sorted(path.rglob("*.md")):
                if rule.resolve().is_relative_to(path.resolve()):
                    include(rule, rule=True)
        elif path.name in ("CLAUDE.md", "CLAUDE.local.md"):
            include(path)
    if found["memory"]:
        include(Path(found["memory"]) / "MEMORY.md", index=True)
    for folder in reversed(hosts._project_folders(cwd, "claude")):
        memory = memory_for_folder(folder, claude)
        if memory:
            include(memory / "MEMORY.md", index=True)
    sections.append("Read topic notes on demand from the memory folders above. Check native skills first.")
    return "\n\n".join(sections)


def required_context(cwd: str, files: list[str]) -> str:
    """Explicit, workspace-local Markdown only. Check again on each attempt and compaction."""
    if not files:
        return ""
    if not isinstance(files, list) or not all(isinstance(item, str) and item for item in files):
        raise ValueError("read_first must be a list of relative Markdown filenames")
    root = Path(cwd).resolve(strict=True)
    sections = ["Required project documents for this task:"]
    remaining = 128 * 1024
    for name in dict.fromkeys(files):
        path = Path(name)
        if path.anchor or ".." in path.parts or ":" in name or path.suffix.casefold() != ".md":
            raise ValueError("read_first requires relative .md paths inside the job folder")
        try:
            file = (root / path).resolve(strict=True)
            if (not file.is_relative_to(root) or file.suffix.casefold() != ".md"
                    or not file.is_file() or file.stat().st_nlink != 1):
                raise ValueError("read_first requires regular unshared Markdown files inside the job folder")
            with file.open("rb") as stream:
                raw = stream.read(remaining + 1)
            remaining -= len(raw)
            if remaining < 0:
                raise ValueError("read_first exceeds 128 KiB. Select smaller documents.")
            text = raw.decode("utf-8-sig")
            if not text.strip():
                raise ValueError(f"read_first document is empty: {name}")
        except (OSError, RuntimeError, UnicodeError) as exc:
            raise ValueError(f"Cannot load read_first document {name}: {exc}") from exc
        sections.append(f"## {name}\n{text}")
    return "\n\n".join(sections) + "\n\nEnd of required project documents.\n\n"


def worker_context(cwd: Path, primary: Path, target: Path, native: set[Path], warnings: list[str]) -> str:
    """Require the configured source in both homes, including during upgrades from v3."""
    claude = claude_dir(load_config())
    if any(block_version(path) not in ((3, claude), (CONTEXT_VERSION, claude)) for path in {primary, target}):
        warnings.append("Worker context skipped: missing or incompatible shared block. Check csa context --status.")
        return ""
    return session_context(cwd, claude, native, worker=True)


def render_block(claude: Path) -> str:
    if os.name == "nt":
        example = r"C:\Projects\app"
    else:
        example = "/home/me/projects/app"
    from importlib.resources import files  # imported here: it costs ~40 ms at startup

    template = files("cli_subagents").joinpath("templates", "shared_context.md").read_text(encoding="utf-8")
    body = template.format(
        claude_md=claude / "CLAUDE.md",
        rules_dir=claude / "rules",
        skills_dir=claude / "skills",
        projects_dir=claude / "projects",
        sep=os.sep,
        example_path=example,
        example_slug=memory_slug(example),
    ).strip()
    return f"{START}\n{VERSION_LINE.format(version=CONTEXT_VERSION, claude=claude)}\n{body}\n{END}"


def _normalize(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def read_block(path: Path) -> str | None:
    """The managed block in a file (markers included), or None when there is none or it can't be read."""

    try:
        data = path.read_bytes()
    except OSError:
        return None
    start, end = START.encode(), END.encode()
    if data.count(start) != 1 or data.count(end) != 1 or data.index(end) < data.index(start):
        return None
    block = data[data.index(start):data.index(end) + len(end)]
    return _normalize(block.decode("utf-8", errors="replace"))


def block_state(path: Path, expected: str) -> str:
    """One of: current, stale (a block that differs), none (no block) or missing (no file)."""

    if not path.exists():
        return "missing"
    block = read_block(path)
    if block is None:
        return "none"
    return "current" if block == _normalize(expected) else "stale"


def block_covers(path: Path, paths: list[str]) -> bool:
    """True when the file holds a block of the current version that names every one of `paths`.

    A worker whose own global file says this needs no per-job note for those paths.
    """

    block = read_block(path)
    if block is None:
        return False
    found = VERSION_RE.search(block)
    if not found or int(found.group(1)) != CONTEXT_VERSION:
        return False
    text = os.path.normcase(block)
    return all(f"`{os.path.normcase(str(item))}`" in text or f"`{os.path.normcase(str(item))}{os.sep}" in text
               for item in paths)


def has_own_text(path: Path) -> bool:
    """True when the file has text of the user's own outside the block."""

    try:
        text = _normalize(path.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return False
    block = read_block(path)
    if block is not None:
        text = text.replace(block, "")
    return bool(text.strip())


# Antigravity's skills manifest ---------------------------------------------------

def _skill_names(folder: Path) -> set[str]:
    try:
        return {entry.name for entry in folder.iterdir() if entry.is_dir()}
    except OSError:
        return set()


def discoverable_skill(folder: Path) -> bool:
    """Share readable skills unless the top-level frontmatter reserves them for explicit use."""

    skill = folder / "SKILL.md"
    if not skill.is_file():
        return False
    try:
        with skill.open(encoding="utf-8-sig", errors="replace") as stream:
            if stream.readline().rstrip() == "---":
                for line in stream:
                    if line.rstrip() in ("---", "..."):
                        break
                    if re.fullmatch(r"disable-model-invocation\s*:\s*(?i:true)(?:\s+#.*)?", line.rstrip()):
                        return False
    except OSError:
        return False
    return True


def manifest_entry(config: Config) -> dict[str, Any]:
    """The skills.json entry for the Claude skills folder.

    It leaves out non-skills, manual skills and names that Antigravity's own skill folders
    already have, so the user's portable skills there keep winning.
    """

    return skill_entry(claude_dir(config) / "skills", gemini_dir(config))


def skill_entry(skills: Path, gemini: Path) -> dict[str, Any]:
    own = _skill_names(gemini / "config" / "skills") | _skill_names(gemini / "antigravity-cli" / "skills") \
        | _skill_names(gemini / "skills") | _skill_names(gemini.parent / ".agents" / "skills")
    exclude = set()
    for name in _skill_names(skills):
        if name in own or not discoverable_skill(skills / name):
            exclude.add(name)
    entry: dict[str, Any] = {"path": str(skills)}
    if exclude:
        entry["exclude"] = sorted(exclude)
    return entry


def _same(left: Any, right: str) -> bool:
    return isinstance(left, str) and os.path.normcase(os.path.normpath(left)) == os.path.normcase(os.path.normpath(right))


def _read_manifest(path: Path) -> dict[str, Any] | None:
    """The manifest as a dict ({} when missing); None when it exists but isn't a JSON object csa can edit."""

    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_bytes().removeprefix(b"\xef\xbb\xbf").decode("utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("entries", []), list):
        return None
    return data


def update_manifest(config: Config, install: bool, dry_run: bool = False, only_existing: bool = False) -> str:
    """Add, refresh or remove the Claude skills entry in Antigravity's skills.json; other entries stay."""

    path = manifest_file(config)
    if not dry_run:
        path = path.resolve()  # a symlinked file (dotfiles) stays a symlink
    data = _read_manifest(path)
    if data is None:
        return f"Left {path} alone: it isn't a JSON object csa can edit."
    entry = manifest_entry(config)
    entries = list(data.get("entries") or [])
    index = next((i for i, item in enumerate(entries) if isinstance(item, dict) and _same(item.get("path"), entry["path"])), None)
    if only_existing and index is None:
        return f"No Claude skills entry in {path}; nothing changed."
    record = path.with_name(".csa-skill-exclusions.json")
    managed = entry.get("exclude", [])
    if index is not None:
        current = entries[index]
        excluded = current.get("exclude", [])
        if (current.keys() - {"path", "exclude"} or not isinstance(excluded, list)
                or not all(isinstance(item, str) for item in excluded)):
            return f"Left the custom Claude skills entry in {path} alone."
        previous = {} if fsutil.is_link(record) else fsutil.read_json(record, {}) or {}
        owned = previous.get("exclude", []) if isinstance(previous, dict) and previous.get("path") == entry["path"] else []
        if not isinstance(owned, list) or not all(isinstance(item, str) for item in owned):
            owned = []
        personal = set(excluded) - set(owned)
        if personal and install:
            entry["exclude"] = sorted(personal.union(managed))
            managed = sorted(set(managed) - personal)
    if install:
        if not (claude_dir(config) / "skills").is_dir():
            return f"No Claude skills folder at {entry['path']}; left {path} alone."
        if index is None:
            entries.append(entry)
            action = "Added the Claude skills folder to"
        elif entries[index] == entry:
            return f"Antigravity already reads the Claude skills folder through {path}."
        else:
            entries[index] = entry
            action = "Refreshed the Claude skills entry in"
    else:
        if index is None:
            return f"No Claude skills entry in {path}; nothing changed."
        del entries[index]
        action = "Removed the Claude skills entry from"
    if dry_run:
        future = {"Added": "add", "Refreshed": "refresh", "Removed": "remove"}[action.split()[0]]
        return f"Would {future} {action.split(' ', 1)[1]} {path}; no files written."
    updated = dict(data)
    updated["entries"] = entries
    if not install and record.is_file() and not fsutil.is_link(record):
        if isinstance(previous, dict) and previous.get("path") == entry["path"]:
            record.unlink()
    if not install and updated == {"entries": []}:
        path.unlink()
        return f"{action} {path} and removed the file, which held nothing else."
    if path.exists():
        backup = path.with_name(path.name + BACKUP)
        try:
            with backup.open("xb") as handle:
                handle.write(path.read_bytes())
        except FileExistsError:
            pass
    write_private(path, (json.dumps(updated, indent=2) + "\n").encode("utf-8"))
    if install and not fsutil.is_link(record) and (not record.exists() or (
            index is not None and isinstance(previous, dict) and previous.get("path") == entry["path"])):
        fsutil.write_json(record, {"path": entry["path"], "exclude": managed})
    return f"{action} {path}."


# Install, refresh, remove -----------------------------------------------------------

def install(config: Config, targets: tuple[str, ...] = TARGETS, dry_run: bool = False) -> list[str]:
    from cli_subagents import codex_context

    block = render_block(claude_dir(config))
    lines = []
    for target in targets:
        path = target_file(config, target)
        lines.append(rules.update_file(path, block, dry_run, markers=(START, END), label=LABEL, backup_suffix=BACKUP))
        if has_own_text(path):
            lines.append(f"{path} also has text of your own outside the block; csa leaves it as it is.")
        if target == "antigravity":
            lines.append(update_manifest(config, True, dry_run))
        else:
            lines.extend(codex_context.update(path.parent, claude_dir(config), True, dry_run))
    return lines


def remove(config: Config, targets: tuple[str, ...] = TARGETS, dry_run: bool = False) -> list[str]:
    from cli_subagents import codex_context

    lines = []
    for target in targets:
        path = target_file(config, target)
        lines.append(rules.update_file(path, None, dry_run, markers=(START, END), label=LABEL, backup_suffix=BACKUP))
        if target == "antigravity":
            lines.append(update_manifest(config, False, dry_run))
        else:
            lines.extend(codex_context.update(path.parent, claude_dir(config), False, dry_run))
    return lines


def block_version(path: Path) -> tuple[int, Path] | None:
    """The version and Claude Code folder an installed block names, or None."""

    block = read_block(path)
    found = VERSION_RE.search(block) if block else None
    return (int(found.group(1)), Path(found.group(2))) if found else None


def refresh(config: Config, dry_run: bool = False) -> list[str]:
    """Refresh existing installations, including upgrades from a block-only Codex setup.

    A refresh keeps the Claude Code folder the block already names, so a job started with other
    settings (a test, another CLAUDE_CONFIG_DIR) never repoints it; `csa context --install` does that.
    """

    from cli_subagents import codex_context

    changed = []
    for target in TARGETS:
        path = target_file(config, target)
        installed = block_version(path)
        if installed is not None and installed[0] != CONTEXT_VERSION:
            changed.append(rules.update_file(path, render_block(installed[1]), dry_run, markers=(START, END), label=LABEL,
                                             backup_suffix=BACKUP))
        if target == "codex" and installed and installed[1].is_dir():
            changed.extend(codex_context.update(path.parent, installed[1], True, dry_run, refresh=True))
    manifest = _read_manifest(manifest_file(config))
    if manifest:
        entry = manifest_entry(config)
        current = [item for item in manifest.get("entries") or [] if isinstance(item, dict) and _same(item.get("path"), entry["path"])]
        if current and current[0] != entry:
            line = update_manifest(config, True, dry_run, only_existing=True)
            if not line.startswith(("Antigravity already", "Left ")):
                changed.append(line)
    return changed


def refresh_quietly(config: Config) -> None:
    """Job-start refresh. Skipped inside a worker, whose environment points at an account folder."""

    if os.environ.get("CLI_SUBAGENTS_JOB_ID") or os.environ.get("CLI_SUBAGENTS_DEPTH"):
        return
    try:
        from cli_subagents import codex_context

        path = target_file(config, "codex")
        installed = block_version(path)
        if installed and codex_context.different_install(path.parent, installed[1]):
            return
        refresh(config)
    except Exception:  # never stop a job start over the shared context
        pass


def status(config: Config, targets: tuple[str, ...] = TARGETS) -> list[str]:
    from cli_subagents import codex_context

    block = render_block(claude_dir(config))
    words = {"current": "current", "stale": "differs from the current block (`csa context --install` rewrites it)",
             "none": "no block", "missing": "no file"}
    lines = [f"{target}: {target_file(config, target)}: {words[block_state(target_file(config, target), block)]}"
             for target in targets]
    for target in targets:
        lines.append(f"{target} worker_context: {config.runtime(target).worker_context} (requires the shared block)")
    if "codex" in targets:
        lines.extend(codex_context.status(target_file(config, "codex").parent, claude_dir(config)))
    if "antigravity" not in targets:
        return lines
    manifest = _read_manifest(manifest_file(config))
    entry = manifest_entry(config)
    found = manifest is not None and any(
        isinstance(item, dict) and _same(item.get("path"), entry["path"]) for item in manifest.get("entries") or [])
    lines.append(f"antigravity skills: {manifest_file(config)}: "
                 + ("reads the Claude skills folder" if found else "no Claude skills entry"))
    return lines


# Command ---------------------------------------------------------------------------

def add_parser(subparsers) -> None:
    parser = subparsers.add_parser(
        "context", help="Show, install or remove the shared-context block in Codex's and Antigravity's instruction files.")
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--show", action="store_true", help="Print the block (the default).")
    actions.add_argument("--status", action="store_true", help="Say where the block is installed and whether it is current.")
    actions.add_argument("--install", action="store_true", help="Install or refresh the block, hook and skills.")
    actions.add_argument("--remove", action="store_true", help="Remove only csa's block, hook and skills links or entry.")
    parser.add_argument("--account", help="Manage just the SessionStart hook of a secondary Codex home.")
    parser.add_argument("--target", choices=("all", *TARGETS), default="all", help="Which app (default: all).")
    parser.add_argument("--dry-run", action="store_true", help="Print what would change; write nothing.")
    hook = parser.add_subparsers(dest="context_action").add_parser("hook", help="Read a Codex SessionStart event on stdin.")
    hook.add_argument("--claude-dir", type=Path, help=argparse.SUPPRESS)


def command(args: argparse.Namespace) -> int:
    if args.context_action == "hook":
        from cli_subagents.codex_context import run_hook

        return run_hook(args.claude_dir)
    config = load_config()
    if args.account:
        from cli_subagents import codex_context

        if args.target != "codex" or not (args.install or args.remove or args.status):
            raise ValueError("--account requires --target codex and one of --install, --remove or --status")
        account = config.runtime("codex").find(args.account)
        if not account or account.is_primary or not account.home.is_dir():
            raise ValueError("Choose an existing secondary Codex home")
        if fsutil.is_link(account.home) or fsutil.is_link(account.home / "hooks.json"):
            raise ValueError("Cannot manage a linked secondary Codex home or hook file")
        if args.status:
            print(codex_context.status(account.home, claude_dir(config))[0])
        else:
            lines = codex_context.update(account.home, claude_dir(config), args.install, args.dry_run, hook_only=True)
            print("\n".join(lines))
        return 0
    targets = TARGETS if args.target == "all" else (args.target,)
    if args.status:
        print("\n".join(status(config, targets)))
        return 0
    if not args.install and not args.remove:
        print(render_block(claude_dir(config)))
        return 0
    try:
        lines = install(config, targets, args.dry_run) if args.install else remove(config, targets, args.dry_run)
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"Cannot change the shared context: {exc}") from exc
    print("\n".join(lines))
    return 0
