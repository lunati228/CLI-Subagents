#!/usr/bin/env python3
"""Baseline performance benchmark for CLI Subagents (csa) — investigator unit, 2026-12-10.

Runs every measurement against an isolated temp CSA home with the tests' fake
runtimes (tests/fake_claude.py). No real claude/codex/agy calls, no network.
Each action runs >=5 times (default) and reports median + worst.

Usage: python bench_perf.py [--reps N] [--watch-seconds W]
Redirect stdout to keep the raw results, e.g.:
    python bench_perf.py > bench-baseline-raw.txt 2>&1
"""
from __future__ import annotations

import argparse
import ctypes
import io
import json
import os
import platform
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]  # this copy lives in docs/research/2026-12-10-perf-cli/
SRC = REPO / "src"
TESTS = REPO / "tests"
# The parent process measures in-process paths too; pin it to this checkout's
# src so an installed cli_subagents in site-packages can never be measured.
sys.path.insert(0, str(SRC))


def fmt_s(v: float) -> str:
    return f"{v * 1000:.1f}ms" if v < 0.1 else f"{v:.3f}s"


def activate_env(env: dict[str, str]) -> None:
    """Use a bench env in THIS process (the bench itself runs inside a csa
    worker job, whose CLI_SUBAGENTS_DEPTH/JOB_ID must not leak in)."""
    os.environ.update(env)
    os.environ["CLI_SUBAGENTS_DEPTH"] = "0"
    os.environ.pop("CLI_SUBAGENTS_JOB_ID", None)

# ---------------------------------------------------------------- win32 metrics


class _FT(ctypes.Structure):
    _fields_ = [("lo", ctypes.c_ulonglong), ("hi", ctypes.c_ulonglong)]


class _PMC(ctypes.Structure):
    _fields_ = [
        ("cb", ctypes.c_ulong), ("PageFaultCount", ctypes.c_ulong),
        ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t),
    ]


def proc_cpu_seconds(pid: int) -> float | None:
    """User+kernel CPU seconds for pid via GetProcessTimes (Win32)."""
    if os.name != "nt" or not pid:
        return None
    try:
        h = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))  # QUERY_LIMITED_INFORMATION
        if not h:
            return None
        try:
            created, exited, kern, user = _FT(), _FT(), _FT(), _FT()
            if not ctypes.windll.kernel32.GetProcessTimes(h, ctypes.byref(created),
                                                          ctypes.byref(exited), ctypes.byref(kern),
                                                          ctypes.byref(user)):
                return None
            ticks = (kern.lo | (kern.hi << 64)) + (user.lo | (user.hi << 64))
            return ticks / 10_000_000.0
        finally:
            ctypes.windll.kernel32.CloseHandle(h)
    except OSError:
        return None


def proc_rss_bytes(pid: int) -> tuple[int | None, int | None]:
    """(working set, peak working set) via GetProcessMemoryInfo (Win32)."""
    if os.name != "nt" or not pid:
        return (None, None)
    try:
        h = ctypes.windll.kernel32.OpenProcess(0x0410, False, int(pid))  # QUERY_INFO | VM_READ
        if not h:
            return (None, None)
        try:
            pmc = _PMC()
            pmc.cb = ctypes.sizeof(pmc)
            if not ctypes.windll.psapi.GetProcessMemoryInfo(h, ctypes.byref(pmc), ctypes.sizeof(pmc)):
                return (None, None)
            return (int(pmc.WorkingSetSize), int(pmc.PeakWorkingSetSize))
        finally:
            ctypes.windll.kernel32.CloseHandle(h)
    except OSError:
        return (None, None)


def total_ram_bytes() -> int | None:
    if os.name != "nt":
        return None
    try:
        class _MS(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
        ms = _MS()
        ms.dwLength = ctypes.sizeof(ms)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(ms))
        return int(ms.ullTotalPhys)
    except OSError:
        return None


# ---------------------------------------------------------------- small helpers

RESULTS: list[tuple[str, list[float], str]] = []


