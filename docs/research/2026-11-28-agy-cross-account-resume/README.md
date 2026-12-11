# Antigravity cross-account resume, 2026-11-28

## Hand measurement

On 2026-11-28 the owner copied `conversations/<id>.db` and `brain/<id>/` between the
`primary` and `gemini-2` AI Pro accounts and ran `agy --conversation <id>` on the
destination. The conversation remembered its context. The first turn reported 0
cached tokens. In separate same-account checks, Gemini reported a cache hit
after a 25-minute pause and a miss after 4 hours. Opus through Antigravity was
observed to lose its cache after about 5 minutes. The 60-minute Gemini default
is a scheduling estimate between the two observed points. The hand checks
were supplied by the owner. The automated runs below used local fakes.
The hand check covered resume and memory. It did not inspect how copied
conversations appear in the app's `/agents` panel or account history.

## Behaviour

Before this change, an Antigravity resume was pinned to its owner and quota
failover started a new conversation. The draft copied the database and
artifacts but immediately selected another account while the owner was busy.
The runner now tries the owner first. It waits for a reset strictly before
cache expiry, or for a busy slot until expiry. If a known reset falls at or
after expiry, the runner can move immediately. The recorded end of the most
recent attempt for that conversation is the activity timestamp. Gemini uses
`[antigravity] resume_cache_minutes`, and `claude-opus-*` uses
`opus_resume_cache_minutes`. Each decision has a runner-authored `[csa]` line
in `csa follow`. Continuations can enter the runner when every account is
cooling down so it can decide whether the owner's cache is worth waiting for.
Follow-up turns inside an already-running Antigravity job keep their owner
while waiting for a slot.

Transfer copies the database, its write-ahead log if present, and the
conversation's brain files. It preserves modification times and keeps
destination-only artifacts. It rejects linked paths and invalid IDs, stages
the files before publishing them, and checks the destination again before
replacing the database. Database and WAL modification times determine which
copy is newer. CLI Subagents serializes its transfers. Direct writes from a
separate Antigravity process can still race with a transfer. The runner can
resume only the source conversation named by the job and does not search for
a newer copy on a third account.

## Opus quota recording

The runner already recorded terminal `usage_limit` outcomes in the matched
model pool. The usual quota wording worked in the error field or stderr,
but `Resets in 147h42m` fell back to the configured cooldown length. A fake
terminal `ERROR` result with that wording only in its response reproduced the
missing cooldown on the draft. The parser now recognises that specific quota
response and parses the duration. Both accounts record the Opus pool's reset,
a subsequent Opus start is refused during the cooldown, and Gemini can still
start. The original job's raw events were unavailable, so its error channel
and the exact cause of its missing record are unverified.

## Verification

| Rule | Tests |
|---|---|
| Copy the database and artifacts, preserve the source and timestamps | `test_copies_the_database_and_the_brain_folder`, `test_empty_brain_directories_are_copied`, `test_from_the_primary_jobs_folder` |
| Recover an uncheckpointed SQLite turn on the destination | `test_copies_an_unmerged_write_ahead_log_with_the_database` |
| Refuse invalid IDs, links and a target with an older open copy | `test_ids_with_path_characters_are_refused`, `test_any_link_on_the_way_is_refused`, `test_links_in_the_target_are_never_written_through`, `test_links_in_the_source_are_refused`, `test_target_folder_that_is_a_link_is_refused`, `test_an_open_target_copy_is_left_alone` |
| Keep a newer target, safely replace an older one, and leave the old database usable if WAL staging fails | `test_a_newer_copy_in_the_target_is_kept`, `test_target_that_advances_during_staging_is_kept`, `test_an_older_copy_in_the_target_is_replaced`, `test_a_hard_linked_target_copy_is_replaced_not_written_through`, `test_failed_wal_staging_does_not_publish_a_new_database` |
| Prefer the owner even when cold, move when cold and the owner is limited, and continue after mid-job failover | `test_free_owner_wins_even_with_a_cold_cache`, `test_resume_continues_on_the_other_account_when_the_owner_has_no_room`, `test_failover_continues_the_same_conversation` |
| Wait for a warm reset with both accounts cooling down, or move immediately if the reset is too late | `test_waits_for_a_reset_before_cache_expiry`, `test_moves_now_when_reset_is_after_a_warm_cache_expires` |
| Wait for a busy slot, then resume there or move at expiry | `test_busy_slot_that_frees_while_warm_stays_on_owner`, `test_busy_slot_waits_until_cache_expires_then_moves` |
| Apply the short Opus window after model inheritance and preserve configured windows | `test_opus_uses_short_window_when_resume_omits_the_model`, `test_cache_window_settings_round_trip` |
| Keep failover disabled when the owner is unavailable | `test_failover_off_keeps_resume_pinned_to_unavailable_owner` |
| Keep a running job's follow-up on its owner | `test_internal_continuation_waits_for_its_owner_on_codex_and_antigravity` |
| Parse the relative reset, preserve the quota signal, and persist scoped cooldowns on both accounts | `test_terminal_opus_quota_beats_capacity_noise_and_parses_relative_reset`, `test_partial_model_output_about_quota_is_not_a_quota_signal`, `test_third_party_quota_cools_the_opus_pool_on_both_accounts` |

