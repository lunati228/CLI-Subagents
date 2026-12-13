# agy's self-update no longer deletes agy.exe (2026-12-13)

On 2026-12-12 every Neon, Hydrogen and Opus-via-agy job on this PC failed at start
(102 Hydrogen benchmark runs among them): `%LOCALAPPDATA%\agy\bin` held only
`agy.EXE.1797085105887234400.old`. agy updates itself in two steps: it renames the
running agy.exe to `agy.EXE.<unix ns>.old`, then a background copy of itself started
with `--bg-updater` writes the new agy.exe. agy's log (`~/.gemini/antigravity-cli/cli.log`)
shows a 4-second, signed-out agy run spawning that updater at 15:18:24; the `.old`
name records the rename at 15:18:25, and the run ended at 15:18:27. csa runs every
worker in a Windows job object with kill-on-close, so ending the worker also killed
the updater between its two steps. agy has no setting to turn the self-update off.
Which run it was is not certain (no csa job folder covers 15:18); the mechanism is.
agy was restored by hand from the `.old` copy on 2026-12-13.

The fix has two parts:

- When a worker's job object closes, csa first waits, up to 300 s, while a process
  in it has `--bg-updater` in its command line (`fsutil._WindowsJob.wait_for_spared`;
  the Antigravity runtime names the marker). Everything else in the tree still goes.
- `AntigravityRuntime.find_binary` puts agy.exe back from the newest `.old` copy when
  agy.exe is missing and the rename is more than 15 minutes old (an update may still
  be running before that). The `.old` copy stays.

## Measurement

`measure.py` (this folder), fakes only, $0: a fake agy worker renames a fake
agy.exe the way agy does, starts a `--bg-updater` child that writes the new one
2 s later, and exits after 0.5 s, through csa's `worker_process`; then
`find_binary` looks for agy. Before = `72375dd` (0.2.85, `git archive`), after =
this change. Windows 11 (10.0.26300), Python 3.12.10, 2026-12-13.

```text
python measure.py <before>/src 3
python measure.py src 3
python measure.py src 3 --no-spare

== before (main 72375dd)
src=<before>/src worker_process options=none
run 1: agy.exe after job=missing find_binary=none job_close_seconds=0.61
run 2: agy.exe after job=missing find_binary=none job_close_seconds=0.59
run 3: agy.exe after job=missing find_binary=none job_close_seconds=0.59
== after
src=src worker_process options={'spare': ('--bg-updater',), 'spare_seconds': 300.0}
run 1: agy.exe after job=agy-new find_binary=found job_close_seconds=2.38
run 2: agy.exe after job=agy-new find_binary=found job_close_seconds=2.38
run 3: agy.exe after job=agy-new find_binary=found job_close_seconds=2.38
== after, updater cut off anyway (--no-spare)
src=src worker_process options=none
run 1: agy.exe after job=missing find_binary=found job_close_seconds=0.62
run 2: agy.exe after job=missing find_binary=found job_close_seconds=0.61
run 3: agy.exe after job=missing find_binary=found job_close_seconds=0.61
```

Before, the update was cut off in 3 of 3 runs and csa then found no agy. After, the
update finishes in 3 of 3 runs; the job closes about 1.8 s later, the time the fake
updater still needed. When the updater dies anyway, csa restores agy.exe in 3 of 3.
A real update downloads about 170-300 MB, so a finished job can now take longer to
report while agy updates (at most 300 s). Tests: `tests/test_agy_update_survives.py`.
