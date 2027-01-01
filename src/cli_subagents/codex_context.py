"""Claude Code context for Codex sessions and worker compaction."""

from __future__ import annotations

from contextlib import nullcontext
import json
import os
from pathlib import Path
import sys
import tomllib
from typing import Any

from cli_subagents import context, fsutil
from cli_subagents.config import default_primary, load_config, state_dir


HOOK_LABEL = "CLI Subagents: loading Claude Code context"
LINKS = ".csa-context-skills.json"


def _native_agents(cwd: Path, codex: Path) -> set[Path]:
    try:
        settings = tomllib.loads((codex / "config.toml").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        settings = {}
    markers = settings.get("project_root_markers", [".git"])
    folders = []
    for folder in (cwd, *cwd.parents):
        folders.append(folder)
        if any((folder / marker).exists() for marker in markers):
            break
    else:
        folders = [cwd]
    return {folder / "AGENTS.md" for folder in [codex, *folders]}


def run_hook(claude: Path | None) -> int:
    try:
        payload = json.load(getattr(sys.stdin, "buffer", sys.stdin))
        worker = os.environ.get("CLI_SUBAGENTS_JOB_ID") or os.environ.get("CLI_SUBAGENTS_DEPTH")
        if worker and payload.get("source") != "compact":
            return 0
        cwd = Path(payload["cwd"])
        if not cwd.is_absolute() or not cwd.is_dir():
            return 0
        body = ""
        if not worker or os.environ.get("CLI_SUBAGENTS_WORKER_CONTEXT") == "1":
            body = context.session_context(cwd, claude or context.claude_dir(load_config()),
                                           _native_agents(cwd.resolve(), default_primary("codex")), worker=bool(worker))
        if worker and os.environ.get("CLI_SUBAGENTS_READ_FIRST") == "1":
            from cli_subagents.jobs import read_spec
            spec = read_spec(worker)
            if Path(spec.cwd) == cwd:
                body += "\n\n" + context.required_context(spec.cwd, spec.read_first)
        if not worker:
            from cli_subagents import pins

            if pinned := pins.notice("codex", payload.get("session_id")):
                body = f"{pinned}\n\n{body}" if body else pinned
        if not body:
            return 0
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": body}}))
    except Exception:
        return 0
    return 0


def _hook_group(claude: Path) -> dict[str, Any]:
    from cli_subagents.hooks import shell_command

    shim = Path(__file__).resolve().with_name("hook_shim.py")
    command = shell_command([fsutil.python_executable(), "-I", str(shim), "context", "hook",
                             "--claude-dir", str(claude)])
    handler = {"type": "command", "command": command["command"], "statusMessage": HOOK_LABEL,
               "additionalContextLimit": 120000, "timeout": 10}
    if os.name == "nt":
        handler["commandWindows"] = command["command"]
    return {"matcher": "startup|resume|compact", "hooks": [handler]}


def _merge_hook(data: dict, expected: dict | None) -> dict | None:
    hooks = data.get("hooks", {})
    if not isinstance(hooks, dict) or not isinstance(hooks.get("SessionStart", []), list):
        raise ValueError("expected hooks.SessionStart to be a list")
    groups = hooks.get("SessionStart", [])
    updated = []
    for group in groups:
        if not isinstance(group, dict) or not isinstance(group.get("hooks"), list):
            raise ValueError("invalid SessionStart group")
        others = [item for item in group["hooks"]
                  if not isinstance(item, dict) or item.get("statusMessage") != HOOK_LABEL]
        if len(others) == len(group["hooks"]):
            updated.append(group)
        else:
            if others:
                updated.append({**group, "hooks": others})
            if expected:
                updated.append(expected)
                expected = None
    if expected:
        updated.append(expected)
    if groups == updated:
        return None
    result = {**hooks, "SessionStart": updated}
    if not updated:
        del result["SessionStart"]
    return {**data, "hooks": result}


def _owned_links(codex: Path) -> dict[str, str]:
    record = codex / LINKS
    if not record.exists():
        return {}
    links = fsutil.read_json(record)
    if not isinstance(links, dict) or not all(
        isinstance(target, str) and name not in ("", ".", "..") and Path(name).name == name
        for name, target in links.items()
    ):
        raise ValueError(f"invalid skills record in {record}")
    return {name: target for name, target in links.items()
            if fsutil.link_target(codex / "skills" / name) == target}


def _update_links(codex: Path, claude: Path, install: bool, dry_run: bool) -> str:
    record = codex / LINKS
    dest = codex / "skills"
    source = claude / "skills"
    owned = _owned_links(codex)
    wanted = {}
    if install and not source.is_dir():
        return f"No Claude skills folder at {source}; left {dest} alone."
    if install:
        for skill in source.iterdir():
            if (not skill.name.startswith(".") and context.discoverable_skill(skill)
                    and not (Path.home() / ".agents/skills" / skill.name / "SKILL.md").is_file()):
                if skill.name in owned or not os.path.lexists(dest / skill.name):
                    wanted[skill.name] = str(skill.absolute())
    if owned == wanted and (install or not record.exists()):
        return f"Codex skills in {dest} unchanged ({len(owned)} linked)."
    if dry_run:
        return f"Would update Claude skill links in {dest} ({len(wanted)} linked)."
    try:
        for name, target in list(owned.items()):
            if wanted.get(name) != target:
                fsutil.remove_link(dest / name)
                del owned[name]
        for name, target in wanted.items():
            if name not in owned:
                fsutil.make_dir_link(Path(target), dest / name, allow_copy=False)
                owned[name] = target
    finally:
        if owned:
            fsutil.write_json(record, owned)
        else:
            record.unlink(missing_ok=True)
    return f"Refreshed Claude skill links in {dest} ({len(owned)} linked)."


def different_install(codex: Path, claude: Path) -> bool:
    """A job run from a source checkout must not replace the installed hook command."""
    data = fsutil.read_json(codex / "hooks.json", {})
    expected = _hook_group(claude)["hooks"][0]
    for group in data.get("hooks", {}).get("SessionStart", []):
        for entry in group.get("hooks", []):
            if entry.get("statusMessage") == HOOK_LABEL:
                return any(entry.get(key) != expected.get(key) for key in ("command", "commandWindows"))
    return False


def update(codex: Path, claude: Path, install: bool, dry_run: bool, *, refresh: bool = False,
           hook_only: bool = False) -> list[str]:
    from cli_subagents.setup import _merge_json_file

    path = codex / "hooks.json"
    lines = []
    expected = _hook_group(claude) if install else None
    try:
        changed, backup = _merge_json_file(path, lambda data: _merge_hook(data, expected),
                                           dry_run=dry_run, backup_suffix=context.BACKUP)
        if changed:
            verb = "install" if install else "remove"
            action = f"Would {verb}" if dry_run else ("Installed" if install else "Removed")
            lines.append(f"{action} the Codex SessionStart hook in {path}." + (f" Backup: {backup}." if backup else ""))
            if install and not dry_run:
                lines.append("Review and trust the CLI Subagents SessionStart hook in Codex with /hooks.")
        elif not refresh:
            lines.append(f"Codex SessionStart hook in {path} unchanged.")
    except ValueError as exc:
        lines.append(f"Left {path} alone: {exc}.")
    if hook_only:
        return lines
    with nullcontext() if dry_run else fsutil.file_lock(state_dir() / "codex-context-skills.lock"):
        result = _update_links(codex, claude, install, dry_run)
    if not refresh or result.startswith(("Would", "Refreshed")):
        lines.append(result)
    return lines


def status(codex: Path, claude: Path) -> list[str]:
    from cli_subagents.setup import _read_json_object

    path = codex / "hooks.json"
    try:
        _, data = _read_json_object(path)
        if _merge_hook(data, None) is None:
            state = "not installed"
        else:
            state = "stale" if _merge_hook(data, _hook_group(claude)) else "current (check trust with /hooks)"
    except (OSError, ValueError) as exc:
        state = f"cannot read: {exc}"
    try:
        skills = f"{len(_owned_links(codex))} Claude skills linked"
    except (OSError, ValueError) as exc:
        skills = f"cannot read: {exc}"
    return [f"codex SessionStart: {path}: {state}", f"codex skills: {codex / 'skills'}: {skills}"]
