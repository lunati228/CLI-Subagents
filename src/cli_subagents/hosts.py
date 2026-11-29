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

HOSTS = ("claude", "codex", "antigravity")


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
    if env.get("CLAUDECODE") or env.get("CLAUDE_CODE_ENTRYPOINT"):
        return "claude"
    if any(key.startswith(("CODEX_THREAD", "CODEX_SANDBOX")) for key in env):
        return "codex"
    return "unknown"


def _inside_resolved(path: Path, root: Path) -> bool:
    p = os.path.normcase(os.path.normpath(str(path)))
    r = os.path.normcase(os.path.normpath(str(root)))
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


def host_context(host: str, cwd: str, env: dict[str, str] | None = None) -> dict[str, Any]:
    """Instruction files and skill folders the host's main session uses for this project."""

    env = dict(os.environ if env is None else env)
    project = Path(cwd)
    home = Path.home()
    global_instructions: list[Path] = []
    project_instructions: list[Path] = []
    global_skills: list[Path] = []
    project_skills: list[Path] = []
    if host == "claude":
        config = Path(env.get("CLAUDE_CONFIG_DIR") or home / ".claude")
        global_instructions = [config / "CLAUDE.md", config / "rules"]
        project_instructions = [
            project / "CLAUDE.md",
            project / ".claude" / "CLAUDE.md",
            project / "CLAUDE.local.md",
            project / ".claude" / "rules",
        ]
        global_skills = [config / "skills"]
        project_skills = [project / ".claude" / "skills"]
    elif host == "codex":
        codex_home = Path(env.get("CODEX_HOME") or home / ".codex")
        global_instructions = [codex_home / "AGENTS.md"]
        project_instructions = [project / "AGENTS.md", project / "AGENTS.override.md"]
        global_skills = [codex_home / "skills"]
        project_skills = [project / ".agents" / "skills", project / ".codex" / "skills"]
    elif host == "antigravity":
        global_instructions = [home / ".gemini" / "GEMINI.md"]
        project_instructions = [project / "GEMINI.md", project / "AGENTS.md", project / ".agents" / "rules"]
        global_skills = [home / ".gemini" / "antigravity-cli" / "skills"]
        project_skills = [project / ".agents" / "skills"]
    g_inst = _existing(global_instructions)
    p_inst = _existing(project_instructions, root=project)
    g_skills = _existing(global_skills)
    p_skills = _existing(project_skills, root=project)
    return {
        "host": host,
        "instructions": [*g_inst, *(item for item in p_inst if item not in g_inst)],
        "skills": [*g_skills, *(item for item in p_skills if item not in g_skills)],
        "global_instructions": g_inst,
        "global_skills": g_skills,
    }


HOST_LABELS = {"claude": "Claude Code", "codex": "Codex", "antigravity": "Antigravity CLI"}


def parent_note(parent: dict[str, Any] | None, runtime: str) -> str:
    """Extra prompt text for a worker whose CLI differs from its main session's."""

    if not parent or parent.get("host") in (None, "unknown", runtime):
        return ""
    instructions = parent.get("instructions") or []
    skills = parent.get("skills") or []
    if not instructions and not skills:
        return ""
    label = HOST_LABELS.get(str(parent["host"]), str(parent["host"]))
    lines = [f"You were started by a {label} session, which works with this context:"]
    if instructions:
        lines.append("Instruction files and folders (read these first and follow them where they apply): " + ", ".join(instructions))
    if skills:
        lines.append(
            "Skill folders (each skill is a folder with a SKILL.md; use one when its description fits your task): "
            + ", ".join(skills)
        )
    return "\n".join(lines) + "\n\n"