Test environment on 2026-11-28 was Windows build 26300, Python 3.12.10 and
`PYTHONPATH=src;tests`. The branch starts from `171f0b8` (0.2.50). The tests
use tracked fixtures and temporary job data. PowerShell's `Get-FileHash`
produced the SHA-256 hashes below.

```text
a739cd32ee942db05ce14f1cd3d0cfa51493ed957d8cde2e0919b424cf4681fd  tests/test_antigravity_transfer.py
fc74c33ba0d3cbfa527921f180529e6220efc4731741969955a0d54570089009  tests/fake_agy.py
83f1a3345f6a8040cda1d6306f387e545a9e96e3e72222c0cd9dbedb91d0a93a  tests/test_antigravity.py
eb2a1a4f2e6ac09bbef2691b5d1c67131be83b10599e7d8618f4ee14c003d7a7  tests/test_runner_robustness.py
```

The red run against the previous draft used
`python -m unittest test_antigravity_transfer` with the regression tests
added. It ended with `Ran 25 tests in 13.252s` and
`FAILED (failures=27, errors=3, skipped=6)`. The failures included an immediate
switch for a busy owner, refusal while both accounts cooled down, and no
cooldown for the fake Opus error.

The sandboxed focused run used
`python -m unittest test_antigravity_transfer test_antigravity.ParserTests`.
Windows restricted several link and junction operations in this sandbox.

```text
----------------------------------------------------------------------
Ran 33 tests in 21.928s

OK (skipped=6)
```

The native Windows run used
`python -m unittest test_antigravity_transfer test_antigravity test_quota_pools test_capacity`.
The failover-off regression was added afterward and is covered by the focused
run above. The transfer fixture's SHA-256 before that addition was
`25af2c8f34d1bb22fdf5a963f1dd85000694cd0ad72ef4195a2bcc97bce3d97e`.

```text
----------------------------------------------------------------------
Ran 104 tests in 240.448s

OK
```

The native full-suite run used `python -m unittest discover -s tests`. It
started before the failover-off regression was added and caught one
Antigravity regression. Follow-ups within an existing job were switching
away from their owner when its only slot was briefly busy. The runner now
pins those follow-ups as before. The other failure was the Claude subtest of
`test_timeout_after_success_for_every_runtime`. The runner saw no success
event within the test's 2-second timeout during full discovery. That test
passed in isolation and in the final related run.

```text
----------------------------------------------------------------------
Ran 1151 tests in 1090.274s

FAILED (failures=2, skipped=6)
```

The final native related run covered the transfer, configuration, parser,
quota, capacity, in-job follow-up and timeout cases.

```powershell
python -m unittest test_antigravity_transfer test_antigravity test_quota_pools test_capacity test_runner_robustness.ContinuationAccountTests test_exit_codes.ExitCodeJobTests.test_timeout_after_success_for_every_runtime
```

```text
----------------------------------------------------------------------
Ran 108 tests in 166.719s

OK
```

## Mid-job failover and explicit model switching

The failover fixtures now use an Opus pool with `per_account = 1` and
`total = 1`. `test_failover_continues_the_same_conversation` verifies that
an Opus job which hits quota on a1 moves its conversation to a2, keeps the
same ID and sends `CONTINUE_NOTE`. The second attempt succeeds when a2 has
room. `test_third_party_quota_cools_the_opus_pool_on_both_accounts` verifies
that the same job can complete both attempts under that cap and ends with
`usage_limit` when both accounts report quota exhaustion.

