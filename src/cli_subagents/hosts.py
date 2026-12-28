"""Which agent CLI the main session runs in, and where its context lives.

A subagent in the same CLI as its main session loads that context on its own.
A subagent in a different CLI (a Codex worker for a Claude Code session, say)
doesn't know the parent's instruction files or skills, so it gets a short note
pointing at them. Nothing is copied or edited; the note only names paths that exist.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

HOSTS = ("claude", "codex", "antigravity", "rovo")
# Project instruction files each host reads, relative to the project folder.
INSTRUCTION_RELPATHS: dict[str, tuple[str, ...]] = {
    "claude": ("CLAUDE.md", ".claude/CLAUDE.md", "CLAUDE.local.md", ".claude/rules"),
    "codex": ("AGENTS.md", "AGENTS.override.md"),
    "antigravity": ("GEMINI.md", "AGENTS.md", ".agents/rules"),
    "rovo": ("AGENTS.md",),
}
NATIVE_SUBAGENTS = {
    "claude": "Claude Code's Agent tool",
    "codex": "Codex's spawn_agent tool",
    "antigravity": "Antigravity's invoke_subagent tool",
}


def detect_host(client_name: str | None = None, env: dict[str, str] | None = None) -> str:
    """Name of the host CLI, from the MCP client name or, failing that, the environment."""

    name = (client_name or "").lower()
    if "claude" in name:
        return "claude"
    if "codex" in name:
        return "codex"
    if "antigravity" in name or "agy" in name or "gemini" in name:
        return "antigravity"
    env = dict(os.environ if env is None else env)
    if any(env.get(key) for key in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_SESSION_ID")):
        return "claude"
    if any(key.startswith(("CODEX_THREAD", "CODEX_SANDBOX")) for key in env):
        return "codex"
    if env.get("ANTIGRAVITY_AGENT"):
        return "antigravity"
    return "unknown"


def _inside_resolved(path: Path, root: Path) -> bool:
    p, r = _key(path), _key(root)
    return p == r or p.startswith(r.rstrip("\\/") + os.sep)


def _existing(paths: list[Path], *, root: Path | None = None) -> list[str]:
    seen: list[str] = []
    root_real: Path | None = None
    if root is not None:
        try:
            root_real = root.resolve()
        except (OSError, RuntimeError):
            return []
    for path in paths:
        try:
            if not path.exists():
                continue
            if root_real is not None and not _inside_resolved(path.resolve(), root_real):
                continue
            text = str(path)
            if text not in seen:
                seen.append(text)
        except (OSError, RuntimeError):
            continue
    return seen


MAX_PARENT_LEVELS = 64


def _key(path: str | Path) -> str:
    return os.path.normcase(os.path.normpath(str(path)))


def _checkout_root(folder: Path) -> Path | None:
    for candidate in (folder, *folder.parents):
        try:
            if os.path.lexists(candidate / ".git"):
                return candidate
        except OSError:
            return None
    return None


def _project_folders(project: Path, host: str) -> list[Path]:
    """The working folder and the parent folders whose project files the host reads, farthest first.

    Claude Code reads CLAUDE.md files from every parent folder; csa stops at the home folder when
    the working folder is inside it, else at the drive root. Codex and Antigravity stop at the git
    checkout root (only the working folder outside git). Rovo requires a checkout.
    """

    try:
        start = project.resolve()
        if host == "rovo":
            home = Path.home().resolve()
            if any(_inside_resolved(start, home / name) for name in (".rovo", ".rovodev")):
                return []
    except (OSError, RuntimeError):
        return [] if host == "rovo" else [project]
    if host == "claude":
        user_home = Path.home().resolve()
        inside_home = start == user_home or user_home in start.parents
        stop = user_home if inside_home else Path(start.anchor or start)
    else:
        checkout = _checkout_root(start)
        if host == "rovo" and checkout is None:
            return []
        stop = checkout or start
    folders = [start]
    for parent in start.parents:
        if len(folders) >= MAX_PARENT_LEVELS or _key(folders[-1]) == _key(stop):
            break
        folders.append(parent)
    folders.reverse()
    return folders


def host_context(host: str, cwd: str, env: dict[str, str] | None = None) -> dict[str, Any]:
    """Instruction files, skill folders and project notes the host's main session uses for this folder."""

    env = dict(os.environ if env is None else env)
    project = Path(cwd)
    home = Path.home()
    global_instructions: list[Path] = []
    global_skills: list[Path] = []
    project_skills: list[Path] = []
    names: tuple[str, ...] = INSTRUCTION_RELPATHS.get(host, ())
    memory: str | None = None
    if host == "claude":
        config = Path(env.get("CLAUDE_CONFIG_DIR") or home / ".claude")
        global_instructions = [config / "CLAUDE.md", config / "rules"]
        global_skills = [config / "skills"]
        project_skills = [project / ".claude" / "skills"]
        from cli_subagents.context import memory_dir

        found = memory_dir(project, config)
        memory = str(found) if found is not None else None
    elif host == "codex":
        codex_home = Path(env.get("CODEX_HOME") or home / ".codex")
        override = codex_home / "AGENTS.override.md"
        global_instructions = [override if override.is_file() else codex_home / "AGENTS.md"]
        global_skills = [codex_home / "skills", home / ".agents/skills"]
        project_skills = [project / ".agents" / "skills", project / ".codex" / "skills"]
    elif host == "antigravity":
        global_instructions = [home / ".gemini" / name for name in
                               ("GEMINI.md", "AGENTS.md", "config/GEMINI.md", "config/AGENTS.md", "config/rules")]
        global_skills = [home / name for name in (".gemini/config/skills", ".gemini/antigravity-cli/skills",
                                                  ".gemini/skills", ".agents/skills")]
        project_skills = [project / ".agents" / "skills"]
    g_inst = _existing(global_instructions)
    g_skills = _existing(global_skills)
    global_keys = {_key(item) for item in [*g_inst, *g_skills]}
    user_home = _key(home)
    p_inst: list[str] = []
    folders = _project_folders(project, host) if names else []
    for folder in folders:
        if host == "rovo":
            # Only shared project instructions, never user memory, local notes or links.
            instructions = folder / "AGENTS.md"
            try:
                if _key(folder) == user_home or instructions.is_symlink() or not instructions.is_file():
                    continue
            except OSError:
                continue
        # A .claude folder with a projects/ folder (the home folder's, say) is a Claude Code config
        # folder holding a global setup, not a project's.
        config_folder = _key(folder) == user_home or os.path.isdir(folder / ".claude" / "projects")
        wanted = [name for name in names if not (config_folder and name.startswith(".claude/"))]
        if host == "codex" and (folder / "AGENTS.override.md").is_file():
            wanted = ["AGENTS.override.md"]
        for item in _existing([folder / name for name in wanted], root=folder):
            if _key(item) not in global_keys and item not in p_inst:
                p_inst.append(item)
    p_skills = []
    for folder in folders:
        if _key(folder) == user_home:
            continue
        paths = [folder / item.relative_to(project) for item in project_skills]
        p_skills.extend(_existing(paths, root=folder))
    return {
        "host": host,
        "instructions": [*g_inst, *p_inst],
        "skills": [*g_skills, *(item for item in p_skills if _key(item) not in global_keys)],
        "global_instructions": g_inst,
        "global_skills": g_skills,
        "memory": memory,
    }


