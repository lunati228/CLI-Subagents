#!/usr/bin/env python
"""MCP server for delegating Codex tasks to Google Antigravity CLI."""

from __future__ import annotations

import json
import hashlib
import os
import re
from pathlib import Path
import shutil
import threading
import time
import tomllib
import traceback
from typing import Any
import uuid

from mcp.server.fastmcp import FastMCP

from agy_adapter import (
    PromptTooLargeError,
    _with_execution_contract,
    run_agy_print,
    validate_model_effort_flags,
)
from agy_pty import clean_terminal_output
from broker_security import is_network_or_device_path
from capabilities import detect_capabilities
from model_catalog import load_model_catalog
from settings_guard import enforce_bridge_settings
from workspace_policy import (
    parse_trusted_roots_env,
    parse_workspace_root_env,
    validate_project_root,
)


BRIDGE_DIR = Path(__file__).resolve().parent
PROJECT_LOCAL_ROOT = BRIDGE_DIR.parent.parent
MODELS_PATH = BRIDGE_DIR / "models.json"
SETTINGS_PATH = Path.home() / ".gemini" / "antigravity-cli" / "settings.json"
CODEX_CONFIG_PATH = Path.home() / ".codex" / "config.toml"
ENV_WORKSPACE_ROOT = "ANTIGRAVITY_BRIDGE_WORKSPACE_ROOT"
ENV_TRUSTED_ROOTS = "ANTIGRAVITY_BRIDGE_TRUSTED_ROOTS"
DEFAULT_TIMEOUT_SECONDS = 300
MAX_PROMPT_CHARS = 12000
PROMPT_WARNING_CHARS = 8000
MAX_RUN_RECORDS = 50
MAX_ASYNC_JOB_RECORDS = 50
DEFAULT_RETURN_MODE = "file_summary"
SUMMARY_MARKER = "SUMMARY:"
DETAILS_MARKER = "DETAILS:"
SUMMARY_FALLBACK_MAX_CHARS = 2000
SUMMARY_FALLBACK_MAX_LINES = 8
OPUS_MODEL = "claude-opus-4-6-thinking"
GEMINI_MODEL = "gemini-4-hydrogen-high"
GEMINI_EFFORT = "high"
ASYNC_JOBS: dict[str, dict[str, Any]] = {}
ASYNC_JOBS_LOCK = threading.Lock()

mcp = FastMCP(
    "antigravity-bridge",
    instructions=(
        "Delegate bounded tasks to Google Antigravity CLI. Use this for a second "
        "agent opinion, code review, implementation suggestions, and workspace-aware "
        "analysis. The server runs agy through ConPTY on Windows because direct "
        "agy --print subprocess pipes can return empty stdout."
    ),
)


def _read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default
    except json.JSONDecodeError:
        return default


def _write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _default_workspace_root() -> Path:
    configured = parse_workspace_root_env(os.environ.get(ENV_WORKSPACE_ROOT, ""))
    if configured is not None:
        return configured
    return PROJECT_LOCAL_ROOT.resolve()


def _runs_root(workspace_root: Path) -> Path:
    local_app_data = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    project_key = hashlib.sha256(str(workspace_root.resolve()).encode("utf-8")).hexdigest()[:16]
    return local_app_data / "Codex" / "antigravity-bridge" / "runs" / project_key


def _resolve_path(value: str | None, default: Path) -> Path:
    if not value:
        return default.resolve()
    if is_network_or_device_path(value):
        raise ValueError("network and device paths are not allowed")
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = default / path
    return path.resolve()


def _path_is_inside(path: Path, root: Path) -> bool:
    path = path.resolve()
    root = root.resolve()
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return path == root


def _trusted_roots() -> list[Path]:
    roots: list[Path] = []
    configured_default = parse_workspace_root_env(os.environ.get(ENV_WORKSPACE_ROOT, ""))
    if configured_default is not None:
        roots.append(configured_default)
    roots.extend(parse_trusted_roots_env(os.environ.get(ENV_TRUSTED_ROOTS, "")))
    try:
        with CODEX_CONFIG_PATH.open("rb") as handle:
            codex_config = tomllib.load(handle)
        projects = codex_config.get("projects", {})
        if isinstance(projects, dict):
            for path_text, project_config in projects.items():
                if (
                    isinstance(path_text, str)
                    and isinstance(project_config, dict)
                    and project_config.get("trust_level") == "trusted"
                ):
                    roots.append(Path(path_text).expanduser().resolve())
    except (FileNotFoundError, OSError, tomllib.TOMLDecodeError):
        pass
    unique: list[Path] = []
    seen: set[str] = set()
    for root in roots:
        key = os.path.normcase(str(root))
        if key not in seen:
            seen.add(key)
            unique.append(root)
    return unique


