# Antigravity workers that start helpers (0.2.59)

Branch `agy-helpers`, cut from `main` at `a845b81` (0.2.58). Machine: the owner's Windows 11 PC
(Python 3.12, agy 1.5.21, OpenCode v2.4.2), 2026-12-01.

An earlier attempt sits on the local branch `agy-helpers-wip` (cut from 0.2.50). It wrote a
shared account folder per job and named the server `cli-subagents`. Since 0.2.55 every agy job
runs in its own temporary home, so this version only adds an entry to that home's
`mcp_config.json`; the rest of the old branch (gate redesign, per-job home copies) was not needed.

## Design

- `JobSpec.can_delegate` decides, as for Codex and Claude: `depth + 1 < max_depth`.
- When it is true, `AntigravityRuntime._write_mcp_config` adds a `subagents` entry to the worker's
  own `config/mcp_config.json` (the temporary home under the job folder):
  `python -I .../cli_subagents/__main__.py mcp --host antigravity --neutral`, with
  `CLI_SUBAGENTS_DEPTH`, `CLI_SUBAGENTS_JOB_ID`, `CLI_SUBAGENTS_HOME` and `PYTHONPATH` in its `env`.
  The account folder never gets it. A user server with the same name is left out of that job,
  with a warning.
- The server name and everything the server says are neutral. `--neutral` sends tool descriptions,
  server instructions, errors, progress lines and results through `tools.neutralize`: command hints
  become tool names (`csa peek J` becomes `subagent_peek J`), the product name becomes "the subagent
  service", and paths and identifiers (`C:\...\CLI-Subagents\...`, `cli_subagents.jobs`, `csa_home`)
  stay as they are. The task note (`NEUTRAL_DELEGATE_NOTE`) names the server and the five tools.
- `--host antigravity` stands in for agy's MCP client name, so waits are capped at 240 seconds
  (as for Codex) and helpers get the Antigravity host context.
- agy starts MCP servers with the worker's own environment: its temporary `HOME` and, on an extra
  account, the SSH variables that make agy use a file login. The entry restores the real `HOME` and
  `USERPROFILE` from the runner's environment and lists the variables the real environment lacks in
  `CLI_SUBAGENTS_UNSET_ENV`, which `csa mcp` drops before it starts jobs. No API key is written.
- The review context trusts `subagents` only for that job (`trusted_mcp_servers`), so the gate
  approves its calls by rule. Path arguments (`cwd`, `add_dirs`) still pass the gate's secret and
  private-state checks first.
- Nothing changes in admission: `jobs.create_job` already checks depth, the parent's access and
  folders (with the 0.2.56 worktree rule) through `CLI_SUBAGENTS_JOB_ID`, and `limits.admit` the caps,
  pools and spend caps. csa enforces no model choice for Codex workers' helpers, and none for agy
  workers' either; the note tells the worker to follow the user's delegation rules.

## Rules checked

| Rule | Unit test (`tests/`) | Load test | Live |
|---|---|---|---|
| Delegation off when `max_depth = 1` | `test_agy_helpers` `..._no_helper_tools` | | |
| Tools only in the job's own home, with its job id and depth | `..._in_its_own_home`; `test_antigravity` `test_two_delegating_workers_on_one_account_...` (two concurrent jobs, one account) | | entry used, trusted list `['csa-parent', 'subagents']` |
| Depth 2 gets nothing, a start there is refused | `test_a_helper_at_the_last_level_gets_nothing`, `test_a_last_level_agy_helper_cannot_reach_the_helper_tools` | A6 | helper `can_delegate: false` |
| Gate passes the job's own tools without a reviewer | `test_helper_tools_pass_the_gate_...` | every parent: rule approvals, no reviewer | 3 calls approved by rule |
| Other MCP servers still reviewed | `test_a_last_level_agy_helper_...` | A6 helper: reviewer asked | |
| Access never above the parent's | `test_helpers_of_an_agy_parent_stay_within_...` | A5 refused | |
| Folders inside the parent's roots or its worktrees | same test | A4: outside refused, linked worktree started | |
| Runtime cap, spend cap | `test_caps_and_spend_caps_hold_...` | A3 refused by `max_jobs = 1` per account | |
| No product name in what the worker sees | `test_neutral_server`, product checks in the job tests | product check on every answer | events show only paths |
| Real `HOME`, no file-login markers for helpers | `test_helpers_of_an_extra_account_worker_...` | found the bug (below) | parent ran on `gemini-2` |

## Tests

New: `tests/test_agy_helpers.py` (10 job tests with the fake agy), `tests/test_neutral_server.py`
(4), and `test_two_delegating_workers_on_one_account_each_get_their_own_helper_tools` in
`tests/test_antigravity.py` (two workers overlapping on one account, each with its own job id in
its own `subagents` entry). `tests/fake_agy.py` now really runs an approved `call_mcp_tool`:
it starts the server from the worker's own `mcp_config.json` with its environment minus
`CLI_SUBAGENTS_*`, so whatever the helper tools need must come from the entry. Removing the
`_restored_env` line makes `test_helpers_of_an_extra_account_worker_...` fail.