The direct job API and the Antigravity launcher already accepted an explicit
model alongside the conversation ID. The `resume=JOB` relay blocked
`model=NAME` before reaching that path. The relay now allows this option for
stopped Antigravity jobs, and `test_explicit_gemini_model_resumes_opus_after_both_accounts_hit_quota`
checks the actual relay payload and both CLI arguments with fake `agy`.
`test_relay_refuses_a_model_change_for_an_active_antigravity_job` covers the
running-job restriction. Resumes without a model option inherit the saved model.

The failure fixtures cover a CLI refusal, a failed account copy, and a CLI
that reports success with a different conversation ID. Each retains the
original resume point. The refusal test also verifies that an ordinary
follow-up retries with the original Opus model. The transfer-failure test
checks that no worker starts a new conversation. Real compatibility still
needs one live Opus-to-Gemini resume with thinking blocks in the existing
conversation. A fake can test csa's arguments and recovery, but it cannot
show whether `agy` and Gemini can read those Opus turns.

The changed fixture hashes for these tests are shown below.

```text
9138a06da4480f6ee043e6aa0e8095826a17995ba6895e8832b4c2d718706605  tests/test_antigravity_transfer.py
8c0dc51738b08c8e82813c7817a5409e736770d97a20c9fbc26b6b50ce569032  tests/fake_agy.py
```

The pre-merge native run covered the transfer, relay, quota, capacity,
follow, messages and running-job continuation tests. It preceded the final
prompt wording change.

```powershell
python -m unittest test_antigravity_transfer test_antigravity test_quota_pools test_capacity test_always_resume test_follow test_messages test_runner_robustness.ContinuationAccountTests
```

```text
----------------------------------------------------------------------
Ran 158 tests in 145.992s

OK
```

Same-conversation failover, capacity retries and explicit model switches use
the worker instruction `Continue where you stopped.` A model switch puts it
before the manager's follow-up. `test_explicit_same_model_resume_has_no_model_switch_note`
covers resuming with the same model. Fresh-conversation handoffs retain the
previous output and ask the worker to check the files before redoing work.

### Antigravity prompt audit

- `runner.py` used the product name in `CONTINUE_NOTE`, `CAPACITY_CONTINUE_NOTE`
  and `handoff_prompt`. Those are now neutral. The branding in
  `_undelivered_note` goes to the manager in the result. The `csa.*` event
  names are internal log types.
- `runtimes/base.py` named `csa-parent` in `WORKER_TOOLS_NOTE`. The merged
  instruction now lists the parent tools by their individual names. The
  MCP server identifier itself remains `csa-parent` in tool registration
  and in the hook's trusted-server context.
- `runtimes/antigravity.py` adds `WORKER_NOTE`, `GATE_NOTE`, `SANDBOX_NOTE`
  and the parent instructions and skill paths from `hosts.parent_note`.
  The generated wording contains no product name. The account setup and
  login commands are status text for the manager. The parent context can
  include literal user paths and tool names.
- In the merged `agy_review/`, the product name appears in internal notes in
  `__init__.py`, `context.py`, `hook.py` and `rules.py`. `hook.py` also matches
  the names in `PRODUCT_NAME` to strip them from worker-visible reasons.
  The reviewer prompt and policy contain no static product name. Review
  requests can quote the literal action under review.

### Merged 0.2.53 verification

The merge took `main` at `d38e345`. The import conflicts in
`runtimes/antigravity.py` were resolved by keeping the imports for both the
conversation transfer and the gate's attempt context. The merged transfer
fixture SHA-256 is
`0dd9f15ef29f9aac6e0cb8457501093f05864c9c2dc9565cedd108e23f98328f`.

```powershell
python -m unittest test_antigravity_transfer test_antigravity.ParserTests
```

```text
----------------------------------------------------------------------
Ran 39 tests in 28.639s

OK
```

From `adapters/antigravity`, `python -m unittest discover -s tests` ended with
the following result.

```text
----------------------------------------------------------------------
Ran 58 tests in 1.388s

OK (skipped=1)
```

On `main` after the merge (4052630, 2026-11-28, Windows 11, Python 3.12, `PYTHONPATH=src`), the CI command `python -m unittest discover -s tests -t tests` ended with:

```text
Ran 1181 tests in 676.785s

OK (skipped=6)
```