def _require_trusted_workspace(path: Path, field_name: str) -> None:
    roots = _trusted_roots()
    if not roots or not any(_path_is_inside(path, root) for root in roots):
        raise ValueError(
            f"{field_name} must be inside a Codex project marked trusted or an "
            f"explicit {ENV_TRUSTED_ROOTS} root"
        )


def _validate_project_root(path: Path, field_name: str) -> None:
    validate_project_root(path, field_name)


def _load_model_catalog(cwd: Path | None = None, prefer_cli: bool = True) -> dict[str, Any]:
    resolved_cwd = cwd or _default_workspace_root()
    return load_model_catalog(
        models_path=MODELS_PATH,
        settings_path=SETTINGS_PATH,
        cwd=resolved_cwd,
        prefer_cli=prefer_cli,
    )


def _load_models(cwd: Path | None = None, prefer_cli: bool = True) -> list[dict[str, Any]]:
    return list(_load_model_catalog(cwd=cwd, prefer_cli=prefer_cli).get("models", []))


def _normalize_timeout_seconds(value: int | float | None) -> int:
    if value is None:
        return DEFAULT_TIMEOUT_SECONDS
    timeout = int(value)
    if timeout < 10:
        raise ValueError("timeout_seconds must be >= 10")
    if timeout > 1800:
        raise ValueError("timeout_seconds must be <= 1800")
    return timeout


def _agy_timeout(seconds: int) -> str:
    return f"{seconds}s"


def _prompt_for_mode(prompt: str, mode: str) -> str:
    if mode == "advise":
        return (
            "You are being called by Codex as a second agent. Return analysis only. "
            "Do not modify files, install packages, run destructive commands, or ask "
            "for interactive follow-up unless the task is impossible.\n\n"
            f"Task:\n{prompt}"
        )
    if mode == "workspace":
        return prompt
    raise ValueError("mode must be 'advise' or 'workspace'")


def _prompt_for_return_mode(prompt: str, return_mode: str, summary_max_bullets: int) -> str:
    if return_mode == "full":
        return prompt
    if return_mode == "file_summary":
        return (
            f"{prompt}\n\n"
            "Output contract for Codex bridge:\n"
            f"Start with `{SUMMARY_MARKER}` and provide no more than "
            f"{summary_max_bullets} compact bullets for the user.\n"
            f"Then write `{DETAILS_MARKER}` and put the full detailed answer there.\n"
            "Do not put full file contents in either section unless explicitly required."
        )
    raise ValueError("return_mode must be 'full' or 'file_summary'")


def _extract_summary(output: str) -> str:
    # AGY-31: regex on the original text — match spans are original indices,
    # unlike upper() whose length changes can shift indices (ß -> SS).
    normalized = output.strip()
    summary_match = re.search(SUMMARY_MARKER, normalized, flags=re.IGNORECASE)
    details_match = re.search(DETAILS_MARKER, normalized, flags=re.IGNORECASE)
    if summary_match:
        start = summary_match.end()
        end = details_match.start() if details_match and details_match.start() > start else len(normalized)
        summary = normalized[start:end].strip()
        if summary:
            return summary[:SUMMARY_FALLBACK_MAX_CHARS].strip()
    if details_match and details_match.start() > 0:
        summary = normalized[: details_match.start()].strip()
        if summary:
            return summary[:SUMMARY_FALLBACK_MAX_CHARS].strip()
    lines = [line.rstrip() for line in normalized.splitlines() if line.strip()]
    fallback = "\n".join(lines[:SUMMARY_FALLBACK_MAX_LINES]).strip()
    return fallback[:SUMMARY_FALLBACK_MAX_CHARS].strip()


_DIAGNOSTIC_ONLY_FAILURES = {
    "authentication required": "Antigravity authentication is required.",
    "resource exhausted": "Antigravity reported exhausted model capacity or quota.",
    "baseline model quota reached": "Antigravity baseline model quota was reached.",
}