def report(name: str, samples: list[float], unit: str = "s", note: str = "") -> None:
    if not samples:
        print(f"{name}: NO SAMPLES {note}", flush=True)
        RESULTS.append((name, samples, unit))
        return
    med = statistics.median(samples)
    worst = max(samples)
    if unit == "s":
        print(f"{name}: median={fmt_s(med)} worst={fmt_s(worst)} n={len(samples)} "
              f"samples={[fmt_s(v) for v in samples]} {note}", flush=True)
    else:
        print(f"{name}: median={med:.1f}{unit} worst={worst:.1f}{unit} n={len(samples)} "
              f"samples={[f'{v:.1f}' for v in samples]} {note}", flush=True)
    RESULTS.append((name, samples, unit))


def read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def poll_until(pred, timeout: float, interval: float = 0.05):
    """Return elapsed seconds when pred() first true, else None."""
    t0 = time.perf_counter()
    deadline = t0 + timeout
    while time.perf_counter() < deadline:
        if pred():
            return time.perf_counter() - t0
        time.sleep(interval)
    return None


# ---------------------------------------------------------------- bench setup


class Bench:
    def __init__(self, reps: int, watch_seconds: float):
        self.reps = reps
        self.watch_seconds = watch_seconds
        self.root = Path(tempfile.mkdtemp(prefix="csa-bench-", dir=REPO)).resolve()
        self.home = self.root / "csa"
        self.primary = self.root / "primary"
        self.project = self.root / "project"
        self.user_home = self.root / "user"
        for folder in (self.home, self.primary, self.project, self.user_home):
            folder.mkdir(parents=True)
        (self.project / "hello.txt").write_text("hello\n", encoding="utf-8")
        self.record = self.root / "record.jsonl"
        self.env = self._base_env()
        self._write_config()

    def _base_env(self, **extra: str) -> dict[str, str]:
        env = dict(os.environ)
        env.update({
            "CLI_SUBAGENTS_HOME": str(self.home),
            "HOME": str(self.user_home),
            "USERPROFILE": str(self.user_home),
            "CLAUDE_CONFIG_DIR": str(self.root / "claude-config"),
            "CODEX_HOME": str(self.root / "codex-config"),
            "CLI_SUBAGENTS_CLAUDE_COMMAND": json.dumps([sys.executable, str(TESTS / "fake_claude.py")]),
            "CLI_SUBAGENTS_CODEX_COMMAND": json.dumps([sys.executable, str(TESTS / "fake_codex.py")]),
            "CLI_SUBAGENTS_AGY_COMMAND": json.dumps([sys.executable, str(TESTS / "fake_agy.py")]),
            "FAKE_CLAUDE_RECORD": str(self.record),
            "PYTHONPATH": str(SRC),
        })
        env.update(extra)
        for key in list(env):
            if (key in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_SESSION_ID", "ANTIGRAVITY_AGENT",
                        "CLAUDE_CODE_ACCOUNT_UUID", "CLAUDE_CODE_ORGANIZATION_UUID", "CLAUDE_CODE_USER_EMAIL",
                        "CLI_SUBAGENTS_DEPTH", "CLI_SUBAGENTS_JOB_ID", "FAKE_CLAUDE_SCENARIO",
                        "FAKE_CLAUDE_LIMITED", "FAKE_CLAUDE_DELAY")
                    or key.startswith(("CODEX_THREAD", "CODEX_SANDBOX"))):
                env.pop(key, None)
        env.update(extra)
        return env

    def _write_config(self) -> None:
        lines = [
            "[claude]",
            f"primary = {json.dumps(str(self.primary))}",
            'failover = "on-limit"',
            "[[claude.accounts]]",
            'name = "a1"',
            f"home = {json.dumps(str(self.root / 'homes' / 'a1'))}",
        ]
        (self.home / "config.toml").write_text("\n".join(lines) + "\n", encoding="utf-8")

    # -- subprocess plumbing ------------------------------------------------

    def csa(self, *args: str, env_extra: dict[str, str] | None = None, timeout: float = 120) -> subprocess.CompletedProcess:
        env = self._base_env(**(env_extra or {}))
        return subprocess.run([sys.executable, "-m", "cli_subagents", *args],
                              capture_output=True, text=True, encoding="utf-8",
                              cwd=str(self.project), env=env, timeout=timeout)

    def timed_csa(self, *args: str, env_extra: dict[str, str] | None = None) -> tuple[subprocess.CompletedProcess, float]:
        t0 = time.perf_counter()
        done = self.csa(*args, env_extra=env_extra)
        return done, time.perf_counter() - t0

    def job_dirs(self) -> set[str]:
        jobs = self.home / "jobs"
        return {p.name for p in jobs.iterdir() if p.is_dir()} if jobs.is_dir() else set()

    def job_dir(self, job_id: str) -> Path:
        return self.home / "jobs" / job_id

    def status(self, job_id: str) -> dict:
        return read_json(self.job_dir(job_id) / "status.json") or {}

    def wait_terminal(self, job_id: str, timeout: float = 60) -> dict:
        poll_until(lambda: (self.status(job_id).get("state") not in ("queued", "starting", "running")
                            and bool(self.status(job_id))), timeout, interval=0.1)
        return self.status(job_id)

    def wait_state(self, job_id: str, state: str, timeout: float = 30) -> float | None:
        return poll_until(lambda: self.status(job_id).get("state") == state, timeout, interval=0.05)

    def start_job(self, prompt: str = "bench task", env_extra: dict[str, str] | None = None,
                  timeout: float = 60) -> tuple[str, float]:
        """`csa start` subprocess; returns (job_id, wall seconds of the command)."""
        before = self.job_dirs()
        done, wall = self.timed_csa("start", "--cwd", str(self.project), prompt, env_extra=env_extra)
        job_id = None
        try:
            job_id = json.loads(done.stdout).get("job_id")
        except (ValueError, AttributeError):
            pass
        if not job_id:
            new = self.job_dirs() - before
            job_id = sorted(new)[0] if new else None
        if not job_id:
            raise RuntimeError(f"csa start failed rc={done.returncode}\n{done.stdout}\n{done.stderr}")
        return job_id, wall

    def stop_job(self, job_id: str) -> None:
        folder = self.job_dir(job_id)
        try:
            (folder / "cancel").write_text("bench teardown", encoding="utf-8")
        except OSError:
            pass
        self.wait_terminal(job_id, timeout=10)

    def cleanup(self) -> None:
        jobs = self.home / "jobs"
        if jobs.is_dir():
            for folder in jobs.iterdir():
                st = read_json(folder / "status.json") or {}
                if st.get("state") in ("queued", "starting", "running"):
                    try:
                        (folder / "cancel").write_text("bench teardown", encoding="utf-8")
                    except OSError:
                        pass
                    for pid in (st.get("runner_pid"), st.get("child_pid")):
                        if pid:
                            subprocess.run(["taskkill", "/PID", str(int(pid)), "/T", "/F"],
                                           capture_output=True, timeout=30)
        # give runners a moment, then remove the whole temp tree
        time.sleep(0.5)
        shutil.rmtree(self.root, ignore_errors=True)
        print(f"cleanup: temp home removed ({self.root.exists() == False})", flush=True)


