import concurrent.futures
import ctypes
import os
import re
import subprocess
import sys
import time

CASES = {
    "live": ("test_runner_robustness.LiveEventTests"),
    "rename": (
        "test_command_sandbox.LauncherTests."
        "test_rename_onto_each_protected_name_fails_and_preserves_the_item"
    ),
    "lock": (
        "test_command_sandbox.LauncherTests."
        "test_quarantine_retries_a_transient_windows_rename_lock"
    ),
    "relay": "test_relay_shells",
    "relay-pair": (
        "test_relay_shells.RelayShellTests.test_old_git_bash_quoted_task_handles_apostrophes_but_unescaped_option_does_not",
        "test_relay_shells.RelayShellTests.test_old_powershell_legacy_native_arguments_lose_embedded_double_quotes",
    ),
    "watch": "test_watch_peek.CommandLineTests",
}


def run(case, index):
    started = time.monotonic()
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(("src", "tests")))
    selected = CASES[case]
    tests = [selected] if isinstance(selected, str) else selected
    launcher = ["-m", "unittest"]
    if case == "relay-pair":
        launcher = ["-c", """
import sys, time, unittest
from test_relay_shells import RelayShellTests
shell = RelayShellTests.shell
def timed(self, name, source):
    start = time.monotonic()
    try:
        return shell(self, name, source)
    finally:
        print(f"shell={name} seconds={time.monotonic() - start:.2f}", flush=True)
RelayShellTests.shell = timed
unittest.main(module=None)
"""]
    result = subprocess.run(
        [sys.executable, "-Wd", *launcher, *tests],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env,
        text=True, encoding="utf-8", errors="replace",
    )
    print(f"run={index} rc={result.returncode} seconds={time.monotonic()-started:.2f}", flush=True)
    return index, result


if __name__ == "__main__":
    case, count, parallel = sys.argv[1:]
    if cores := os.environ.get("CSA_STRESS_CORES"):
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.GetCurrentProcess.restype = ctypes.c_void_p
        kernel.SetProcessAffinityMask.argtypes = (ctypes.c_void_p, ctypes.c_size_t)
        if not kernel.SetProcessAffinityMask(kernel.GetCurrentProcess(), (1 << int(cores)) - 1):
            raise ctypes.WinError(ctypes.get_last_error())
    with concurrent.futures.ThreadPoolExecutor(int(parallel)) as pool:
        results = list(pool.map(lambda index: run(case, index), range(1, int(count) + 1)))
    failed = [(i, r.stdout) for i, r in results if r.returncode]
    warnings = [(i, line) for i, r in results for line in r.stdout.splitlines()
                if "ResourceWarning:" in line]
    print(f"{case}: {len(failed)}/{count} failed; {len(warnings)} resource warnings")
    for shell in ("bash", "powershell"):
        timings = [float(sample) for _, r in results
                   for sample in re.findall(rf"shell={shell} seconds=([0-9.]+)", r.stdout)]
        if timings:
            print(f"{shell}: {len(timings)} calls, max {max(timings):.2f}s")
    for _, output in failed[:3]:
        print(output)
    for _, line in warnings[:3]:
        print(line)
    if not failed:
        print(results[-1][1].stdout)