def _agy_output_failure(output: str) -> str | None:
    """AGY-24: failure only from diagnostic format, not substring scans.

    Genuine transport failures are decided by exit status in the caller; the
    merged stderr/stdout here is a failure only when the *whole* output is an
    agy diagnostic (exactly one known diagnostic phrase, or a jetski
    no-output line at the start, even when trailing diagnostic lines follow).
    A successful answer merely mentioning these phrases stays success.
    """

    stripped = output.strip()
    normalized = stripped.casefold()
    # Whole-output tolerance for case/trailing punctuation only ("Authentication required!").
    diagnostic_key = re.sub(r"[\s.!;:]+$", "", normalized)
    if diagnostic_key in _DIAGNOSTIC_ONLY_FAILURES:
        return _DIAGNOSTIC_ONLY_FAILURES[diagnostic_key]
    if normalized.startswith("jetski: no output produced"):
        return "Antigravity produced a headless execution failure instead of an answer."
    return None


def _make_run_dir(runs_root: Path) -> tuple[str, Path]:
    run_id = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:8]
    run_dir = runs_root / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    return run_id, run_dir


STALE_META_LESS_SECONDS = 7 * 24 * 60 * 60


def _run_is_finished(path) -> bool:
    # meta.json is written last in both the success and oversized-prompt
    # paths, so its presence marks a run whose result files are complete.
    # A still-running run has no meta.json yet and must never be pruned;
    # a meta-less dir older than 7 days is a crashed leftover instead.
    try:
        return (path / "meta.json").is_file()
    except OSError:
        return False


def _prune_old_runs(runs_root: Path, retain: int = MAX_RUN_RECORDS) -> None:
    try:
        resolved_root = runs_root.resolve()
    except OSError:
        return
    try:
        entries = list(runs_root.iterdir())
    except OSError:
        return
    finished: list[tuple[float, Any]] = []
    stale_meta_less: list[tuple[float, Any]] = []
    now = time.time()
    for path in entries:
        try:
            if not path.is_dir() or path.is_symlink():
                continue
            if path.resolve().parent != resolved_root:
                continue
            mtime = path.stat().st_mtime
            if not _run_is_finished(path):
                if now - mtime > STALE_META_LESS_SECONDS:
                    stale_meta_less.append((mtime, path))
                continue
            finished.append((mtime, path))
        except OSError:
            # The run dir vanished (or became unreadable) mid-scan; skip it.
            continue
    for mtime, stale in stale_meta_less:
        try:
            if stale.resolve().parent != resolved_root:
                continue
            if _run_is_finished(stale):
                continue
            current_mtime = stale.stat().st_mtime
            if current_mtime != mtime:
                continue
            if time.time() - current_mtime <= STALE_META_LESS_SECONDS:
                continue
        except OSError:
            continue
        shutil.rmtree(stale, ignore_errors=True)
    finished.sort(key=lambda item: item[0], reverse=True)
    for mtime, stale in finished[retain:]:
        try:
            if stale.resolve().parent != resolved_root:
                continue
            if not _run_is_finished(stale):
                continue
            # Re-check identity: a run finished since the scan has a newer
            # mtime and is left for a later prune.
            if stale.stat().st_mtime != mtime:
                continue
        except OSError:
            continue
        shutil.rmtree(stale, ignore_errors=True)


def _prompt_size_warnings(prompt: str) -> list[str]:
    prompt_chars = len(prompt)
    if prompt_chars > MAX_PROMPT_CHARS:
        raise ValueError(
            f"Prompt is too large for Antigravity delegation: {prompt_chars} chars. "
            f"Limit is {MAX_PROMPT_CHARS}. Pass file paths and focused questions instead."
        )
    if prompt_chars > PROMPT_WARNING_CHARS:
        return [
            f"Prompt is large ({prompt_chars} chars); prefer paths and focused questions."
        ]
    return []