# ---------------------------------------------------------------- measurements


def bench_version(b: Bench) -> None:
    print("\n== csa --version (wall, subprocess `python -m cli_subagents --version`) ==", flush=True)
    samples = []
    for _ in range(b.reps):
        done, wall = b.timed_csa("--version")
        assert done.returncode == 0, done.stderr
        samples.append(wall)
    report("version wall", samples, note=f"out={done.stdout.strip()!r}")

    print("\n== -X importtime for `python -X importtime -m cli_subagents --version` (top cumulative) ==", flush=True)
    env = b._base_env()
    for run in range(3):
        done = subprocess.run([sys.executable, "-X", "importtime", "-m", "cli_subagents", "--version"],
                              capture_output=True, text=True, encoding="utf-8",
                              cwd=str(b.project), env=env, timeout=60)
        rows = []
        for line in done.stderr.splitlines():
            parts = line.split("|")
            if len(parts) == 3 and parts[0].strip().startswith("import time:"):
                try:
                    cum = float(parts[1].strip().split()[-1])
                except (ValueError, IndexError):
                    continue
                rows.append((cum, parts[2].strip()))
        rows.sort(reverse=True)
        print(f"importtime run {run + 1}: top cumulative (us):", flush=True)
        for cum, name in rows[:15]:
            print(f"  {cum:12.0f} us  {name}", flush=True)


def seed_finished_job(b: Bench) -> str:
    job_id, wall = b.start_job("seed task")
    st = b.wait_terminal(job_id, timeout=60)
    print(f"\nseed finished job {job_id}: state={st.get('state')} outcome={st.get('outcome')} "
          f"(start wall {wall:.3f}s)", flush=True)
    return job_id


