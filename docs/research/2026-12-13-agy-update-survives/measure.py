"""Does agy.exe survive a self-update that starts inside a short csa worker? (fakes only, $0, Windows)

Usage: python measure.py <src dir> [runs] [--no-spare]
A fake agy worker does what the real one did on 2026-12-12 15:18: it renames
agy.exe to agy.EXE.<unix ns>.old, starts a `--bg-updater` copy that writes the new
agy.exe 2 s later, and exits after 0.5 s. The worker runs through csa's
fsutil.worker_process with the arguments the runner passes for Antigravity, when
that src has them. Then csa's AntigravityRuntime.find_binary looks for agy. Prints,
per run: whether agy.exe exists after the job, whether find_binary found agy, and
how long the job took to close. --no-spare runs the worker without the spare
arguments, as when the updater is cut off anyway (a reboot), to show the restore.
"""

import inspect
import os
import subprocess
import sys
import tempfile
import textwrap
import time
from pathlib import Path
from unittest.mock import patch

src = sys.argv[1]
runs = int(sys.argv[2]) if len(sys.argv) > 2 and sys.argv[2].isdigit() else 3
no_spare = "--no-spare" in sys.argv
sys.path.insert(0, src)

from cli_subagents import fsutil  # noqa: E402
from cli_subagents.config import RuntimeConfig  # noqa: E402
from cli_subagents.runtimes import antigravity  # noqa: E402

UPDATER = textwrap.dedent("""
    import sys, time
    time.sleep(2)
    open(sys.argv[1], "wb").write(b"agy-new")
""")
WORKER = textwrap.dedent("""
    import os, subprocess, sys, time
    folder, updater = sys.argv[1], sys.argv[2]
    current = os.path.join(folder, "agy.exe")
    os.replace(current, os.path.join(folder, f"agy.EXE.{time.time_ns()}.old"))
    subprocess.Popen([sys.executable, updater, current, "--bg-updater"], creationflags=subprocess.CREATE_NO_WINDOW)
    time.sleep(0.5)
""")

runtime = antigravity.AntigravityRuntime()
options = {}
if not no_spare and "spare" in inspect.signature(fsutil.worker_process).parameters:
    options = {"spare": tuple(getattr(runtime, "spare_on_exit", ())),
               "spare_seconds": float(getattr(runtime, "spare_seconds", 0.0))}
print(f"src={src} worker_process options={options or 'none'}")
for run in range(1, runs + 1):
    with tempfile.TemporaryDirectory() as temp:
        local = Path(temp) / "Local"
        folder = local / "agy" / "bin"
        folder.mkdir(parents=True)
        (folder / "agy.exe").write_bytes(b"agy-old")
        updater = Path(temp) / "updater.py"
        updater.write_text(UPDATER, encoding="utf-8")
        began = time.monotonic()
        with fsutil.worker_process([sys.executable, "-c", WORKER, str(folder), str(updater)],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **options) as process:
            process.wait(timeout=30)
        closed = time.monotonic() - began
        after_job = (folder / "agy.exe").read_bytes().decode() if (folder / "agy.exe").exists() else "missing"
        # The real update's .old name is minutes old by the next job; age this one the same way.
        for old in folder.glob("agy.EXE.*.old"):
            old.rename(folder / f"agy.EXE.{time.time_ns() - 3600 * 10**9}.old")
        env = {"LOCALAPPDATA": str(local)}
        with patch.dict(os.environ, env), patch.object(antigravity, "locate_program", return_value=None):
            os.environ.pop("CLI_SUBAGENTS_AGY_COMMAND", None)
            found = runtime.find_binary(RuntimeConfig(runtime="antigravity", primary=Path(temp)))
        print(f"run {run}: agy.exe after job={after_job} find_binary={'found' if found else 'none'} "
              f"job_close_seconds={closed:.2f}")