def _run_antigravity(
    *,
    prompt: str,
    cwd: str | None,
    model: str | None,
    effort: str | None,
    timeout_seconds: int | float | None,
    mode: str,
    add_dirs: list[str] | None,
    return_mode: str,
    summary_max_bullets: int,
) -> dict[str, Any]:
    timeout = _normalize_timeout_seconds(timeout_seconds)
    if not cwd:
        raise ValueError("cwd is required and must be the current Codex project root")
    if not Path(cwd).expanduser().is_absolute():
        raise ValueError("cwd must be an absolute path to the current Codex project root")
    resolved_cwd = _resolve_path(cwd, _default_workspace_root())
    _validate_project_root(resolved_cwd, "cwd")
    _require_trusted_workspace(resolved_cwd, "cwd")
    runs_root = _runs_root(resolved_cwd)

    # Validate every caller-supplied input before enforcing bridge settings,
    # so a rejected delegation never mutates the user's AGY settings.
    resolved_add_dirs = [_resolve_path(item, resolved_cwd) for item in (add_dirs or [])]
    for item in resolved_add_dirs:
        if not _path_is_inside(item, resolved_cwd):
            raise ValueError("add_dirs items must remain inside the selected project root")

    final_prompt = _prompt_for_mode(
        _prompt_for_return_mode(prompt, return_mode, summary_max_bullets),
        mode,
    )
    prompt_chars = len(final_prompt)
    try:
        warnings: list[str] = _prompt_size_warnings(final_prompt)
    except ValueError as exc:
        run_id, run_dir = _make_run_dir(runs_root)
        preview = final_prompt[:MAX_PROMPT_CHARS] + "\n\n[truncated by prompt guardrail]"
        _write_text(run_dir / "prompt_preview.md", preview)
        meta = {
            "ok": False,
            "run_id": run_id,
            "model": model,
            "effort": effort,
            "cwd": str(resolved_cwd),
            "add_dirs": [str(item) for item in resolved_add_dirs],
            "mode": mode,
            "return_mode": return_mode,
            "timeout_seconds": timeout,
            "prompt_chars": prompt_chars,
            "max_prompt_chars": MAX_PROMPT_CHARS,
            "elapsed_ms": 0,
            "exit_status": None,
            "warnings": [str(exc)],
        }
        _write_text(run_dir / "meta.json", json.dumps(meta, indent=2, ensure_ascii=False))
        _prune_old_runs(runs_root)
        return {**meta, "output": "", "run_dir": str(run_dir)}

    # AGY-33 residual: measure the fully assembled prompt (with the
    # execution contract) before settings side effects, so a prompt that
    # only overflows after the contract is appended is still rejected
    # pre-enforcement. Placeholder harness paths have exactly the lengths
    # the real ones will have (8-char temp suffix, 32-char approval id);
    # the adapter re-checks the real assembled prompt at launch.
    assembled_prompt = _with_execution_contract(
        final_prompt,
        project_root=resolved_cwd,
        request_dir=resolved_cwd / ".codex-agy-executor-xxxxxxxx" / "command-requests",
        broker_path=(BRIDGE_DIR / "reviewed_exec.cmd").resolve(),
        approval_id="0" * 32,
    )
    assembled_chars = len(assembled_prompt)
    if assembled_chars > MAX_PROMPT_CHARS:
        exc = PromptTooLargeError(assembled_chars, MAX_PROMPT_CHARS, assembled_prompt)
        run_id, run_dir = _make_run_dir(runs_root)
        _write_text(run_dir / "prompt.md", assembled_prompt)
        meta = {
            "ok": False,
            "run_id": run_id,
            "model": model,
            "effort": effort,
            "cwd": str(resolved_cwd),
            "add_dirs": [str(item) for item in resolved_add_dirs],
            "mode": mode,
            "return_mode": return_mode,
            "timeout_seconds": timeout,
            "prompt_chars": assembled_chars,
            "max_prompt_chars": MAX_PROMPT_CHARS,
            "elapsed_ms": 0,
            "exit_status": None,
            "warnings": [str(exc)],
        }
        _write_text(run_dir / "meta.json", json.dumps(meta, indent=2, ensure_ascii=False))
        _prune_old_runs(runs_root)
        return {**meta, "output": "", "run_dir": str(run_dir)}
    warnings = _prompt_size_warnings(assembled_prompt)

    # AGY-25 residual: detect capabilities and reject unsupported
    # model/effort flags before enforce_bridge_settings, so a refusal never
    # persists a new trust grant in the user's AGY settings.
    capabilities = detect_capabilities(resolved_cwd)
    validate_model_effort_flags(model=model, effort=effort, capabilities=capabilities)

    settings_changes = enforce_bridge_settings(SETTINGS_PATH, resolved_cwd)
    if settings_changes["overages_changed"]:
        warnings.append("Antigravity AI-credit overages were reset to Never.")
    if settings_changes["workspace_added"]:
        warnings.append("The exact Codex project root was added to Antigravity trust.")
    if settings_changes["workspace_write_added"]:
        warnings.append("Native Antigravity write access was added for the exact project root.")

    run_id, run_dir = _make_run_dir(runs_root)
    started = time.monotonic()
    _write_text(run_dir / "prompt.md", final_prompt)

    model_catalog = _load_model_catalog(cwd=resolved_cwd, prefer_cli=True)
    known_models = {item.get("label") for item in model_catalog.get("models", [])}
    warnings.extend(model_catalog.get("warnings", []))
    if model and model not in known_models:
        warnings.append(
            "Model label is not in `agy models`/models.json; passing it anyway as "
            "an exact Antigravity model label."
        )
    if not resolved_add_dirs:
        warnings.append("No add_dirs provided; agy may use cwd but workspace binding is less explicit.")

    exitstatus: int | None = None
    raw_output = ""
    backend = capabilities.get("backend_recommendation")
    used_cli_model_flag = False
    used_settings_model_fallback = False
    args_shape: list[str] = []
    try:
        run_result = run_agy_print(
            prompt=final_prompt,
            cwd=resolved_cwd,
            model=model,
            effort=effort,
            timeout=_agy_timeout(timeout),
            wall_timeout_seconds=timeout + 30,
            add_dirs=resolved_add_dirs,
            audit_dir=run_dir / "reviews",
            capabilities=capabilities,
            max_prompt_chars=MAX_PROMPT_CHARS,
        )
        exitstatus = run_result["exit_status"]
        raw_output = run_result["raw_output"]
        output = run_result["output"]
        backend = run_result["backend"]
        if run_result.get("backend_warning"):
            warnings.append(str(run_result["backend_warning"]))
        used_cli_model_flag = bool(run_result["used_cli_model_flag"])
        used_settings_model_fallback = bool(run_result["used_settings_model_fallback"])
        args_shape = list(run_result["args_shape"])
        if run_result.get("prompt_chars") is not None:
            prompt_chars = int(run_result["prompt_chars"])
        if run_result.get("execution_prompt") is not None:
            _write_text(run_dir / "prompt.md", str(run_result["execution_prompt"]))
        output_failure = _agy_output_failure(output)
        # AGY-21/24: exit status decides transport success (None never ok);
        # output text only fails via diagnostic-only format above.
        ok = exitstatus == 0 and bool(output) and output_failure is None
        if output_failure:
            warnings.append(output_failure)
        if exitstatus != 0:
            warnings.append(f"Antigravity exited with status {exitstatus}.")
        elif not output:
            warnings.append("Antigravity returned no text output.")
    except Exception as exc:  # pragma: no cover - defensive for MCP caller diagnostics.
        output = ""
        ok = False
        if getattr(exc, "prompt_chars", None) is not None:
            prompt_chars = int(exc.prompt_chars)
        if getattr(exc, "execution_prompt", None) is not None:
            _write_text(run_dir / "prompt.md", str(exc.execution_prompt))
        warnings.append(f"{type(exc).__name__}: {exc}")
        _write_text(run_dir / "traceback.txt", traceback.format_exc())

    elapsed_ms = int((time.monotonic() - started) * 1000)
    meta = {
        "ok": ok,
        "run_id": run_id,
        "model": model,
        "effort": effort,
        "cwd": str(resolved_cwd),
        "add_dirs": [str(item) for item in resolved_add_dirs],
        "mode": mode,
        "return_mode": return_mode,
        "timeout_seconds": timeout,
        "prompt_chars": prompt_chars,
        "max_prompt_chars": MAX_PROMPT_CHARS,
        "elapsed_ms": elapsed_ms,
        "exit_status": exitstatus,
        "backend": backend,
        "used_cli_model_flag": used_cli_model_flag,
        "used_settings_model_fallback": used_settings_model_fallback,
        "args_shape": args_shape,
        "warnings": warnings,
    }
    _write_text(run_dir / "result.md", output)
    _write_text(run_dir / "raw_output.txt", raw_output)
    summary = _extract_summary(output) if output else ""
    if summary:
        _write_text(run_dir / "summary.md", summary)
    _write_text(run_dir / "meta.json", json.dumps(meta, indent=2, ensure_ascii=False))
    _prune_old_runs(runs_root)

    # AGY-31: truncated only when the returned text is actually shorter than
    # the full output (file_summary returning the whole short output is not).
    returned_output = summary if return_mode == "file_summary" else output
    response = {
        **meta,
        "run_dir": str(run_dir),
        "result_path": str(run_dir / "result.md"),
        "summary_path": str(run_dir / "summary.md") if summary else None,
        "output_truncated": len(returned_output) < len(output),
    }
    if return_mode == "file_summary":
        return {**response, "summary": summary, "output": summary}
    return {**response, "summary": summary, "output": output}