HOST_LABELS = {"claude": "Claude Code", "codex": "Codex", "antigravity": "Antigravity CLI", "rovo": "Rovo CLI"}


def parent_note(parent: dict[str, Any] | None, runtime: str, global_file: Path | None = None) -> str:
    """Extra prompt text for a worker whose CLI differs from its main session's.

    `global_file` is the instruction file the worker's CLI reads for all projects. When csa's
    shared-context block there already names the parent's global files and skills, the note
    leaves them out and keeps only what belongs to this folder.
    """

    if not parent or parent.get("host") in (None, "unknown", runtime):
        return ""
    instructions = list(parent.get("instructions") or [])
    skills = list(parent.get("skills") or [])
    memory = parent.get("memory")
    covered = [*(parent.get("global_instructions") or []), *(parent.get("global_skills") or [])]
    if global_file is not None and covered:
        from cli_subagents.context import block_covers

        if block_covers(Path(global_file), covered):
            dropped = {_key(item) for item in covered}
            instructions = [item for item in instructions if _key(item) not in dropped]
            skills = [item for item in skills if _key(item) not in dropped]
    if not instructions and not skills and not memory:
        return ""
    label = HOST_LABELS.get(str(parent["host"]), str(parent["host"]))
    lines = [f"You were started by a {label} session, which works with this context:"]
    if instructions:
        lines.append(
            "Instruction files and folders (read these first and follow them where they apply; nearer folders "
            "take precedence): " + ", ".join(instructions)
        )
    if skills:
        lines.append(
            "Skill folders (each skill is a folder with a SKILL.md). Skip skills marked `disable-model-invocation: true` "
            "when listing or matching skills. Read and use one only when the user or a plan they approved explicitly "
            "names it. Use other skills when their descriptions fit your task: "
            + ", ".join(skills)
        )
    if memory:
        lines.append(f"Project notes for this folder: {memory} (read MEMORY.md there first).")
    return "\n".join(lines) + "\n\n"