def bench_read_commands(b: Bench, finished: str) -> None:
    print("\n== read commands on seeded finished job ==", flush=True)
    for label, args in (
        ("jobs --json wall", ("jobs", "--json")),
        ("peek wall", ("peek", finished)),
        ("peek --json wall", ("peek", "--json", finished)),
        ("status wall", ("status", finished)),
    ):
        samples = []
        for _ in range(b.reps):
            done, wall = b.timed_csa(*args)
            assert done.returncode == 0, (args, done.stdout, done.stderr)
            samples.append(wall)
        report(label, samples)


def bench_start_and_run(b: Bench) -> None:
    print("\n== csa start: command exit / job running / first runtime output (FAKE_CLAUDE_DELAY=3) ==", flush=True)
    exit_samples, running_samples, first_samples = [], [], []
    for rep in range(b.reps):
        before = b.job_dirs()
        t0 = time.perf_counter()
        done = b.csa("start", "--cwd", str(b.project), "timed start task",
                     env_extra={"FAKE_CLAUDE_DELAY": "3"})
        t_exit = time.perf_counter() - t0
        job_id = None
        try:
            job_id = json.loads(done.stdout).get("job_id")
        except (ValueError, AttributeError):
            pass
        if not job_id:
            new = sorted(b.job_dirs() - before)
            job_id = new[0] if new else None
        assert job_id, (done.stdout, done.stderr)
        t_run = t_exit + (b.wait_state(job_id, "running", timeout=30) or -1)
        ev = b.job_dir(job_id) / "events.jsonl"
        t_first = t_run + (poll_until(lambda: ev.is_file() and ev.stat().st_size > 0, 30) or -1)
        exit_samples.append(t_exit)
        running_samples.append(t_run)
        first_samples.append(t_first)
        print(f"  rep {rep + 1}: job {job_id} exit={t_exit:.3f}s running={t_run:.3f}s first_output={t_first:.3f}s", flush=True)
        b.stop_job(job_id)
    report("start -> command exit (job created + runner spawned)", exit_samples)
    report("start -> state=running", running_samples)
    report("start -> first event in events.jsonl", first_samples)

    print("\n== csa run (sync, FAKE_CLAUDE_DELAY=0): command to completion ==", flush=True)
    samples = []
    for _ in range(b.reps):
        done, wall = b.timed_csa("run", "--cwd", str(b.project), "sync run task")
        assert done.returncode == 0, (done.stdout, done.stderr)
        samples.append(wall)
    report("run sync wall (fake job, no delay)", samples)