def _make_job_id() -> str:
    return time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:8]


def _redact_result_output(result: dict[str, Any], include_output: bool) -> dict[str, Any]:
    redacted = dict(result)
    if not include_output:
        redacted.pop("output", None)
        if redacted.get("return_mode") == "full":
            redacted.pop("summary", None)
    return redacted


def _get_job(job_id: str) -> dict[str, Any]:
    with ASYNC_JOBS_LOCK:
        job = ASYNC_JOBS.get(job_id)
        if not job:
            raise ValueError(f"Unknown Antigravity job_id: {job_id}")
        return dict(job)


def _prune_async_jobs_locked(retain: int = MAX_ASYNC_JOB_RECORDS) -> None:
    finished = [
        (job_id, job)
        for job_id, job in ASYNC_JOBS.items()
        if job.get("status") != "running"
    ]
    finished.sort(
        key=lambda item: float(item[1].get("finished_at") or item[1].get("started_at") or 0),
        reverse=True,
    )
    for job_id, _job in finished[retain:]:
        ASYNC_JOBS.pop(job_id, None)


@mcp.tool()
def antigravity_delegate_opus(
    prompt: str,
    cwd: str,
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
    mode: str = "advise",
    add_dirs: list[str] | None = None,
    return_mode: str = DEFAULT_RETURN_MODE,
    summary_max_bullets: int = 5,
) -> dict[str, Any]:
    """Use Claude Opus 4.6 Thinking for difficult, high-value delegated work."""

    return _run_antigravity(
        prompt=prompt,
        cwd=cwd,
        model=OPUS_MODEL,
        effort=None,
        timeout_seconds=timeout_seconds,
        mode=mode,
        add_dirs=add_dirs,
        return_mode=return_mode,
        summary_max_bullets=summary_max_bullets,
    )