Full suite on the working tree of these commits (2026-12-01, the repository's CI command with the
worktree's code):

```text
$ PYTHONPATH=src python -m unittest discover -s tests -t tests
Ran 1303 tests in 1701.295s
FAILED (errors=2, skipped=6)
```

Both errors were `subprocess.TimeoutExpired` after 20 s in `test_relay_shells` (an old Git Bash and
an old PowerShell quoting case; the machine had about 3 GB of commit charge left). That file alone:

```text
$ PYTHONPATH=src python -m unittest discover -s tests -t tests -p test_relay_shells.py
Ran 12 tests in 6.467s
OK
```

```text
$ cd adapters/antigravity && python -m unittest discover -s tests
Ran 58 tests in 0.908s
OK (skipped=1)
```

During development one run of `test_antigravity` lost a fake agy start to Windows status
`0xC000012D` (commit limit reached); the file passed alone (30 tests, OK).

## Load test

`scripts/load_test.py` (reuses the 0.2.58 `load_worker.py` for Claude helpers and `tests/fake_agy.py`
for the Antigravity parents; no model calls). Six Antigravity parents start together through
`csa run --watch` on two Antigravity accounts with 2 slots each; Claude has two accounts with
`max_jobs = 1`. The fake agy runs the gate hooks and really starts each approved MCP server from the
job's own home, with its environment minus `CLI_SUBAGENTS_*`.

Final run: commit `56bdcd1`, 2026-12-01T20:25:07Z, exit 0, raw report in
[`raw/load_test.txt`](raw/load_test.txt) (scratch paths shown as `<scratch>`). SHA-256:
`scripts/load_test.py` `d5ffc657...8dac3918`, `tests/fake_agy.py` `e06ad796...7e2006b`,
`load_worker.py` `3d699f5c...e6f7`.

```bash
python docs/research/2026-12-01-agy-helpers/scripts/load_test.py <empty scratch folder>
```

| Check | Result |
|---|---|
| Problems | none, 28.6 s |
| Jobs by depth | 6 at depth 1, 4 at depth 2, none deeper |
| Most running at once | Antigravity 4 (2 per account, cap 2), Claude 2 (1 per account, cap 1) |
| A1, A2 | Claude helper started, waited for, `success`; each helper's own start refused: "nested delegation is disabled (max_depth = 2)" |
| A3 | refused: "Claude is at its limit: 2 of 2 subagents running (cap from max_jobs = 1 on the account)" |
| A4 | outside folder refused ("outside the parent job's authorized folders"); helper in the registered linked worktree ran |
| A5 | refused: "a worker with access=read can't start a helper with access=edit" |
| A6 | Antigravity helper (depth 2): trusted servers `["csa-parent"]`, its call to `subagents` went to the reviewer and found no such server |
| Gate | every parent's `subagents` calls approved by rule, no reviewer call |
| Product name in any answer the parents got | none |
| Peeks during the run | 195, no errors; no unreadable `status.json` |

The first runs found one real bug and two mistakes in the test:

- A6's Antigravity helper ended `auth`: its parent ran on the extra account, agy passed the SSH
  variables to the server, the runner passed them on and the helper on the primary looked for a file
  login. Fixed by `_restored_env` (see Design); the unit test
  `test_helpers_of_an_extra_account_worker_...` covers it.
- `when_full = "refuse"` with only `max_jobs_per_account` queued the third Claude helper instead of
  refusing it. That is documented behaviour (only an explicit cap refuses), so the test now sets
  `max_jobs = 1` on each account.
- The worktree helper's prompt lacked `TRYNEST`, so the depth check had nothing to see.

## Live check

One Neon medium job on the real setup with the worktree's code (`PYTHONPATH=src python -m
cli_subagents run --watch --runtime antigravity --model gemini-4-neon-medium --access read`), task:
start one free DeepSeek helper (`runtime opencode`, `opencode/deepseek-v4.1-flash-free`, access
read) to count the files directly in a scratch folder (7 files and one subfolder), wait, report.

- Parent `20261201-210755-5ee41b`: account `gemini-2`, depth 1, `can_delegate: true`, success
  after 98.2 s. Review log: 4 `read_file` and 3 `call_mcp_tool` (`subagents/subagent_start`,
  `subagent_wait`, `subagent_result`), all approved by rule, no reviewer call.
- Helper `20261201-210849-2ed233`: OpenCode, `opencode/deepseek-v4.1-flash-free`, account
  `primary`, depth 2, `can_delegate: false`, access read, parent host `antigravity`, success after
  14.1 s. Answer: `7` (correct).
- The parent's answer quoted the helper's job id, outcome and answer.
- The job finished before the first peek; `csa peek` ran on the finished job (state, the three tool
  calls, last message). No second Neon job was started.
- Cost: no money (Neon on the Google plan's own quota, free DeepSeek); no reviewer calls.