def bench_long_job(b: Bench) -> None:
    """One long-running fake job: runner sampling, message round trips, watch overhead."""
    print("\n== long-running fake job (FAKE_CLAUDE_DELAY=45): runner CPU/RAM, csa message, csa watch ==", flush=True)
    job_id, wall = b.start_job("long task", env_extra={"FAKE_CLAUDE_DELAY": "45"})
    assert b.wait_state(job_id, "running", timeout=30) is not None
    st = b.status(job_id)
    runner_pid, child_pid = st.get("runner_pid"), st.get("child_pid")
    print(f"job {job_id} runner_pid={runner_pid} child_pid(fake claude)={child_pid} start_wall={wall:.3f}s", flush=True)

    # message round trips (CLI wall per call; job keeps running, messages queue as follow-ups)
    samples = []
    for i in range(b.reps):
        done, mwall = b.timed_csa("message", job_id, f"follow up {i + 1}")
        assert done.returncode == 0, (done.stdout, done.stderr)
        samples.append(mwall)
        print(f"  message rep {i + 1}: {mwall:.3f}s out={done.stdout.strip()[:120]!r}", flush=True)
    report("message -> running job (CLI wall, queued follow-up)", samples)

    # watch overhead + runner sampling over the window
    env = b._base_env()
    watcher = subprocess.Popen([sys.executable, "-m", "cli_subagents", "watch", job_id, "--every", "0"],
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                               encoding="utf-8", cwd=str(b.project), env=env)
    cpu0 = proc_cpu_seconds(watcher.pid)
    rcpu0 = proc_cpu_seconds(int(runner_pid)) if runner_pid else None
    peak_rss = peak_peak = None
    r_peak = r_peak_peak = None
    samples_n = 0
    t_end = time.perf_counter() + b.watch_seconds
    while time.perf_counter() < t_end:
        rss, peak = proc_rss_bytes(watcher.pid)
        if rss is not None:
            peak_rss = rss if peak_rss is None else max(peak_rss, rss)
            peak_peak = peak if peak_peak is None else max(peak_peak, peak)
        if runner_pid:
            r, rp = proc_rss_bytes(int(runner_pid))
            if r is not None:
                r_peak = r if r_peak is None else max(r_peak, r)
                r_peak_peak = rp if r_peak_peak is None else max(r_peak_peak, rp)
        samples_n += 1
        time.sleep(0.5)
    cpu1 = proc_cpu_seconds(watcher.pid)
    rcpu1 = proc_cpu_seconds(int(runner_pid)) if runner_pid else None
    print(f"watch: pid={watcher.pid} window={b.watch_seconds}s samples={samples_n}", flush=True)
    if cpu0 is not None and cpu1 is not None:
        used = cpu1 - cpu0
        print(f"watch CPU: {used:.3f}s over {b.watch_seconds}s = {100.0 * used / b.watch_seconds:.2f}% of one core "
              f"({used / b.watch_seconds * 1000:.1f} ms CPU/s); extrapolated x10 watchers = "
              f"{10 * used / b.watch_seconds * 100:.1f}% of one core", flush=True)
    if peak_rss is not None:
        print(f"watch RSS: peak sample {peak_rss / 1e6:.1f} MB, peak working set {peak_peak / 1e6:.1f} MB "
              f"(x10 watchers ~{10 * peak_peak / 1e6:.0f} MB peak)", flush=True)
    if rcpu0 is not None and rcpu1 is not None:
        used = rcpu1 - rcpu0
        print(f"runner CPU while fake job sleeps: {used:.3f}s over {b.watch_seconds}s "
              f"= {100.0 * used / b.watch_seconds:.2f}% of one core", flush=True)
    if r_peak is not None:
        print(f"runner RSS: peak sample {r_peak / 1e6:.1f} MB, peak working set {r_peak_peak / 1e6:.1f} MB", flush=True)
    if child_pid:
        rss, peak = proc_rss_bytes(int(child_pid))
        if rss is not None:
            print(f"fake claude child RSS at window end: {rss / 1e6:.1f} MB (peak {peak / 1e6:.1f} MB)", flush=True)

    b.stop_job(job_id)
    try:
        out, _ = watcher.communicate(timeout=15)
        print(f"watch exited rc={watcher.returncode} after job stopped; first line: {out.splitlines()[0] if out else ''!r}", flush=True)
    except subprocess.TimeoutExpired:
        watcher.kill()
        watcher.communicate(timeout=10)
        print("watch did NOT exit after job stopped (killed)", flush=True)


def bench_mcp_subprocess(b: Bench) -> None:
    print("\n== MCP server subprocess: spawn -> initialize response, tools/list response ==", flush=True)
    env = b._base_env()
    init_samples, list_samples = [], []
    for rep in range(b.reps):
        proc = subprocess.Popen([sys.executable, "-m", "cli_subagents", "mcp"],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                text=True, encoding="utf-8", cwd=str(b.project), env=env)
        lines: list[str] = []
        def reader():
            for line in proc.stdout:
                lines.append(line)
        th = threading.Thread(target=reader, daemon=True)
        t0 = time.perf_counter()
        th.start()
        proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                     "params": {"protocolVersion": "2025-03-26", "capabilities": {},
                                                "clientInfo": {"name": "bench", "version": "0"}}}) + "\n")
        proc.stdin.flush()
        t_init = None
        while time.perf_counter() - t0 < 30:
            if lines:
                t_init = time.perf_counter() - t0
                break
            time.sleep(0.01)
        t1 = time.perf_counter()
        proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}) + "\n")
        proc.stdin.flush()
        t_list = None
        while time.perf_counter() - t1 < 30:
            if len(lines) >= 2:
                t_list = time.perf_counter() - t1
                break
            time.sleep(0.01)
        proc.stdin.close()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        if t_init is not None:
            init_samples.append(t_init)
        if t_list is not None:
            list_samples.append(t_list)
        print(f"  rep {rep + 1}: initialize={t_init} tools/list={t_list}", flush=True)
    report("mcp spawn -> initialize response", init_samples)
    report("mcp tools/list response (warm)", list_samples)