@mcp.tool()
def antigravity_delegate_gemini(
    prompt: str,
    cwd: str,
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
    mode: str = "advise",
    add_dirs: list[str] | None = None,
    return_mode: str = DEFAULT_RETURN_MODE,
    summary_max_bullets: int = 5,
) -> dict[str, Any]:
    """Use Gemini 4 Hydrogen High at high effort for lighter delegated work."""

    return _run_antigravity(
        prompt=prompt,
        cwd=cwd,
        model=GEMINI_MODEL,
        effort=GEMINI_EFFORT,
        timeout_seconds=timeout_seconds,
        mode=mode,
        add_dirs=add_dirs,
        return_mode=return_mode,
        summary_max_bullets=summary_max_bullets,
    )


@mcp.tool()
def antigravity_delegate_model(
    prompt: str,
    model: str,
    cwd: str,
    effort: str | None = None,
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
    mode: str = "advise",
    add_dirs: list[str] | None = None,
    return_mode: str = DEFAULT_RETURN_MODE,
    summary_max_bullets: int = 5,
) -> dict[str, Any]:
    """Use an exact alternate AGY model only when the user explicitly requests it."""

    return _run_antigravity(
        prompt=prompt,
        cwd=cwd,
        model=model,
        effort=effort,
        timeout_seconds=timeout_seconds,
        mode=mode,
        add_dirs=add_dirs,
        return_mode=return_mode,
        summary_max_bullets=summary_max_bullets,
    )


