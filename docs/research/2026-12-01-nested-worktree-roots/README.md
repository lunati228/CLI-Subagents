# Nested helpers in linked worktrees (0.2.56)

Branch `nested-worktree-roots`, cut from `main` at `040d3d3` (0.2.55). Windows 11, Python 3.12.10, 2026-12-01.

## Symptom

A loop orchestrator runs in a repository's checkout (for example `<workspace>\pool-ingest`), creates one
linked worktree per Builder with `git worktree add --detach <workspace>\.worktrees\pool-ingest-<unit> HEAD`,
and starts each Builder with `cwd` set to that worktree. Since 0.2.54 every such start failed with
"a nested helper cannot access ...: it is outside the parent job's authorized folders". One session had to
stop 11 loops.

## Cause

The CORE-2 fix in 0.2.54 (`6287ca9`, `src/cli_subagents/jobs.py`) only accepts a helper `cwd` or `add_dirs`
entry that is equal to or inside the parent job's `cwd` or `add_dirs`. A linked worktree lives outside the
checkout it was made from, so the check refused it, even though it shares that checkout's repository.

## Fix

`src/cli_subagents/worktrees.py` lists the other checkouts of the repository a parent root belongs to, and
`jobs.py` adds them to the parent's roots for the nested-helper check:

- registered linked worktrees of the same repository;
- the main checkout, when the parent itself runs in a linked worktree.

It reads git's metadata files and never runs `git` (repository config can run programs). The parent root's
`.git` must be a plain directory, or a plain file `gitdir: <common>/worktrees/<name>` whose `commondir` leads
to a common dir with `HEAD`. Each `<common>/worktrees/<name>/gitdir` must name `<checkout>/.git`, and that
checkout's `.git` file must point back at the same entry. Every path is resolved and compared resolved.
Links (symlinks, junctions), missing folders, network paths, oversized or malformed pointer files, and
entries that don't point both ways grant nothing. Everything else stays refused with the same message:
sibling folders, other repositories and their worktrees, the workspace root.

## Tests

`tests/test_nested_worktrees.py` (temp folders only):

| Test | Checks |
|---|---|
| `test_helper_may_start_in_a_registered_worktree_of_the_parents_repo` | worktree, a subfolder of one, and a worktree in `add_dirs` are accepted |
| `test_unregistered_folders_stay_refused` | stray sibling, `.worktrees` folder, workspace root refused |
| `test_worktree_of_another_repository_is_refused` | another repo and its worktree refused |
| `test_parent_in_a_linked_worktree_reaches_main_checkout_and_sibling_worktrees` | main checkout and sibling worktree accepted; workspace refused |
| `test_read_access_parent_also_gets_worktrees` | same for `access=read` |
| `test_worktree_in_parents_add_dirs_counts` | a repo in the parent's `add_dirs` brings its worktrees |
| `test_forged_git_files_grant_nothing` | `.git` naming an entry that points elsewhere, an entry with no `.git` pointing back, a `.git` naming another repo's entry |
| `test_parent_whose_git_file_points_elsewhere_gets_nothing` | a forged parent `.git` file grants neither the main checkout nor worktrees |
| `test_stale_entry_grants_nothing` | an entry whose folder was deleted and recreated without `.git` |
| `test_entries_reached_through_links_are_refused` | an entry whose checkout path is a junction/symlink |
| `test_linked_git_metadata_is_refused` | a `.git` directory that is a link |
| `test_real_git_worktree_add_layout_is_accepted` | layout made by real `git worktree add` in a temp repo, both directions |

Before the fix (new tests run against `jobs.py` from `040d3d3`):

```
PYTHONPATH=src python -m unittest discover -s tests -t tests -p test_nested_worktrees.py
Ran 12 tests in 23.819s
FAILED (errors=5)
```

After the fix:

```
Ran 12 tests in 24.602s
OK
```

The CORE-2 test `tests/test_runner_robustness.py::CoreHardeningTests::test_nested_helper_must_stay_within_parent_authorized_roots`
still passes.

Full suite at `ab1cc25` (`PYTHONPATH=src python -m unittest discover -s tests -t tests`):

```
Ran 1241 tests in 1487.951s
FAILED (failures=1, errors=2, skipped=6)
```

The three were timeouts under load (the run took 25 minutes):
`test_messages...test_worker_server_lists_only_worker_tools_and_pings_progress`,
`test_opencode_reviewer...test_the_approval_covers_one_run_of_the_same_command_in_the_same_folder` (node harness
timed out after 60 s) and `test_runner_robustness...test_complete_events_are_readable_while_the_worker_is_running`
(8 s wait). None touches the nested-helper check. Rerun alone, with the CORE-2 test:

```
Ran 4 tests in 12.209s
OK
```

A first rerun had one error and passed on the second run, so at least one of them is flaky.

Antigravity adapter (`cd adapters/antigravity && python -m unittest discover -s tests`):

```
Ran 58 tests in 18.479s
OK (skipped=1)
```