def bench_mcp_inprocess(b: Bench, finished: str) -> None:
    print("\n== MCP in-process calls (mcp_server.serve over BytesIO, as tests do) ==", flush=True)
    activate_env(b._base_env())
    from cli_subagents import jobs, mcp_server, tools  # noqa: WPS433 (bench-local import after env set)

    def serve_call(message: dict) -> float:
        stdin = io.BytesIO((json.dumps(message) + "\n").encode())
        stdout = io.BytesIO()
        t0 = time.perf_counter()
        mcp_server.serve(stdin, stdout)
        return time.perf_counter() - t0

    samples = []
    for _ in range(b.reps):
        samples.append(serve_call({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                   "params": {"name": "subagent_status", "arguments": {"job_id": finished}}}))
    report("mcp subagent_status (finished job)", samples)

    samples = []
    started_ids = []
    for _ in range(b.reps):
        t0 = time.perf_counter()
        out = tools.call("subagent_start", {"prompt": "mcp start bench", "cwd": str(b.project)})
        wall = time.perf_counter() - t0
        jid = (out.get("job") or out).get("job_id") if isinstance(out, dict) else None
        samples.append(wall)
        if jid:
            started_ids.append(jid)
    report("tools subagent_start (create + spawn runner)", samples)
    for jid in started_ids:
        jobs.wait_for(jid, 30)

    samples = []
    for _ in range(b.reps):
        os.environ["FAKE_CLAUDE_DELAY"] = "1"
        t0 = time.perf_counter()
        out = tools.call("subagent_start", {"prompt": "mcp wait bench", "cwd": str(b.project)})
        jid = (out.get("job") or out).get("job_id")
        t_start = time.perf_counter() - t0
        samples.append(serve_call({"jsonrpc": "2.0", "id": 9, "method": "tools/call",
                                   "params": {"name": "subagent_wait",
                                              "arguments": {"job_ids": [jid], "timeout_seconds": 30}}}))
        print(f"  wait rep: start={t_start:.3f}s (excluded), wait call={samples[-1]:.3f}s job={jid}", flush=True)
    report("mcp subagent_wait (1s-delay fake job, includes remaining runtime)", samples)
    os.environ.pop("FAKE_CLAUDE_DELAY", None)


def bench_gate(b: Bench) -> None:
    print("\n== review gate, no-model path (harmless view_file inside workspace; reviewer off) ==", flush=True)
    activate_env(b._base_env())
    from cli_subagents.agy_review import hook, rules  # noqa: WPS433

    ws = b.project
    context = {
        "version": 1, "access": "edit", "sandbox": True, "workspaces": [str(ws)],
        "read_paths": [], "protected_paths": [str(b.home)], "agent_home": str(b.user_home),
        "user_home": str(b.user_home), "trusted_mcp_servers": ["csa-parent"],
        "reviewer": {"kind": "off"},
    }
    payload = {"toolCall": {"name": "view_file", "args": {"AbsolutePath": str(ws / "hello.txt")}},
               "workspacePaths": [str(ws)]}

    samples = []
    for _ in range(25):
        t0 = time.perf_counter()
        rules.decide(payload["toolCall"], payload, context)
        samples.append(time.perf_counter() - t0)
    report("gate rules.decide (in-process)", samples)

    samples = []
    for _ in range(25):
        t0 = time.perf_counter()
        answer, record = hook.evaluate(payload, context)
        samples.append(time.perf_counter() - t0)
    assert record.get("decision") == "approve", record
    report("gate hook.evaluate (in-process, no model)", samples)

    ctx_path = b.root / "review-context.json"
    ctx_path.write_text(json.dumps(context), encoding="utf-8")
    env = {**b._base_env(), "AGY_REVIEW_CONTEXT": str(ctx_path)}
    raw = json.dumps(payload).encode()
    samples = []
    for _ in range(b.reps):
        t0 = time.perf_counter()
        done = subprocess.run([sys.executable, "-m", "cli_subagents.agy_review", "hook"],
                              input=raw, capture_output=True, cwd=str(b.project), env=env, timeout=60)
        samples.append(time.perf_counter() - t0)
        assert done.returncode == 0, done.stderr
    report("gate hook subprocess (cold per-command, no model)", samples, note=f"out={done.stdout!r}")