def _start_async_job(
    *,
    prompt: str,
    model: str,
    effort: str | None,
    cwd: str | None,
    timeout_seconds: int,
    mode: str,
    add_dirs: list[str] | None,
    return_mode: str,
    summary_max_bullets: int,
) -> dict[str, Any]:
    """Start a bounded delegation in a background thread and return job_id."""

    job_id = _make_job_id()
    started_at = time.time()
    with ASYNC_JOBS_LOCK:
        _prune_async_jobs_locked()
        ASYNC_JOBS[job_id] = {
            "job_id": job_id,
            "status": "running",
            "started_at": started_at,
            "finished_at": None,
            "result": None,
            "error": None,
        }

    def worker() -> None:
        try:
            result = _run_antigravity(
                prompt=prompt,
                cwd=cwd,
                model=model,
                effort=effort,
                timeout_seconds=timeout_seconds,
                mode=mode,
                add_dirs=add_dirs,
                return_mode=return_mode,
                summary_max_bullets=summary_max_bullets,
            )
            status = "completed" if result.get("ok") else "failed"
            error = None
        except Exception as exc:  # pragma: no cover - defensive async diagnostics.
            result = None
            status = "failed"
            error = f"{type(exc).__name__}: {exc}"

        with ASYNC_JOBS_LOCK:
            ASYNC_JOBS[job_id].update(
                {
                    "status": status,
                    "finished_at": time.time(),
                    "result": result,
                    "error": error,
                }
            )
            _prune_async_jobs_locked()

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    return {
        "job_id": job_id,
        "status": "running",
        "started_at": started_at,
        "return_mode": return_mode,
        "message": "Poll antigravity_run_status with this job_id.",
    }


@mcp.tool()
def antigravity_delegate_opus_async(
    prompt: str,
    cwd: str,
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
    mode: str = "advise",
    add_dirs: list[str] | None = None,
    return_mode: str = DEFAULT_RETURN_MODE,
    summary_max_bullets: int = 5,
) -> dict[str, Any]:
    """Start Claude Opus 4.6 Thinking in the background for difficult work."""

    return _start_async_job(
        prompt=prompt,
        model=OPUS_MODEL,
        effort=None,
        cwd=cwd,
        timeout_seconds=timeout_seconds,
        mode=mode,
        add_dirs=add_dirs,
        return_mode=return_mode,
        summary_max_bullets=summary_max_bullets,
    )


@mcp.tool()
def antigravity_delegate_gemini_async(
    prompt: str,
    cwd: str,
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
    mode: str = "advise",
    add_dirs: list[str] | None = None,
    return_mode: str = DEFAULT_RETURN_MODE,
    summary_max_bullets: int = 5,
) -> dict[str, Any]:
    """Start Gemini 4 Hydrogen High at high effort in the background for lighter work."""

    return _start_async_job(
        prompt=prompt,
        model=GEMINI_MODEL,
        effort=GEMINI_EFFORT,
        cwd=cwd,
        timeout_seconds=timeout_seconds,
        mode=mode,
        add_dirs=add_dirs,
        return_mode=return_mode,
        summary_max_bullets=summary_max_bullets,
    )


@mcp.tool()
def antigravity_run_status(job_id: str, include_output: bool = False) -> dict[str, Any]:
    """Return status for an async Antigravity delegation job."""

    job = _get_job(job_id)
    result = job.get("result")
    if isinstance(result, dict):
        job["result"] = _redact_result_output(result, include_output)
    return job


@mcp.tool()
def antigravity_get_summary(job_id: str) -> dict[str, Any]:
    """Return the summary for a completed async Antigravity job."""

    job = _get_job(job_id)
    result = job.get("result")
    if not isinstance(result, dict):
        return {"job_id": job_id, "status": job.get("status"), "summary": None}
    return {
        "job_id": job_id,
        "status": job.get("status"),
        "summary": result.get("summary"),
        "summary_path": result.get("summary_path"),
        "run_id": result.get("run_id"),
    }


@mcp.tool()
def antigravity_get_result_path(job_id: str) -> dict[str, Any]:
    """Return the persisted result path for a completed async Antigravity job."""

    job = _get_job(job_id)
    result = job.get("result")
    if not isinstance(result, dict):
        return {"job_id": job_id, "status": job.get("status"), "result_path": None}
    return {
        "job_id": job_id,
        "status": job.get("status"),
        "run_id": result.get("run_id"),
        "run_dir": result.get("run_dir"),
        "result_path": result.get("result_path"),
        "summary_path": result.get("summary_path"),
    }


@mcp.tool()
def antigravity_smoke_test(cwd: str, worker: str = "gemini") -> dict[str, Any]:
    """Verify that Antigravity CLI responds through the PTY bridge."""

    resolved_cwd = _resolve_path(cwd, _default_workspace_root())
    if worker == "gemini":
        model, effort = GEMINI_MODEL, GEMINI_EFFORT
    elif worker == "opus":
        model, effort = OPUS_MODEL, None
    else:
        raise ValueError("worker must be 'gemini' or 'opus'")
    result = _run_antigravity(
        prompt="Reply with exactly: MCP_OK",
        cwd=str(resolved_cwd),
        model=model,
        effort=effort,
        timeout_seconds=90,
        mode="advise",
        add_dirs=[str(resolved_cwd)],
        return_mode="full",
        summary_max_bullets=3,
    )
    cleaned = clean_terminal_output(str(result.get("output") or ""))
    sentinel_ok = cleaned == "MCP_OK"
    result["ok"] = bool(result.get("ok")) and sentinel_ok and result.get("exit_status") == 0
    if not sentinel_ok:
        warnings = list(result.get("warnings") or [])
        warnings.append(
            "Smoke test failed: expected the full cleaned output to be exactly "
            f"'MCP_OK', got {cleaned[:200]!r}."
        )
        result["warnings"] = warnings
    if not result["ok"]:
        # Keep the on-disk record consistent with the returned verdict.
        run_dir_value = result.get("run_dir")
        if run_dir_value:
            meta_path = Path(run_dir_value) / "meta.json"
            try:
                disk_meta = json.loads(meta_path.read_text(encoding="utf-8"))
                if not isinstance(disk_meta, dict):
                    disk_meta = {}
            except (OSError, json.JSONDecodeError):
                disk_meta = {
                    key: value
                    for key, value in result.items()
                    if key
                    not in {"output", "summary", "run_dir", "result_path", "summary_path"}
                }
            disk_meta["ok"] = False
            if result.get("warnings") is not None:
                disk_meta["warnings"] = result["warnings"]
            try:
                _write_text(
                    meta_path, json.dumps(disk_meta, indent=2, ensure_ascii=False)
                )
            except OSError:
                pass
    return result


@mcp.tool()
def antigravity_capabilities(cwd: str, include_live_probe: bool = False) -> dict[str, Any]:
    """Report detected Antigravity CLI flags, subcommands, and backend recommendation."""

    resolved_cwd = _resolve_path(cwd, _default_workspace_root())
    _validate_project_root(resolved_cwd, "cwd")
    _require_trusted_workspace(resolved_cwd, "cwd")
    if include_live_probe:
        enforce_bridge_settings(SETTINGS_PATH, resolved_cwd)
    return detect_capabilities(resolved_cwd, include_live_probe=include_live_probe)


@mcp.tool()
def antigravity_current_settings(cwd: str) -> dict[str, Any]:
    """Return non-secret Antigravity CLI settings and trusted workspace roots."""

    settings = _read_json(SETTINGS_PATH, {})
    resolved_cwd = _resolve_path(cwd, _default_workspace_root())
    _validate_project_root(resolved_cwd, "cwd")
    _require_trusted_workspace(resolved_cwd, "cwd")
    runs_root = _runs_root(resolved_cwd)
    return {
        "settings_path": str(SETTINGS_PATH),
        "model": settings.get("model"),
        "trusted_workspaces": [str(path) for path in _trusted_roots()],
        "bridge_dir": str(BRIDGE_DIR),
        "project_local_root": str(PROJECT_LOCAL_ROOT.resolve()),
        "default_workspace_root": str(_default_workspace_root()),
        "workspace_root": str(resolved_cwd),
        "runs_root": str(runs_root),
        "env_workspace_root": ENV_WORKSPACE_ROOT,
        "env_trusted_roots": ENV_TRUSTED_ROOTS,
        "max_prompt_chars": MAX_PROMPT_CHARS,
        "max_run_records": MAX_RUN_RECORDS,
        "max_async_job_records": MAX_ASYNC_JOB_RECORDS,
        "default_return_mode": DEFAULT_RETURN_MODE,
        "default_opus_model": OPUS_MODEL,
        "default_gemini_model": GEMINI_MODEL,
        "default_gemini_effort": GEMINI_EFFORT,
        "async_jobs_count": len(ASYNC_JOBS),
    }


@mcp.tool()
def antigravity_list_models(cwd: str) -> dict[str, Any]:
    """List Antigravity model labels from `agy models`, with local fallback."""

    resolved_cwd = _resolve_path(cwd, _default_workspace_root())
    _validate_project_root(resolved_cwd, "cwd")
    _require_trusted_workspace(resolved_cwd, "cwd")
    return _load_model_catalog(cwd=resolved_cwd, prefer_cli=True)


if __name__ == "__main__":
    mcp.run("stdio")