AUDIT_WRAPPER = '''
import json, sys
sys.path.insert(0, sys.argv[1])
home = sys.argv[2].lower()
counts = {}
def hook(event, args):
    if event == "open" and args:
        try:
            path = str(args[0])
        except Exception:
            return
        if path.lower().startswith(home):
            counts[path] = counts.get(path, 0) + 1
sys.addaudithook(hook)
from cli_subagents.cli import main
try:
    rc = main(sys.argv[4:])
except SystemExit as exc:
    rc = exc.code if isinstance(exc.code, int) else 0
with open(sys.argv[3], "w", encoding="utf-8") as fh:
    json.dump(counts, fh)
sys.exit(rc if isinstance(rc, int) else 0)
'''


def bench_state_files(b: Bench, finished: str) -> None:
    print("\n== state files opened per command (audit hook counting `open` under CSA home, subprocess) ==", flush=True)
    wrapper = b.root / "_bench_audit_run.py"
    wrapper.write_text(AUDIT_WRAPPER, encoding="utf-8")
    env = b._base_env()
    for label, args in (
        ("jobs --json", ["jobs", "--json"]),
        ("peek <finished>", ["peek", finished]),
        ("status <finished>", ["status", finished]),
    ):
        out_file = b.root / "audit-out.json"
        t0 = time.perf_counter()
        done = subprocess.run([sys.executable, str(wrapper), str(SRC), str(b.home), str(out_file), *args],
                              capture_output=True, text=True, encoding="utf-8",
                              cwd=str(b.project), env=env, timeout=60)
        wall = time.perf_counter() - t0
        counts = read_json(out_file) or {}
        rel = {}
        for path, n in counts.items():
            try:
                rel[str(Path(path).relative_to(b.home))] = n
            except ValueError:
                rel[path] = n
        total = sum(rel.values())
        uniq = len(rel)
        print(f"{label}: rc={done.returncode} wall={wall:.3f}s total_opens={total} unique_files={uniq}", flush=True)
        for key in sorted(rel):
            print(f"    {rel[key]:4d}  {key}", flush=True)
        if done.returncode != 0:
            print(f"    STDERR: {done.stderr[:400]}", flush=True)


# ---------------------------------------------------------------- main


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="csa baseline performance benchmark (fake runtimes only)")
    ap.add_argument("--reps", type=int, default=5)
    ap.add_argument("--watch-seconds", type=float, default=20.0)
    args = ap.parse_args(argv)

    commit = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True,
                            cwd=str(REPO), timeout=30).stdout.strip()
    ram = total_ram_bytes()
    print("csa baseline benchmark — fake runtimes only, isolated temp CSA home, no network", flush=True)
    print(f"commit: {commit}", flush=True)
    print(f"date: {time.strftime('%Y-%m-%d %H:%M:%S %z')} (local)", flush=True)
    print(f"machine: {platform.platform()} | {platform.processor()} | cpu_count={os.cpu_count()} "
          f"| total_ram={ram / 1e9:.1f} GB" if ram else
          f"machine: {platform.platform()} | {platform.processor()} | cpu_count={os.cpu_count()}", flush=True)
    print(f"python: {sys.version.splitlines()[0]} ({sys.executable})", flush=True)
    import importlib.util
    psutil_note = ("available" if importlib.util.find_spec("psutil")
                   else "NOT available - Win32 GetProcessTimes/GetProcessMemoryInfo used for CPU/RSS")
    print(f"reps: {args.reps} | watch window: {args.watch_seconds}s | psutil: {psutil_note}", flush=True)

    bench = Bench(reps=args.reps, watch_seconds=args.watch_seconds)
    try:
        bench_version(bench)
        finished = seed_finished_job(bench)
        bench_read_commands(bench, finished)
        bench_start_and_run(bench)
        bench_long_job(bench)
        bench_mcp_subprocess(bench)
        bench_mcp_inprocess(bench, finished)
        bench_gate(bench)
        bench_state_files(bench, finished)
    finally:
        bench.cleanup()

    print("\n== summary (median / worst) ==", flush=True)
    for name, samples, unit in RESULTS:
        if samples:
            if unit == "s":
                print(f"{name}: median={fmt_s(statistics.median(samples))} worst={fmt_s(max(samples))} n={len(samples)}", flush=True)
            else:
                print(f"{name}: median={statistics.median(samples):.1f}{unit} worst={max(samples):.1f}{unit} n={len(samples)}", flush=True)
        else:
            print(f"{name}: NO SAMPLES", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
